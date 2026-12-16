"""Agent 4: Copywriter - Short, natural, /k-clean founder outreach sequences."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from oxflow_os.config import BANNED_PHRASES, BLOCKED_EMAIL_PREFIXES, OXFLOW_GROUND_TRUTH, ROLE_EMAIL_PREFIXES, SETTINGS
from oxflow_os.db import get_conn, log_agent_run, utcnow_iso
from oxflow_os.llm import generate_json

EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\u2600-\u27BF"
    "]+",
    flags=re.UNICODE,
)
URL_TOKEN_RE = re.compile(r"https?://\S+")


def _strip_dashes_outside_urls(text: str) -> str:
    """Remove em-dashes, en-dashes, and prose hyphens while keeping URLs intact."""
    urls: list[str] = []

    def _hold_url(match: re.Match[str]) -> str:
        urls.append(match.group(0))
        return f"__URL_TOKEN_{len(urls) - 1}__"

    masked = URL_TOKEN_RE.sub(_hold_url, text)
    masked = masked.replace("—", ",").replace("–", ",")
    masked = re.sub(r"\s+-\s+", ", ", masked)
    masked = masked.replace("-", " ")
    masked = re.sub(r"\s+,", ",", masked)
    masked = re.sub(r",\s*,", ",", masked)
    for idx, url in enumerate(urls):
        masked = masked.replace(f"__URL_TOKEN_{idx}__", url)
    return masked


def _sanitize_text(text: str) -> str:
    cleaned = EMOJI_RE.sub("", text)
    for phrase in BANNED_PHRASES:
        cleaned = re.sub(r"\b" + re.escape(phrase) + r"\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = _strip_dashes_outside_urls(cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([,.?!])", r"\1", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _first_name(lead: dict[str, Any]) -> str:
    domain_stem = (lead.get("domain") or "").split(".", 1)[0].strip().lower()
    company_slug = re.sub(r"[^a-z0-9]", "", (lead.get("company_name") or "").lower())
    brand_tokens = {t for t in (domain_stem, company_slug) if t}
    if lead.get("contact_name"):
        part = lead["contact_name"].strip().split()[0]
        part_low = part.lower().strip(".,")
        if (
            part.isalpha()
            and 2 <= len(part) <= 14
            and part_low not in ROLE_EMAIL_PREFIXES
            and part_low not in BLOCKED_EMAIL_PREFIXES
            and part_low not in brand_tokens
        ):
            return part.capitalize()
    email = lead.get("contact_email") or ""
    local = email.split("@", 1)[0].strip().lower()
    parts = [p for p in re.split(r"[._-]", local) if p]
    if (
        local in ROLE_EMAIL_PREFIXES
        or local in BLOCKED_EMAIL_PREFIXES
        or local in brand_tokens
        or any(p in ROLE_EMAIL_PREFIXES or p in BLOCKED_EMAIL_PREFIXES for p in parts)
    ):
        return "team"
    token = parts[0] if parts else ""
    if token.isalpha() and 2 <= len(token) <= 14 and token.lower() not in brand_tokens:
        return token.capitalize()
    return "team"


def _variant_index(key: str, count: int) -> int:
    digest = hashlib.md5((key or "oxflow").encode("utf-8")).hexdigest()
    return int(digest, 16) % count


def _extract_context(lead: dict[str, Any], intel: dict[str, Any]) -> dict[str, str]:
    """Pull a concrete, non-generic fact from the lead's real site or raw signal."""
    company = (lead.get("company_name") or lead.get("domain") or "your team").strip()
    meta = (intel.get("meta_description") or "").strip()
    excerpt = (intel.get("excerpt") or "").strip()
    raw = re.sub(r"^Query:[^\n]*\n?", "", (lead.get("raw_signal") or "").strip()).strip()
    combined = f"{meta} {excerpt} {raw}".lower()
    location = (lead.get("location") or "").strip()
    broad_locations = {
        "united states", "united states of america", "usa", "us",
        "united kingdom", "uk", "great britain", "england",
        "india", "canada", "germany", "france", "australia",
        "netherlands", "singapore", "chile", "brazil", "mexico",
        "spain", "portugal", "italy", "japan", "china", "south korea",
        "poland", "ukraine", "sweden", "norway", "finland", "denmark",
        "switzerland", "israel", "austria", "belgium", "ireland", "new zealand",
        "remote", "worldwide", "global",
    }
    if location.lower() in broad_locations:
        location = ""

    if not location:
        for city in ("vancouver", "amsterdam", "bangalore", "berlin", "new delhi", "london", "san francisco", "new york", "dubai", "melbourne", "sydney", "toronto"):
            if city in combined:
                location = city.title()
                break

    craft = ""
    if "creator management" in combined or "talent management" in combined:
        craft = "creator management work"
    elif "freight brokerage" in combined or "3pl" in combined:
        craft = "freight brokerage ops"
    elif "webflow" in combined and "framer" in combined:
        craft = "Webflow and Framer work"
    elif "webflow" in combined:
        craft = "Webflow sites"
    elif "framer" in combined:
        craft = "Framer sites"
    elif "shopify" in combined and ("agency" in combined or "design studio" in combined or "webflow" in combined):
        craft = "Shopify client builds"
    elif "shopify" in combined or "stockist" in combined:
        craft = "Shopify wholesale ops"
    elif "web3" in combined or "dapp" in combined:
        craft = "Web3 UI work"
    elif "branding" in combined or "brand identity" in combined or "packaging" in combined:
        craft = "brand and web work"
    elif "show hn" in combined:
        craft = "Show HN launch"

    if craft and location:
        observation = f"Saw your {craft} in {location}."
    elif craft:
        observation = f"Saw your {craft} at {company}."
    elif location:
        observation = f"Saw what your team in {location} does at {company}."
    elif meta:
        first_sentence = re.split(r"[.!?]", meta)[0].strip()
        if 18 <= len(first_sentence) <= 78 and company.lower() not in first_sentence.lower():
            observation = f"Read a bit about {company}, {first_sentence[0].lower()}{first_sentence[1:]}."
        else:
            observation = f"Read through {company}'s site earlier."
    else:
        observation = f"Read through {company}'s site earlier."

    return {
        "company": company,
        "location": location,
        "craft": craft,
        "observation": observation,
        "combined": combined,
    }


def _short_proof(case_key: str) -> tuple[str, str]:
    if case_key == "astro_dadi":
        return (
            "I run 0xFLOW. We recently shipped Astro Dadi, a live Next.js AI product with chat and billing.",
            OXFLOW_GROUND_TRUTH["case_studies"]["astro_dadi"]["url"],
        )
    return (
        "I run 0xFLOW. We recently built Creator OS for Everbloom, turning deal emails into Stripe invoices and Plaid payouts.",
        OXFLOW_GROUND_TRUTH["case_studies"]["creator_os"]["url"],
    )


def _deterministic_sequence(lead: dict[str, Any], intel: dict[str, Any]) -> list[dict[str, str]]:
    ctx = _extract_context(lead, intel)
    company = ctx["company"]
    obs = ctx["observation"]
    combined = ctx["combined"]
    greeting_target = _first_name(lead)
    greeting = f"Hi {greeting_target}," if greeting_target != "team" else f"Hey {company} team,"
    playbook = lead.get("playbook") or "product_build_v1"
    case_key = lead.get("case_study") or "creator_os"
    proof_line, proof_url = _short_proof(case_key)
    v = _variant_index(lead.get("domain") or company, 3)

    # Touch 1 rules (/k + anti-spam):
    # - ZERO links in Touch 1 (no cal.com, no oxflow.studio URL)
    # - ZERO rule-of-three lists (max 2 items)
    # - ZERO negative parallelisms or AI tropes
    if playbook == "agency_overflow_partner":
        subj = f"{company} engineering overflow" if v == 0 else (f"partnering with {company}" if v == 1 else f"technical builds at {company}")
        asks = [
            "When a client asks for a custom web app or backend AI workflow behind a site, do you build that in house or partner out?",
            "Do you handle custom web apps and backend integrations in house when clients ask, or keep an engineering partner on call?",
            "When client projects need custom backend tools or AI workflows, do you keep an outside dev team on call?",
        ]
        ctas = [
            "Open to keeping us on file when a technical build comes up?",
            "Worth a quick chat to see if we fit as backup engineering?",
            "Want me to send over our short Creator OS write up?",
        ]
        body1 = f"{greeting}\n\n{obs} {asks[v]}\n\n{proof_line}\n\n{ctas[v]}\n\nKaran\n0xFLOW"
        body2 = (
            f"Sharing our Creator OS build for Everbloom in case you want to see how we ship: {proof_url}\n\n"
            f"If keeping an engineering partner on file sounds useful, happy to chat anytime.\n\nKaran"
        )
    elif playbook == "workflow_automation":
        subj = f"ops tooling at {company}" if v != 2 else f"workflow automation at {company}"
        asks = [
            "If fragile Zapier scripts or manual handoffs are slowing ops down, we build clean internal software to replace them.",
            "When brittle no code automations start breaking under real volume, we replace them with owned backend tools.",
            "If your team spends too much time patching spreadsheets and manual handoffs, we can automate that cleanly.",
        ]
        ctas = [
            "Want me to send over the short case study on how we built it?",
            "Is automating any of that ops work on your list right now?",
            "Worth a brief chat to compare notes?",
        ]
        body1 = f"{greeting}\n\n{obs} {asks[v]}\n\n{proof_line}\n\n{ctas[v]}\n\nKaran\n0xFLOW"
        body2 = (
            f"Here is the short write up on how we replaced manual deal tracking with Creator OS: {proof_url}\n\n"
            f"Happy to talk through what we would automate first if useful.\n\nKaran"
        )
    elif playbook == "internal_ops_ai":
        if "creator management" in combined or "talent management" in combined:
            subj = f"creator deal ops at {company}"
            problem = "Tracking brand deals and creator payouts out of shared inboxes gets slow once rosters grow."
        elif "freight brokerage" in combined or "3pl" in combined:
            subj = f"quote ops at {company}"
            problem = "Handling inbound load quotes and carrier follow ups out of shared inboxes gets heavy as volume grows."
        else:
            subj = f"internal ops at {company}" if v != 2 else f"internal tools for {company}"
            problem = "Managing order tracking and partner updates across spreadsheets usually slows teams down as volume grows."
        ctas = [
            "Want me to send over the short write up on how it works?",
            "Is cleaning up that kind of internal workflow on your radar?",
            "Open to a quick look at how we structured it?",
        ]
        body1 = f"{greeting}\n\n{obs} {problem}\n\n{proof_line}\n\n{ctas[v]}\n\nKaran\n0xFLOW"
        body2 = (
            f"Here is the short Creator OS case study for Everbloom: {proof_url}\n\n"
            f"Let me know if you want to compare notes on automating internal ops.\n\nKaran"
        )
    else:
        subj = f"{company} engineering help" if v == 0 else (f"shipping v1 at {company}" if v == 1 else f"product builds at {company}")
        asks = [
            "If your team needs extra senior engineering hands to ship a new feature or backend workflow, we might be a good fit.",
            "If upcoming web features or AI integrations are stacking up faster than your team wants to build them, we can take a slice off your plate.",
            "We partner with small product teams to ship production Next.js features and AI workflows on fixed scope.",
        ]
        ctas = [
            "Want me to send over the short write up on how we built it?",
            "Is extra engineering bandwidth useful right now?",
            "Worth a quick chat to see what you are scoping next?",
        ]
        body1 = f"{greeting}\n\n{obs} {asks[v]}\n\n{proof_line}\n\n{ctas[v]}\n\nKaran\n0xFLOW"
        body2 = (
            f"Passing along our {('Astro Dadi' if case_key == 'astro_dadi' else 'Creator OS')} write up so you can see our code style: {proof_url}\n\n"
            f"Happy to chat for 15 mins if extra build capacity helps.\n\nKaran"
        )

    body3 = (
        f"Won't keep pinging you after this. If {company} ever needs a senior engineer for custom tooling or a product build, "
        f"just reply here or grab a time anytime at {SETTINGS.booking_url}.\n\nKaran"
    )

    return [
        {"step": 1, "subject": _sanitize_text(subj), "body": _sanitize_text(body1)},
        {"step": 2, "subject": _sanitize_text(f"Re: {subj}"), "body": _sanitize_text(body2)},
        {"step": 3, "subject": _sanitize_text(f"Re: {subj}"), "body": _sanitize_text(body3)},
    ]


def _llm_sequence(lead: dict[str, Any], intel: dict[str, Any]) -> list[dict[str, str]] | None:
    proof_line, proof_url = _short_proof(lead.get("case_study") or "creator_os")
    prompt = f"""
Write a short, plain-English 3-email cold sequence from Karan (karan@oxflow.studio) to {lead.get('contact_email')} at {lead.get('company_name')} ({lead.get('domain')}).

STRICT ANTI-AI & ANTI-SPAM RULES (/k checklist):
- Email 1 MUST be 40-60 words max and contain ZERO URLs or links (do NOT include cal.com or oxflow.studio in Email 1).
- NEVER use dashes ("—", "–", or "-") in subject or prose.
- NEVER use the "rule of three" (no 3-item lists like "X, Y, and Z"; use 1 or 2 items max).
- NEVER use negative parallelisms ("not just X, but Y", "beyond X", "without X overhead").
- Stick to simple "is"/"are" phrasing; avoid AI buzzwords (delve, pivotal, underscore, landscape, enhance, crucial, seamless, from scratch, end to end).
- Mention one concrete detail from their site without fake flattery, state what 0xFLOW built ({proof_line}), and ask a simple low-friction yes/no question (e.g., "Want me to send the write up?").
- Email 2 (~35 words, same thread) shares ONE link ({proof_url}) cleanly.
- Email 3 (~25 words, same thread) gives a polite exit and optionally shares {SETTINGS.booking_url}.

Context:
- Playbook: {lead.get('playbook')}
- Meta: {intel.get('meta_description')}
- Excerpt: {(intel.get('excerpt') or '')[:500]}

Return strict JSON:
{{
  "emails": [
    {{"step": 1, "subject": "...", "body": "..."}},
    {{"step": 2, "subject": "Re: ...", "body": "..."}},
    {{"step": 3, "subject": "Re: ...", "body": "..."}}
  ]
}}
"""
    res = generate_json(prompt, system="You write plain, human 50-word founder emails. Zero links in Email 1, zero dashes, zero rule-of-three lists, zero AI tropes.")
    if not res or not isinstance(res.get("emails"), list) or len(res["emails"]) != 3:
        return None
    out = []
    for item in res["emails"]:
        out.append(
            {
                "step": int(item["step"]),
                "subject": _sanitize_text(str(item["subject"])),
                "body": _sanitize_text(str(item["body"])),
            }
        )
    return out


def run_copywriter(*, batch_size: int = 12) -> dict[str, Any]:
    """Draft 3-touch sequences for qualified leads that don't have drafts yet."""
    started = utcnow_iso()
    drafted = 0

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM leads WHERE status = 'qualified' ORDER BY fit_score DESC, id ASC LIMIT ?",
            (batch_size,),
        ).fetchall()

    for row in rows:
        lead = dict(row)
        intel = json.loads(lead["enrichment_json"]) if lead.get("enrichment_json") else {}
        seq = _llm_sequence(lead, intel) or _deterministic_sequence(lead, intel)
        now = utcnow_iso()

        with get_conn() as conn:
            for item in seq:
                step = int(item["step"])
                sched = now if step == 1 else None
                conn.execute(
                    """
                    INSERT OR IGNORE INTO outreach_emails(
                        lead_id, step_number, subject, body, status, scheduled_for, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)
                    """,
                    (lead["id"], step, item["subject"], item["body"], sched, now, now),
                )
            conn.execute(
                "UPDATE leads SET status = 'drafted', updated_at = ? WHERE id = ?",
                (now, lead["id"]),
            )
            drafted += 1

    with get_conn() as conn:
        summary = f"Drafted 3-step /k-clean human sequences for {drafted} qualified leads."
        log_agent_run(conn, "Copywriter", "ok", drafted, summary, started)

    return {"drafted": drafted}
