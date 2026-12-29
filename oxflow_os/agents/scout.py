"""Agent 1: Scout - 24/7 multi-channel lead discovery for 0xFLOW Studio."""

from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from oxflow_os.config import BLOCKED_DOMAINS, BLOCKED_EMAIL_PREFIXES, ROLE_EMAIL_PREFIXES
from oxflow_os.db import get_conn, log_agent_run, upsert_lead, utcnow_iso

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+")
EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")

_EXA_EXCLUDE = (
    "-site:linkedin.com -site:clutch.co -site:sortlist.com -site:designrush.com "
    "-site:goodfirms.co -site:awwwards.com -site:dribbble.com -site:behance.net "
    "-site:producthunt.com -site:techcrunch.com -site:crunchbase.com -site:wellfound.com "
    "-site:g2.com -site:reddit.com -site:medium.com -site:github.com "
    "-site:webflow.com -site:framer.com -site:shopify.com"
)

EXA_QUERY_POOL = [
    # 1. Boutique Webflow / Framer / Brand / Creative studios (founder/about pages for agency_overflow_partner)
    f'"webflow" "design studio" ("about" OR "team" OR "founder") -"full-stack development" {_EXA_EXCLUDE}',
    f'"framer" "design studio" ("founder" OR "partner" OR "about") -"software engineering" {_EXA_EXCLUDE}',
    f'"brand studio" OR "branding agency" ("webflow" OR "shopify") ("founder" OR "team") {_EXA_EXCLUDE}',
    f'"creative studio" "webflow" "shopify" ("founder" OR "contact" OR "about") {_EXA_EXCLUDE}',
    f'"growth agency" OR "performance marketing" "shopify" ("founder" OR "partner" OR "team") {_EXA_EXCLUDE}',
    f'"ui/ux studio" OR "product design studio" ("saas" OR "ai") ("founder" OR "partner") {_EXA_EXCLUDE}',
    f'"shopify studio" OR "shopify partner" "branding" ("about" OR "founder") {_EXA_EXCLUDE}',
    # 2. Seed / Pre-Seed / Launched AI & B2B SaaS startups (product_build_v1)
    f'"early access" OR "join the waitlist" "ai" saas ("founder" OR "pricing") {_EXA_EXCLUDE}',
    f'"pricing" "built for" "ai" b2b saas ("about" OR "team" OR "founder") {_EXA_EXCLUDE}',
    f'"ai agent" OR "ai workflow" saas "pricing" ("startup" OR "founder") {_EXA_EXCLUDE}',
    f'"vertical saas" OR "b2b saas" "seed" OR "pre-seed" ("founder" OR "ceo") {_EXA_EXCLUDE}',
    f'"api" "dashboard" saas "pricing" "founder" ("nextjs" OR "typescript" OR "stripe") {_EXA_EXCLUDE}',
    f'"copilot" OR "assistant" "workflows" b2b saas "pricing" {_EXA_EXCLUDE}',
    f'"betalist" OR "show hn" "ai" saas ("founder" OR "launched") {_EXA_EXCLUDE}',
    # 3. High-margin ops-heavy SMBs & agencies (internal_ops_ai / workflow_automation)
    f'"creator management" OR "talent management" agency "brands" ("founder" OR "team") {_EXA_EXCLUDE}',
    f'"influencer agency" OR "creator agency" "campaigns" ("founder" OR "partner") {_EXA_EXCLUDE}',
    f'"freight brokerage" OR "3pl" "logistics" "carrier" ("about" OR "leadership" OR "founder") {_EXA_EXCLUDE}',
    f'"fractional cfo" OR "accounting firm" "startups" ("founder" OR "managing partner") {_EXA_EXCLUDE}',
    f'"bookkeeping" "ecommerce" OR "saas" ("founder" OR "team") {_EXA_EXCLUDE}',
    f'"property management" "short term rental" "ops" OR "owners" ("founder" OR "team") {_EXA_EXCLUDE}',
    f'"b2b wholesale" OR "wholesale portal" "shopify" ("founder" OR "about") {_EXA_EXCLUDE}',
    f'"recruiting" OR "executive search" "saas" OR "startups" ("founder" OR "partner") {_EXA_EXCLUDE}',
    # 4. Automation-hungry teams & explicit founder email footprints
    f'"zapier" OR "airtable" OR "make.com" "agency" ("founder" OR "operations") {_EXA_EXCLUDE}',
    f'"internal tools" "operations" "startup" ("founder" OR "ceo") {_EXA_EXCLUDE}',
    f'"founder" "b2b" "ai" ("@") "pricing" {_EXA_EXCLUDE}',
    f'"co-founder" "saas" "ai" ("about" OR "team") {_EXA_EXCLUDE}',
    f'"managing partner" "digital" OR "creative" studio "webflow" {_EXA_EXCLUDE}',
    f'"built by" "studio" "webflow" OR "framer" "branding" {_EXA_EXCLUDE}',
    # 5. Diversified high-margin B2B verticals (legal, healthcare, construction, real estate, manufacturing, media)
    f'"law firm" OR "immigration law" ("managing partner" OR "founder") "client portal" OR "intake" {_EXA_EXCLUDE}',
    f'"dental" OR "medspa" "multi-location" ("founder" OR "operations") "patient" {_EXA_EXCLUDE}',
    f'"commercial real estate" OR "architecture firm" ("managing partner" OR "principal") "projects" {_EXA_EXCLUDE}',
    f'"custom manufacturing" OR "contract manufacturing" "quote" ("about" OR "leadership") {_EXA_EXCLUDE}',
    f'"solar" OR "hvac" "commercial" ("founder" OR "operations") "scheduling" OR "dispatch" {_EXA_EXCLUDE}',
    f'"podcast agency" OR "video production" "b2b" ("founder" OR "contact") {_EXA_EXCLUDE}',
    f'"pr agency" OR "communications agency" "b2b" ("founder" OR "partner") {_EXA_EXCLUDE}',
    f'"insurance brokerage" "commercial" ("founder" OR "principal") "claims" OR "quotes" {_EXA_EXCLUDE}',
    f'"clinical research" OR "biotech" "operations" ("founder" OR "team") {_EXA_EXCLUDE}',
    f'"ecommerce brand" "wholesale" "erp" OR "inventory" ("founder" OR "team") {_EXA_EXCLUDE}',
]

HN_QUERIES = [
    "Show HN AI workflow",
    "Show HN SaaS dashboard",
    "Ask HN looking for developer MVP",
    "Ask HN n8n Zapier automation internal",
]


def _extract_domain(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parsed = urllib.parse.urlparse(url if "://" in url else f"https://{url}")
        host = (parsed.hostname or "").lower().strip()
        if host.startswith("www."):
            host = host[4:]
        if not host or "." not in host:
            return None
        if any(host == b or host.endswith(f".{b}") for b in BLOCKED_DOMAINS):
            return None
        return host
    except ValueError:
        return None


def _http_get(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _clean_hn_company(title: str, domain: str) -> str:
    cleaned = re.sub(r"^(Show HN|Ask HN|Launch HN)\s*:\s*", "", title or "", flags=re.I).strip()
    cleaned = re.split(r"\s+[–—\-|:]\s+|\s*[\(\[]", cleaned, maxsplit=1)[0].strip(" .:-–—")
    if 2 <= len(cleaned) <= 45 and len(cleaned.split()) <= 5:
        return cleaned
    return domain


def _pick_snippet_email(emails: list[str], domain: str) -> str | None:
    valid: list[str] = []
    for em in emails:
        em_l = em.strip().lower()
        if "@" not in em_l:
            continue
        local, em_dom = em_l.split("@", 1)
        if any(em_l.endswith(f".{ext}") for ext in ("png", "jpg", "jpeg", "svg", "webp", "gif", "css", "js")):
            continue
        if local in BLOCKED_EMAIL_PREFIXES or any(local.startswith(p + "+") for p in BLOCKED_EMAIL_PREFIXES):
            continue
        if em_dom == domain or em_dom.endswith(f".{domain}"):
            valid.append(em_l)
    personal = [e for e in valid if e.split("@", 1)[0] not in ROLE_EMAIL_PREFIXES]
    return personal[0] if personal else (valid[0] if valid else None)


def _scout_hn_algolia(limit_per_query: int = 8) -> list[dict[str, Any]]:
    leads: list[dict[str, Any]] = []
    seen_domains: set[str] = set()
    feed_urls = [
        f"https://hn.algolia.com/api/v1/search_by_date?tags=show_hn&hitsPerPage={limit_per_query * 2}",
        *[
            f"https://hn.algolia.com/api/v1/search_by_date?query={urllib.parse.quote(q)}&hitsPerPage={limit_per_query}"
            for q in HN_QUERIES
        ],
    ]
    for url in feed_urls:
        try:
            data = json.loads(_http_get(url, timeout=15))
        except Exception:
            continue
        for hit in data.get("hits", []):
            story_url = hit.get("url") or ""
            text = hit.get("story_text") or hit.get("comment_text") or ""
            title = hit.get("title") or hit.get("story_title") or ""
            urls = URL_RE.findall(text)
            emails = EMAIL_RE.findall(text)
            candidate_url = story_url or (urls[0] if urls else "")
            domain = _extract_domain(candidate_url)
            if not domain and emails:
                em_dom = emails[0].split("@", 1)[1].lower()
                if em_dom not in BLOCKED_DOMAINS:
                    domain = em_dom
                    candidate_url = f"https://{domain}"
            if not domain or domain in seen_domains:
                continue
            seen_domains.add(domain)
            leads.append(
                {
                    "source": "hackernews",
                    "source_url": f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
                    "company_name": _clean_hn_company(title, domain),
                    "domain": domain,
                    "website_url": candidate_url,
                    "contact_email": _pick_snippet_email(emails, domain),
                    "raw_signal": f"HN Author: {hit.get('author') or ''}\nTitle: {title}\n{text[:1500]}".strip(),
                }
            )
    return leads


def _scout_exa(queries: list[str], num_results: int = 10) -> list[dict[str, Any]]:
    leads: list[dict[str, Any]] = []
    for idx, q in enumerate(queries):
        if idx > 0:
            time.sleep(1.5)
        try:
            proc = subprocess.run(
                [
                    "/home/karan/.local/bin/mcporter",
                    "call",
                    "exa.web_search_exa",
                    f"query={q}",
                    f"numResults={num_results}",
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if "rate limit" in f"{proc.stdout}\n{proc.stderr}".lower() or proc.returncode != 0:
                out = ""
            else:
                out = proc.stdout
        except Exception:
            out = ""

        if not out.strip():
            # Fallback to treg.web.search (:free -> paid) when Exa MCP rate-limits
            try:
                from oxflow_os.treg_client import web_search as treg_web_search

                q_label = re.sub(r"-site:\S+", "", q).strip()
                for item in treg_web_search(q, limit=num_results, contents=True):
                    page_url = (item.get("url") or "").strip()
                    domain = _extract_domain(page_url)
                    if not domain:
                        continue
                    title = (item.get("title") or "").strip()
                    snippet = (item.get("snippet") or item.get("text") or "").strip()
                    emails = EMAIL_RE.findall(snippet)
                    valid_email = _pick_snippet_email(emails, domain)
                    leads.append(
                        {
                            "source": "treg_search",
                            "source_url": page_url,
                            "company_name": re.split(r"\s*[|·—–:]\s*|\s+-\s+", title)[0].strip()[:90] or domain,
                            "domain": domain,
                            "website_url": f"https://{domain}",
                            "contact_email": valid_email,
                            "raw_signal": f"Query: {q_label}\n{title}\n{snippet[:1400]}",
                        }
                    )
            except Exception:
                pass
            continue

        # Parse Exa mcporter text blocks: Title: ..., URL: ..., Highlights: ...
        blocks = re.split(r"\nTitle:\s*", "\n" + out)
        for blk in blocks[1:]:
            lines = blk.splitlines()
            title = lines[0].strip() if lines else ""
            url_match = re.search(r"^URL:\s*(https?://\S+)", blk, re.M)
            if not url_match:
                continue
            page_url = url_match.group(1).strip()
            domain = _extract_domain(page_url)
            if not domain:
                continue
            emails = EMAIL_RE.findall(blk)
            valid_email = _pick_snippet_email(emails, domain)
            clean_blk = blk[:1600]
            q_label = re.sub(r"-site:\S+", "", q).strip()
            leads.append(
                {
                    "source": "exa_search",
                    "source_url": page_url,
                    "company_name": re.split(r"\s*[|·—–:]\s*|\s+-\s+", title)[0].strip()[:90] or domain,
                    "domain": domain,
                    "website_url": f"https://{domain}",
                    "contact_email": valid_email,
                    "raw_signal": f"Query: {q_label}\n{clean_blk}",
                }
            )
    return leads


def _scout_github(limit: int = 10) -> list[dict[str, Any]]:
    """Find active AI / SaaS / Next.js startups or builders on GitHub with public sites & emails."""
    leads: list[dict[str, Any]] = []
    seen_domains: set[str] = set()
    try:
        proc = subprocess.run(
            [
                "gh",
                "api",
                f"search/repositories?q=nextjs+OR+ai-agent+OR+saas+in:description+stars:15..600&sort=updated&per_page={limit * 2}",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if proc.returncode != 0:
            return leads
        items = json.loads(proc.stdout).get("items", [])
        for repo in items:
            homepage = repo.get("homepage") or ""
            owner = (repo.get("owner") or {}).get("login") or ""
            domain = _extract_domain(homepage)
            owner_profile: dict[str, Any] = {}
            if owner:
                uproc = subprocess.run(
                    ["gh", "api", f"users/{owner}"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if uproc.returncode == 0:
                    owner_profile = json.loads(uproc.stdout)
                    if not domain:
                        domain = _extract_domain(owner_profile.get("blog") or "")
                        homepage = owner_profile.get("blog") or ""
            if not domain or domain in seen_domains:
                continue
            seen_domains.add(domain)
            owner_name = (owner_profile.get("name") or "").strip()
            is_user = owner_profile.get("type") == "User" and owner_name and len(owner_name.split()) >= 2
            em = (owner_profile.get("email") or "").strip().lower() or None
            leads.append(
                {
                    "source": "github_orgs",
                    "source_url": repo.get("html_url") or owner_profile.get("html_url"),
                    "company_name": (owner_name if not is_user else None) or repo.get("name") or owner or domain,
                    "domain": domain,
                    "website_url": homepage if homepage.startswith("http") else f"https://{domain}",
                    "contact_name": owner_name if is_user else None,
                    "contact_role": "Founder / Builder" if is_user else None,
                    "contact_email": em,
                    "location": owner_profile.get("location"),
                    "raw_signal": f"GitHub Repo: {repo.get('full_name')}\nDesc: {repo.get('description') or ''}\nStars: {repo.get('stargazers_count')}",
                }
            )
            if len(leads) >= limit:
                break
    except Exception:
        pass
    return leads


_ATS_OR_ENTERPRISE_HINTS = (
    "greenhouse",
    "lever.co",
    "ashbyhq",
    "workday",
    "myworkdayjobs",
    "workable",
    "bamboohr",
    "breezy",
    "rippling",
    "smartrecruiters",
    "icims",
    "recruitee",
    "fortune 500",
    "global",
    "enterprise",
)


def _scout_remote_jobs(limit: int = 5) -> list[dict[str, Any]]:
    """Mine RemoteOK API for small/mid product teams hiring Next.js / AI / Automation engineers."""
    leads: list[dict[str, Any]] = []
    try:
        raw = _http_get("https://remoteok.com/api", timeout=15)
        data = json.loads(raw)
        keywords = ("next", "typescript", "react", "ai", "automation", "llm", "full-stack", "fullstack")
        count = 0
        for job in data[1:]:
            if not isinstance(job, dict):
                continue
            blob = f"{job.get('position','')} {job.get('description','')} {' '.join(job.get('tags') or [])}".lower()
            if not any(k in blob for k in keywords):
                continue
            company = (job.get("company") or "").strip()
            if not company or any(bad in company.lower() for bad in _ATS_OR_ENTERPRISE_HINTS):
                continue
            apply_url = job.get("apply_url") or job.get("url") or ""
            urls = URL_RE.findall(job.get("description") or "")
            domain = None
            site = None
            for candidate in [apply_url, *urls]:
                d = _extract_domain(candidate)
                if d and "remoteok" not in d and not any(h in d for h in _ATS_OR_ENTERPRISE_HINTS):
                    domain = d
                    site = f"https://{d}"
                    break
            if not domain:
                continue
            leads.append(
                {
                    "source": "remoteok_hiring_signal",
                    "source_url": job.get("url"),
                    "company_name": company,
                    "domain": domain,
                    "website_url": site,
                    "location": job.get("location"),
                    "raw_signal": f"Hiring Signal: {job.get('position')}\nCompany: {company}\nTags: {job.get('tags')}",
                }
            )
            count += 1
            if count >= limit:
                break
    except Exception:
        pass
    return leads


def _scout_wwr_rss(limit: int = 4) -> list[dict[str, Any]]:
    """Mine WeWorkRemotely RSS for active small product/engineering teams."""
    leads: list[dict[str, Any]] = []
    try:
        xml_text = _http_get("https://weworkremotely.com/categories/remote-programming-jobs.rss", timeout=15)
        root = ET.fromstring(xml_text)
        count = 0
        for item in root.findall("./channel/item"):
            title = item.findtext("title") or ""
            link = item.findtext("link") or ""
            desc = item.findtext("description") or ""
            if not any(w in (title + desc).lower() for w in ("ai", "next.js", "typescript", "automation", "saas", "mvp")):
                continue
            urls = URL_RE.findall(desc)
            domain = None
            for u in urls:
                d = _extract_domain(u)
                if d and "weworkremotely" not in d and not any(h in d for h in _ATS_OR_ENTERPRISE_HINTS):
                    domain = d
                    break
            if not domain:
                continue
            company = title.split(":")[0].strip() if ":" in title else domain
            leads.append(
                {
                    "source": "wwr_hiring_signal",
                    "source_url": link,
                    "company_name": company,
                    "domain": domain,
                    "website_url": f"https://{domain}",
                    "raw_signal": f"WWR Role: {title}\n{re.sub('<[^>]+>', ' ', desc)[:1000]}",
                }
            )
            count += 1
            if count >= limit:
                break
    except Exception:
        pass
    return leads


def ingest_manual_lead(
    *,
    company_name: str,
    website_url: str,
    raw_signal: str = "Manual target added by founder",
    contact_email: str | None = None,
    contact_name: str | None = None,
) -> int | None:
    domain = _extract_domain(website_url)
    if not domain:
        return None
    with get_conn() as conn:
        lead_id, _ = upsert_lead(
            conn,
            source="manual",
            source_url=website_url,
            company_name=company_name,
            domain=domain,
            website_url=website_url if website_url.startswith("http") else f"https://{domain}",
            raw_signal=raw_signal,
            contact_email=contact_email,
            contact_name=contact_name,
        )
        return lead_id


def run_scout(*, max_exa_queries: int = 3) -> dict[str, Any]:
    """Run one Scout cycle across Exa, HN, GitHub, RemoteOK, and WWR."""
    started = utcnow_iso()
    discovered: list[dict[str, Any]] = []

    with get_conn() as conn:
        row = conn.execute("SELECT value FROM kv_state WHERE key = 'exa_cursor'").fetchone()
        cursor = int(row["value"]) if row else 0
        chosen_queries = [EXA_QUERY_POOL[(cursor + i) % len(EXA_QUERY_POOL)] for i in range(max_exa_queries)]
        next_cursor = (cursor + max_exa_queries) % len(EXA_QUERY_POOL)
        conn.execute(
            "INSERT OR REPLACE INTO kv_state(key, value, updated_at) VALUES ('exa_cursor', ?, ?)",
            (str(next_cursor), utcnow_iso()),
        )

    discovered.extend(_scout_exa(chosen_queries, num_results=10))
    discovered.extend(_scout_hn_algolia(limit_per_query=6))
    discovered.extend(_scout_github(limit=8))
    discovered.extend(_scout_remote_jobs(limit=5))
    discovered.extend(_scout_wwr_rss(limit=4))

    inserted = 0
    merged = 0
    with get_conn() as conn:
        for item in discovered:
            lid, is_new = upsert_lead(
                conn,
                source=item["source"],
                source_url=item.get("source_url"),
                company_name=item["company_name"],
                domain=item["domain"],
                website_url=item.get("website_url"),
                raw_signal=item.get("raw_signal", ""),
                contact_name=item.get("contact_name"),
                contact_role=item.get("contact_role"),
                contact_email=item.get("contact_email"),
                location=item.get("location"),
            )
            if lid is not None:
                if is_new:
                    inserted += 1
                else:
                    merged += 1

        summary = f"Scanned {len(discovered)} candidates; {inserted} new leads added, {merged} updated."
        log_agent_run(conn, "Scout", "ok", inserted, summary, started)

    return {"scanned": len(discovered), "inserted": inserted, "merged": merged}
