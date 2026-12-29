"""Agent 2: Enricher - Website OSINT, contact extraction, tech-stack & MX verification."""

from __future__ import annotations

import json
import re
import subprocess
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import dns.resolver
from bs4 import BeautifulSoup

from oxflow_os.config import BLOCKED_DOMAINS, BLOCKED_EMAIL_PREFIXES, ROLE_EMAIL_PREFIXES
from oxflow_os.db import add_suppression, get_conn, is_suppressed, log_agent_run, utcnow_iso
from oxflow_os.verifier import resolve_mx_status, verify_email_deliverability

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")

TECH_SIGNALS = {
    "webflow": ["webflow", "website-files.com"],
    "framer": ["framer.com", "framerusercontent"],
    "shopify": ["cdn.shopify.com", "myshopify.com"],
    "nextjs": ["_next/static", "__next_f"],
    "zapier_make_n8n": ["zapier", "make.com", "integromat", "n8n"],
    "airtable_notion": ["airtable", "notion.so", "typeform"],
    "stripe": ["js.stripe.com", "stripe"],
    "ai_mentions": ["ai agent", "llm", "openai", "anthropic", "claude", "automation", "copilot"],
    "agency_signals": ["webflow studio", "framer studio", "design studio", "branding agency", "branding studio", "product studio", "creative agency", "creative studio"],
}

SUBPATHS = ["", "/about", "/about-us", "/team", "/company", "/founders", "/leadership", "/contact", "/imprint", "/privacy"]

_NON_PERSON_WORDS = {
    "about", "contact", "team", "studio", "agency", "design", "privacy", "terms", "menu", "home",
    "shop", "store", "brand", "founder", "cofounder", "ceo", "cto", "coo", "partner", "partners",
    "manager", "director", "webflow", "framer", "shopify", "stripe", "plaid", "blog", "news",
    "help", "support", "hello", "info", "work", "login", "signup", "waitlist", "pricing",
    "features", "security", "solutions", "services", "products", "company", "careers", "remote",
    "united", "states", "new", "york", "san", "francisco", "los", "angeles", "london", "dublin",
    "canada", "inc", "llc", "ltd", "gmbh", "group", "media", "digital", "creative", "software",
    "labs", "ai", "app", "apps", "platform", "system", "systems", "wholesale", "order", "form",
    "all", "rights", "reserved", "learn", "more", "get", "started", "read", "book", "call",
    "free", "view", "our", "the", "and", "for", "with", "your", "cookies", "policy", "copyright",
    "meet", "leadership", "executive", "management", "overview", "mission", "vision", "press",
    "fullstack", "full-stack", "frontend", "backend", "dev", "developer", "developers",
    "engineer", "engineers", "engineering", "architect", "senior", "junior", "staff",
    "principal", "head", "chief", "officer", "director", "consultant", "freelance",
    "co", "corp", "ltd", "llc", "collective", "capital", "ventures", "talent", "talents",
    "of", "in", "at", "by", "on", "to", "from", "as", "or", "an", "is", "play", "facts",
}

_NAME_BEFORE_ROLE_RE = re.compile(
    r"\b([A-Z][a-zA-Z'’\-]{1,15}\s+[A-Z][a-zA-Z'’\-]{1,18})\s*[,|•·—–\-:]+\s*"
    r"(?i:(Co-?Founder(?:\s*(?:&|and)\s*(?:CEO|CTO|COO))?|Founder(?:\s*(?:&|and)\s*(?:CEO|CTO|COO))?|CEO|Managing Partner|Managing Director|Owner))\b"
)
_ROLE_BEFORE_NAME_RE = re.compile(
    r"\b(?i:(?:Founded by|Co-?Founder(?:\s*(?:&|and)\s*(?:CEO|CTO))?|Founder(?:\s*(?:&|and)\s*(?:CEO|CTO))?|Managing Partner))\s*[:\-–—]?\s*"
    r"([A-Z][a-zA-Z'’\-]{1,15}\s+[A-Z][a-zA-Z'’\-]{1,18})\b"
)


def _is_plausible_person_name(name: str | None, company_name: str = "") -> bool:
    if not name:
        return False
    clean = " ".join(name.strip().split())
    if not (5 <= len(clean) <= 38):
        return False
    if company_name and (clean.lower() == company_name.strip().lower() or clean.split()[0].lower() == company_name.strip().lower()):
        return False
    words = clean.split()
    if not (2 <= len(words) <= 3):
        return False
    for idx, w in enumerate(words):
        stripped = w.rstrip(".")
        if idx == len(words) - 1 and len(stripped) == 1 and stripped.isalpha():
            # Reject truncated initials like "Anya C." when we can look for full name, unless middle initial
            return False
        if w.isupper():
            return False
        if not re.match(r"^[A-Z][a-zA-Z'’\-]{1,17}$", w):
            return False
        if w.lower().strip("'’.-") in _NON_PERSON_WORDS:
            return False
    return True


def _extract_person_from_jsonld(soup: BeautifulSoup, company_name: str) -> tuple[str | None, str | None]:
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        stack: list[Any] = [payload]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            for key in ("founder", "founders", "creator"):
                val = node.get(key)
                if val:
                    stack.append(val)
            node_type = str(node.get("@type") or "").lower()
            if node_type == "person" or "founder" in str(node.get("jobTitle") or "").lower() or "ceo" in str(node.get("jobTitle") or "").lower():
                nm = str(node.get("name") or "").strip()
                role = str(node.get("jobTitle") or "Founder").strip()
                if _is_plausible_person_name(nm, company_name):
                    return nm, role[:60]
            for v in node.values():
                if isinstance(v, (dict, list)):
                    stack.append(v)
    return None, None


def _extract_person_from_text(text: str, company_name: str) -> tuple[str | None, str | None]:
    for m in _NAME_BEFORE_ROLE_RE.finditer(text):
        nm, role = m.group(1).strip(), m.group(2).strip()
        if _is_plausible_person_name(nm, company_name):
            return nm, role
    for m in _ROLE_BEFORE_NAME_RE.finditer(text):
        nm = m.group(1).strip()
        if _is_plausible_person_name(nm, company_name):
            return nm, "Founder"
    return None, None


def _name_from_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    local = email.split("@", 1)[0].strip().lower()
    if local in ROLE_EMAIL_PREFIXES or local in BLOCKED_EMAIL_PREFIXES:
        return None
    parts = [p for p in re.split(r"[._]", local) if p]
    if len(parts) == 2 and all(p.isalpha() and 2 <= len(p) <= 15 for p in parts):
        if not any(p in ROLE_EMAIL_PREFIXES or p in BLOCKED_EMAIL_PREFIXES for p in parts):
            return f"{parts[0].capitalize()} {parts[1].capitalize()}"
    return None


def _ascii_slug(word: str) -> str:
    norm = unicodedata.normalize("NFKD", word).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z]", "", norm.lower())


def _generate_name_emails(contact_name: str | None, domain: str) -> list[str]:
    if not _is_plausible_person_name(contact_name):
        return []
    parts = [_ascii_slug(p) for p in contact_name.strip().split()]
    parts = [p for p in parts if len(p) >= 2]
    if len(parts) < 2:
        return []
    first, last = parts[0], parts[-1]
    cands = [
        f"{first}@{domain}",
        f"{first}.{last}@{domain}",
        f"{first[0]}{last}@{domain}",
        f"{first[0]}.{last}@{domain}",
    ]
    return [c for c in cands if _is_valid_outreach_email(c, domain)]


def _parse_exa_founder_output(out: str, company_name: str, domain: str) -> dict[str, Any]:
    found_emails: list[str] = []
    person_name: str | None = None
    person_role: str | None = None
    snippet_texts: list[str] = []

    blocks = re.split(r"\r?\nTitle:\s*", "\n" + out)
    comp_token = (company_name or "").strip().lower().split()[0] if company_name else ""
    dom_stem = domain.split(".")[0].lower()

    for blk in blocks[1:]:
        blk_low = blk.lower()
        relevant = (domain in blk_low) or (len(dom_stem) >= 4 and dom_stem in blk_low) or (len(comp_token) >= 4 and comp_token in blk_low)
        if not relevant:
            continue

        for em in EMAIL_RE.findall(blk):
            if _is_valid_outreach_email(em, domain):
                found_emails.append(em.lower())

        lines = blk.splitlines()
        title_line = lines[0].strip() if lines else ""
        if not person_name:
            t_cand = re.split(r"\s*[·|—–\-:]\s*", title_line, maxsplit=1)[0].strip()
            if _is_plausible_person_name(t_cand, company_name) and any(
                r in title_line.lower() or r in blk_low for r in ("founder", "co-founder", "cofounder", "ceo", "managing partner", "owner")
            ):
                person_name = t_cand
                person_role = "Founder"

        if not person_name:
            nm, rl = _extract_person_from_text(blk, company_name)
            if nm:
                person_name, person_role = nm, rl

        url_m = re.search(r"^URL:\s*(https?://\S+)", blk, re.M)
        if url_m and domain in url_m.group(1).lower():
            cleaned = re.sub(r"\s+", " ", blk).strip()
            snippet_texts.append(cleaned[:700])

    return {
        "emails": sorted(set(found_emails)),
        "contact_name": person_name,
        "contact_role": person_role,
        "excerpt": " | ".join(snippet_texts)[:1400],
        "rate_limited": False,
    }


def _exa_lookup_founder(company_name: str, domain: str) -> dict[str, Any]:
    """Use Exa web search as fallback to locate a named founder, role, and domain emails."""
    query = f'"{domain}" OR "{company_name}" founder OR co-founder OR ceo OR "managing partner"'
    try:
        proc = subprocess.run(
            [
                "/home/karan/.local/bin/mcporter",
                "call",
                "exa.web_search_exa",
                f"query={query}",
                "numResults=4",
            ],
            capture_output=True,
            text=True,
            timeout=18,
            check=False,
        )
        combined_err = f"{proc.stdout}\n{proc.stderr}".lower()
        if "rate limit" in combined_err:
            return {"emails": [], "contact_name": None, "contact_role": None, "excerpt": "", "rate_limited": True}
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"emails": [], "contact_name": None, "contact_role": None, "excerpt": "", "rate_limited": False}
        return _parse_exa_founder_output(proc.stdout, company_name, domain)
    except Exception:
        return {"emails": [], "contact_name": None, "contact_role": None, "excerpt": "", "rate_limited": False}


def check_mx(domain: str) -> tuple[bool, list[str], bool]:
    hosts, temp_err, _detail = resolve_mx_status(domain)
    return len(hosts) > 0, hosts[:5], temp_err


def _fetch_html(url: str, timeout: int = 6) -> str | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_host = (urllib.parse.urlparse(resp.geturl()).hostname or "").lower().removeprefix("www.")
            if any(final_host == b or final_host.endswith(f".{b}") for b in BLOCKED_DOMAINS):
                return None
            ctype = resp.headers.get("Content-Type", "")
            if "text/html" not in ctype and "application/xhtml" not in ctype and ctype != "":
                return None
            return resp.read(350_000).decode("utf-8", errors="ignore")
    except Exception:
        return None


def _is_valid_outreach_email(email: str, target_domain: str) -> bool:
    email = email.strip().lower()
    if "@" not in email:
        return False
    local, dom = email.split("@", 1)
    if any(dom.endswith(f".{ext}") for ext in ("png", "jpg", "jpeg", "svg", "webp", "gif", "css", "js", "woff2")):
        return False
    local_parts = [p for p in re.split(r"[._+-]", local) if p]
    if local in BLOCKED_EMAIL_PREFIXES or any(p in BLOCKED_EMAIL_PREFIXES for p in local_parts):
        return False
    if any(marker in local for marker in ("career", "jobs", "recruit", "hiring", "talent", "noreply", "donotreply")):
        return False
    if "example" in dom or "sentry" in dom or "wixpress" in dom:
        return False
    # Prefer emails on the target domain or closely related domain
    return dom == target_domain or dom.endswith(f".{target_domain}") or target_domain in dom


def _pick_best_email(candidates: list[str], target_domain: str) -> tuple[str | None, str]:
    cleaned: list[str] = []
    seen = set()
    for em in candidates:
        e = em.strip().lower()
        if e not in seen and _is_valid_outreach_email(e, target_domain):
            seen.add(e)
            cleaned.append(e)

    if not cleaned:
        return None, "none"

    # Prefer named/founder email over generic role email
    personal = [e for e in cleaned if e.split("@", 1)[0] not in ROLE_EMAIL_PREFIXES]
    if personal:
        return personal[0], "high"

    # Otherwise prefer hello/hi/founders/contact
    priority = ["founders", "founder", "hello", "hi", "contact", "team", "work", "studio", "info"]
    for prefix in priority:
        for e in cleaned:
            if e.split("@", 1)[0] == prefix:
                return e, "medium"
    return cleaned[0], "medium"


def _clean_company_name(raw_name: str, og_site_name: str, title: str, domain: str) -> str:
    """Derive a clean, human-readable brand name instead of long SEO page titles."""
    generic_titles = {
        "about", "about us", "us", "faq", "home", "contact", "work", "services", "solutions",
        "pricing", "features", "blog", "careers", "join waitlist", "join the waitlist", "waitlist",
        "early access", "press kit", "press kit.", "get in touch", "info", "menu", "our team", "team",
        "case studies", "portfolio", "projects", "reviews", "testimonials", "terms", "privacy",
        "github", "linkedin", "x", "twitter", "youtube", "notion",
    }
    for candidate in (og_site_name, raw_name, title):
        c = re.sub(r"^[\s→•·|\-–—]+", "", (candidate or "").strip())
        c = re.sub(
            r"^(about us|about|home|contact|work|services|solutions|pricing|features|blog|join the waitlist|join waitlist|early access|our team)\s*[:|\-·]?\s*",
            "",
            c,
            flags=re.I,
        )
        c = re.split(r"\s*[|·—–:]\s*|\s+-\s+", c)[0].strip(" →•·|-–—")
        words = c.split()
        if (
            1 <= len(words) <= 3
            and 3 <= len(c) <= 32
            and c.lower() not in generic_titles
            and not any(bad in c.lower() for bad in ("agency in ", "studio in ", "seed to ", "marketing and "))
        ):
            return c
    stem = domain.split(".")[0].replace("-", " ").replace("_", " ").strip()
    if domain.endswith(".studio") and "studio" not in stem.lower():
        return f"{stem.title()} Studio"
    if domain.endswith(".agency") and "agency" not in stem.lower():
        return f"{stem.title()} Agency"
    return stem.title() or domain


def _extract_site_intelligence(base_url: str, domain: str, raw_company: str = "") -> dict[str, Any]:
    all_emails: list[str] = []
    texts: list[str] = []
    raw_html_combined = ""
    title = ""
    og_site_name = ""
    meta_desc = ""
    person_name: str | None = None
    person_role: str | None = None

    base = base_url.rstrip("/")
    for sub in SUBPATHS:
        url = f"{base}{sub}" if sub else base
        html_doc = _fetch_html(url)
        if not html_doc:
            continue
        raw_html_combined += "\n" + html_doc[:100_000]
        soup = BeautifulSoup(html_doc, "html.parser")
        if not og_site_name:
            og_site = soup.find("meta", attrs={"property": "og:site_name"})
            if og_site and og_site.get("content"):
                og_site_name = str(og_site["content"]).strip()[:80]
        if not title and soup.title and soup.title.string:
            title = soup.title.string.strip()[:160]
        if not meta_desc:
            m = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
            if m and m.get("content"):
                meta_desc = str(m["content"]).strip()[:300]

        company_hint = _clean_company_name(raw_company, og_site_name, title, domain)
        if not person_name:
            j_name, j_role = _extract_person_from_jsonld(soup, company_hint)
            if j_name:
                person_name, person_role = j_name, j_role

        for a in soup.find_all("a", href=True):
            href = str(a["href"])
            if href.lower().startswith("mailto:"):
                addr = urllib.parse.unquote(href.split(":", 1)[1].split("?")[0]).strip()
                if addr:
                    all_emails.append(addr)

        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        page_text = " ".join(soup.get_text(" ").split())
        all_emails.extend(EMAIL_RE.findall(page_text))
        if page_text:
            texts.append(page_text[:1200])
            if not person_name:
                t_name, t_role = _extract_person_from_text(page_text, company_hint)
                if t_name:
                    person_name, person_role = t_name, t_role

        # Stop early only once we have BOTH a personal email AND a named contact + site context
        best_so_far, conf = _pick_best_email(all_emails, domain)
        if best_so_far and conf == "high" and person_name and len(texts) >= 2:
            break

    combined_lower = (raw_html_combined + " " + " ".join(texts)).lower()
    detected_signals = [
        sig for sig, needles in TECH_SIGNALS.items() if any(n in combined_lower for n in needles)
    ]

    best_email, confidence = _pick_best_email(all_emails, domain)
    return {
        "og_site_name": og_site_name,
        "title": title,
        "meta_description": meta_desc,
        "excerpt": " | ".join(texts)[:2200],
        "emails_found": sorted(set(e.lower() for e in all_emails if _is_valid_outreach_email(e, domain))),
        "best_email": best_email,
        "email_confidence": confidence,
        "contact_name": person_name,
        "contact_role": person_role,
        "tech_signals": detected_signals,
    }


def _probe_candidates(candidates: list[str], *, allow_catch_all: bool) -> tuple[str | None, str, str, str]:
    """Probe candidates in order; returns (chosen_email, confidence, smtp_status, smtp_detail)."""
    last_status = "no_email"
    last_detail = "No reachable email candidate"
    for cand in candidates:
        res = verify_email_deliverability(cand, allow_catch_all=allow_catch_all)
        last_status = res.status
        last_detail = res.detail
        local = cand.split("@", 1)[0]
        conf = "high" if local not in ROLE_EMAIL_PREFIXES else "medium"
        if res.deliverable:
            return cand, conf, res.status, res.detail
        if res.status == "temp_unavailable" and allow_catch_all:
            return cand, conf, res.status, res.detail
        # Catch-all / IP-policy cannot validate guessed permutations safely; stop permutation loop early
        if not allow_catch_all and res.status in ("catch_all", "mx_ip_policy"):
            return None, "none", res.status, res.detail
    return None, "none", last_status, last_detail


def run_enricher(*, batch_size: int = 12) -> dict[str, Any]:
    """Enrich discovered leads with site scrape, founder lookup, email extraction, and MX validation."""
    started = utcnow_iso()
    processed = 0
    with_email = 0
    exa_lookups = 0
    exa_disabled = False

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM leads WHERE status = 'discovered' ORDER BY id ASC LIMIT ?",
            (batch_size,),
        ).fetchall()

    for row in rows:
        processed += 1
        domain = row["domain"]
        base_url = row["website_url"] or f"https://{domain}"
        mx_ok, mx_list, mx_temp_err = check_mx(domain)
        if mx_temp_err:
            # Transient DNS timeout: keep lead in 'discovered' to retry on next cycle
            continue
        intel = _extract_site_intelligence(base_url, domain, row["company_name"] or "")
        company_clean = _clean_company_name(row["company_name"], intel.get("og_site_name", ""), intel.get("title", ""), domain)

        contact_name = row["contact_name"] if _is_plausible_person_name(row["contact_name"], company_clean) else None
        contact_role = row["contact_role"]
        if not contact_name and _is_plausible_person_name(intel.get("contact_name"), company_clean):
            contact_name = intel["contact_name"]
            contact_role = contact_role or intel.get("contact_role")

        # Run Exa fallback (capped per batch) when MX is valid and we still lack a personal email or founder name
        if mx_ok and not exa_disabled and exa_lookups < 3 and (intel.get("email_confidence") != "high" or not contact_name):
            exa_lookups += 1
            exa_res = _exa_lookup_founder(company_clean, domain)
            if exa_res.get("rate_limited"):
                exa_disabled = True
            else:
                time.sleep(1.0)
            for em in exa_res["emails"]:
                if em not in intel["emails_found"]:
                    intel["emails_found"].append(em)
            if not contact_name and _is_plausible_person_name(exa_res.get("contact_name"), company_clean):
                contact_name = exa_res["contact_name"]
                contact_role = contact_role or exa_res.get("contact_role")
                intel["contact_name"] = contact_name
                intel["contact_role"] = contact_role
            if len(intel.get("excerpt") or "") < 200 and exa_res.get("excerpt"):
                intel["excerpt"] = (intel.get("excerpt", "") + " | " + exa_res["excerpt"]).strip(" |")[:2200]
            intel["best_email"], intel["email_confidence"] = _pick_best_email(intel["emails_found"], domain)

        # Build ordered candidate pools: 1) published personal, 2) strict-SMTP guessed name@domain, 3) published role
        published_personal: list[str] = []
        published_role: list[str] = []
        raw_pool = list(intel.get("emails_found", []))
        if row["contact_email"] and _is_valid_outreach_email(row["contact_email"], domain):
            raw_pool.append(row["contact_email"].strip().lower())
        for em in raw_pool:
            local = em.split("@", 1)[0]
            if local not in ROLE_EMAIL_PREFIXES:
                if em not in published_personal:
                    published_personal.append(em)
            elif em not in published_role:
                published_role.append(em)

        chosen_email: str | None = None
        confidence = "none"
        smtp_status = "no_mx" if not mx_ok else "no_email"
        smtp_detail = "No valid MX records" if not mx_ok else "No reachable email found on site"

        if mx_ok:
            if published_personal:
                chosen_email, confidence, smtp_status, smtp_detail = _probe_candidates(
                    published_personal[:4], allow_catch_all=True
                )
            if not chosen_email and contact_name:
                guessed = [g for g in _generate_name_emails(contact_name, domain) if g not in published_personal]
                if guessed:
                    chosen_email, confidence, smtp_status, smtp_detail = _probe_candidates(
                        guessed[:4], allow_catch_all=False
                    )
            if not chosen_email and contact_name and len(contact_name.strip().split()) >= 2:
                try:
                    from oxflow_os.treg_client import find_work_email

                    treg_email, _tconf, treg_verified = find_work_email(domain=domain, full_name=contact_name, verify=True)
                    if treg_email and _is_valid_outreach_email(treg_email, domain):
                        chosen_email = treg_email
                        confidence = "high"
                        if treg_verified:
                            smtp_status = "deliverable"
                            smtp_detail = "treg.people.email.find verified"
                        else:
                            v_treg = verify_email_deliverability(treg_email, allow_catch_all=True)
                            smtp_status = v_treg.status
                            smtp_detail = v_treg.detail
                except Exception:
                    pass
            if not chosen_email and published_role:
                chosen_email, confidence, smtp_status, smtp_detail = _probe_candidates(
                    published_role[:4], allow_catch_all=True
                )

        if chosen_email:
            inferred = _name_from_email(chosen_email)
            local = chosen_email.split("@", 1)[0].lower()
            local_parts = [p for p in re.split(r"[._+-]", local) if p]
            domain_stem = domain.split(".", 1)[0].lower()
            company_slug = re.sub(r"[^a-z0-9]", "", company_clean.lower())
            is_brand_mailbox = local in {domain_stem, company_slug}
            has_nonperson_token = (
                local in ROLE_EMAIL_PREFIXES
                or local in BLOCKED_EMAIL_PREFIXES
                or any(p in ROLE_EMAIL_PREFIXES or p in BLOCKED_EMAIL_PREFIXES for p in local_parts)
            )
            if not has_nonperson_token and not is_brand_mailbox:
                # Never greet tarun@ as "Hi Arjun," if the mailbox explicitly belongs to another first name
                email_first = re.split(r"[._-]", local)[0]
                if email_first.isalpha() and 2 <= len(email_first) <= 14:
                    if not contact_name or (contact_name.strip().split()[0].lower() != email_first and not email_first.startswith(contact_name.strip().split()[0].lower()[0])):
                        contact_name = inferred or email_first.capitalize()
            elif not is_brand_mailbox and not contact_name and _is_plausible_person_name(inferred, company_clean):
                contact_name = inferred

        with get_conn() as conn:
            if chosen_email and is_suppressed(conn, email=chosen_email, domain=domain):
                conn.execute(
                    "UPDATE leads SET status = 'suppressed', updated_at = ? WHERE id = ?",
                    (utcnow_iso(), row["id"]),
                )
                continue

            rejected_pool = published_personal + published_role
            if smtp_status == "undeliverable" and not chosen_email and rejected_pool:
                for bad in rejected_pool[:4]:
                    add_suppression(conn, bad, "email", f"smtp_rejected:{smtp_detail[:80]}")

            deliverable_ok = bool(chosen_email and mx_ok and smtp_status in ("deliverable", "catch_all", "mx_ip_policy", "temp_unavailable"))
            if deliverable_ok:
                with_email += 1
            new_status = "enriched" if deliverable_ok else "disqualified"
            rationale = None if new_status == "enriched" else f"Rejected ({smtp_status}): {smtp_detail}"
            conn.execute(
                """
                UPDATE leads
                SET company_name = ?,
                    contact_name = ?,
                    contact_role = COALESCE(?, contact_role),
                    contact_email = ?,
                    email_confidence = ?,
                    mx_valid = ?,
                    mx_records = ?,
                    smtp_status = ?,
                    smtp_detail = ?,
                    smtp_checked_at = ?,
                    enrichment_json = ?,
                    score_rationale = COALESCE(?, score_rationale),
                    status = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    company_clean,
                    contact_name,
                    contact_role,
                    chosen_email,
                    confidence,
                    1 if mx_ok else 0,
                    json.dumps(mx_list),
                    smtp_status,
                    smtp_detail[:300],
                    utcnow_iso(),
                    json.dumps(intel, ensure_ascii=False),
                    rationale,
                    new_status,
                    utcnow_iso(),
                    row["id"],
                ),
            )

    with get_conn() as conn:
        summary = f"Enriched {processed} leads; {with_email} verified with MX + reachable email."
        log_agent_run(conn, "Enricher", "ok", processed, summary, started)

    return {"processed": processed, "verified_with_email": with_email}
