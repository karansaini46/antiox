"""Agent 3: Strategist - ICP qualification, scoring, and 0xFLOW playbook selection."""

from __future__ import annotations

import json
import re
from typing import Any

from oxflow_os.config import PLAYBOOKS, SETTINGS
from oxflow_os.db import get_conn, log_agent_run, utcnow_iso
from oxflow_os.llm import generate_json


def _deterministic_score(lead: dict[str, Any], intel: dict[str, Any]) -> dict[str, Any]:
    score = 0
    reasons: list[str] = []

    signals = set(intel.get("tech_signals") or [])
    raw_clean = re.sub(r"^Query:[^\n]*\n?", "", lead.get("raw_signal") or "").strip()
    blob = " ".join(
        [
            lead.get("company_name") or "",
            raw_clean,
            intel.get("title") or "",
            intel.get("meta_description") or "",
            intel.get("excerpt") or "",
        ]
    ).lower()

    if lead.get("mx_valid") and lead.get("contact_email"):
        score += 25
        reasons.append("MX-verified reachable email")
    if lead.get("email_confidence") == "high":
        score += 18
        reasons.append("Direct/named email")
    elif lead.get("email_confidence") == "medium":
        score += 10
        reasons.append("Role email (hello/contact/founders)")

    # Determine best 0xFLOW Playbook (only route as agency_overflow_partner if actually an agency/studio)
    has_agency_words = any(
        w in blob
        for w in (
            "webflow",
            "framer",
            "design studio",
            "branding agency",
            "branding studio",
            "brand studio",
            "creative studio",
            "creative agency",
            "advertising agency",
            "product studio",
        )
    )
    if has_agency_words or ("agency_signals" in signals and ("agency" in blob or "studio" in blob)):
        playbook = "agency_overflow_partner"
        case_study = "creator_os"
        score += 28
        reasons.append("Design/Webflow studio fit for technical V1 & AI overflow builds")
        pain_summary = (
            f"{lead.get('company_name')} focuses on design/brand/Webflow work — clients often ask for custom SaaS, "
            "auth/payments, or AI tooling beyond marketing sites."
        )
    elif "zapier_make_n8n" in signals or any(w in blob for w in ("zapier", "make.com", "n8n", "workflow automation", "manual", "spreadsheet")):
        playbook = "workflow_automation"
        case_study = "creator_os"
        score += 28
        reasons.append("Active workflow automation / no-code bottleneck signal")
        pain_summary = (
            f"{lead.get('company_name')} shows signs of multi-tool ops/automation workflows where brittle zaps "
            "or manual handoffs slow teams down."
        )
    elif any(
        w in blob
        for w in (
            "invoice",
            "reconcil",
            "operations",
            "ops team",
            "back office",
            "internal tool",
            "intake",
            "compliance",
            "creator management",
            "talent management",
            "freight",
            "3pl",
            "logistics",
            "bookkeeping",
            "accounting",
            "wholesale",
        )
    ):
        playbook = "internal_ops_ai"
        case_study = "creator_os"
        score += 26
        reasons.append("Internal software / AI ops tooling fit")
        pain_summary = (
            f"{lead.get('company_name')} handles operational workflows that map closely to custom internal software + AI."
        )
    else:
        playbook = "product_build_v1"
        case_study = "astro_dadi" if any(w in blob for w in ("consumer", "mobile", "chat", "ai app", "subscription")) else "creator_os"
        if any(w in blob for w in ("mvp", "v1", "beta", "waitlist", "saas", "ai", "next.js", "typescript", "show hn", "hiring")):
            score += 26
            reasons.append("Product build / V1 engineering or AI integration fit")
        else:
            score += 14
            reasons.append("General digital product company")
        pain_summary = (
            f"{lead.get('company_name')} is building or scaling an AI/web product where shipping reliable production code fast matters."
        )

    if "ai_mentions" in signals:
        score += 10
        reasons.append("AI-native or exploring AI features")
    if lead.get("source") in ("hackernews", "remoteok_hiring_signal", "wwr_hiring_signal"):
        score += 10
        reasons.append(f"Active market signal ({lead.get('source')})")
    if len(intel.get("excerpt") or "") > 250:
        score += 6
        reasons.append("Rich live site context for personalization")

    # Hard disqualification for competing dev shops, AI automation agencies, or solo engineer portfolios
    competitor_phrases = (
        "ai automation agency",
        "automation agency",
        "done-for-you ai",
        "done for you ai",
        "we build custom tools",
        "we build custom software",
        "custom web and mobile apps",
        "web apps, mobile apps",
        "software engineers for teams",
        "software engineering & technical consulting",
        "mvp development",
        "hire remote developers",
        "staff augmentation",
        "fractional cto",
        "forward-deployed ai",
        "ai voice agents",
        "ai receptionists",
        "full-stack development studio",
        "full stack development studio",
        "saas mvps",
        "custom ai agents",
        "software development &",
        "software development and custom",
        "web platforms and business software",
        "enterprise ai accelerator",
        "digital transformation",
        "it consulting",
        "global technology consulting",
    )
    if any(w in blob for w in competitor_phrases):
        score -= 65
        reasons.append("Competing dev/AI automation agency disqualified")
    if any(
        w in blob
        for w in (
            "fortune 500",
            "fortune 100",
            "s&p 500",
            "nyse:",
            "nasdaq:",
            "investor relations",
            "share price",
            "publicly traded",
            "stock exchange",
            "annual report",
            "enterprise erp",
            "sap ",
            "oracle ",
            "defense contractor",
            "recruiting agency",
            "infrastructure consulting",
            "world leader in",
            "locations & regional offices",
            "regional offices",
            "global offices",
        )
    ):
        score -= 65
        reasons.append("Enterprise/public-company/recruiting mismatch disqualified")
    if any(w in blob for w in ("full-stack software engineer", "full stack developer", "software engineer in ", "my portfolio", "resume", "cv ")):
        score -= 40
        reasons.append("Individual engineer portfolio mismatch")
    if any(
        w in blob
        for w in (
            "non-commercial open-source",
            "non-commercial open source",
            "no paid tier",
            "open source forever",
            "open-source forever",
            "free. open source. yours",
            "no account. no subscription",
            "software out of conviction",
        )
    ):
        score -= 55
        reasons.append("Non-commercial / free-forever open-source project mismatch")

    score = max(0, min(100, score))
    return {
        "fit_score": score,
        "playbook": playbook,
        "case_study": case_study,
        "pain_summary": pain_summary,
        "rationale": "; ".join(reasons),
    }


def _llm_strategize(lead: dict[str, Any], intel: dict[str, Any]) -> dict[str, Any] | None:
    prompt = f"""
Evaluate this prospect for 0xFLOW (https://www.oxflow.studio/), a founder-led product engineering studio offering:
1. product_build_v1: Scope to production V1 (Next.js, TypeScript, PostgreSQL, Stripe/Razorpay, AI). Proof: Astro Dadi & Creator OS.
2. internal_ops_ai: Custom internal tools & AI ops software replacing spreadsheets/manual inbox tasks. Proof: Creator OS.
3. workflow_automation: Replacing fragile Zapier/Make/n8n duct tape with owned code or reliable n8n. Proof: Creator OS.
4. agency_overflow_partner: Technical engineering build partner for design/Webflow/branding studios whose clients need real apps/AI. Proof: Creator OS.

Prospect:
- Company: {lead.get('company_name')}
- Domain: {lead.get('domain')}
- Source: {lead.get('source')}
- Email: {lead.get('contact_email')} (confidence={lead.get('email_confidence')})
- Title/Meta: {intel.get('title')} | {intel.get('meta_description')}
- Tech signals: {intel.get('tech_signals')}
- Raw Signal: {(lead.get('raw_signal') or '')[:900]}
- Website Excerpt: {(intel.get('excerpt') or '')[:900]}

Return strict JSON:
{{
  "fit_score": <int 0-100>,
  "playbook": "<one of: product_build_v1 | internal_ops_ai | workflow_automation | agency_overflow_partner>",
  "case_study": "<creator_os or astro_dadi>",
  "pain_summary": "<1-2 concrete sentences grounded ONLY in facts observed above>",
  "rationale": "<concise scoring reason>"
}}
"""
    res = generate_json(prompt, system="You are a ruthless B2B technical strategist. Never invent facts.")
    if not res or "fit_score" not in res:
        return None
    if res.get("playbook") not in PLAYBOOKS:
        res["playbook"] = "product_build_v1"
    if res.get("case_study") not in ("creator_os", "astro_dadi"):
        res["case_study"] = "creator_os"
    return res


def run_strategist(*, batch_size: int = 15) -> dict[str, Any]:
    """Score enriched leads and assign 0xFLOW playbooks."""
    started = utcnow_iso()
    processed = 0
    qualified = 0

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM leads WHERE status = 'enriched' ORDER BY id ASC LIMIT ?",
            (batch_size,),
        ).fetchall()

    for row in rows:
        processed += 1
        lead = dict(row)
        intel = json.loads(lead["enrichment_json"]) if lead.get("enrichment_json") else {}
        decision = _llm_strategize(lead, intel) or _deterministic_score(lead, intel)
        score = int(decision["fit_score"])
        is_qualified = score >= SETTINGS.min_lead_score
        if is_qualified:
            qualified += 1

        with get_conn() as conn:
            conn.execute(
                """
                UPDATE leads
                SET fit_score = ?,
                    playbook = ?,
                    case_study = ?,
                    pain_summary = ?,
                    score_rationale = ?,
                    status = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    score,
                    decision["playbook"],
                    decision["case_study"],
                    decision["pain_summary"],
                    decision["rationale"],
                    "qualified" if is_qualified else "disqualified",
                    utcnow_iso(),
                    lead["id"],
                ),
            )

    with get_conn() as conn:
        summary = f"Evaluated {processed} enriched leads; {qualified} qualified (score >= {SETTINGS.min_lead_score})."
        log_agent_run(conn, "Strategist", "ok", processed, summary, started)

    return {"processed": processed, "qualified": qualified}
