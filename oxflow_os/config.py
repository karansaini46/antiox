"""Configuration, 0xFLOW ground truth, ICP playbooks, and guardrails."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
DB_PATH = DATA_DIR / "oxflow.db"


def load_dotenv(env_path: Path | None = None) -> None:
    """Load simple KEY=VALUE pairs from .env without overriding real env vars."""
    path = env_path or (BASE_DIR / ".env")
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_dotenv()


def _bool_env(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None:
        return default
    try:
        return int(val.strip())
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    composio_account: str = os.getenv("COMPOSIO_GMAIL_ACCOUNT", "gmail_ges-unfine")
    sender_email: str = os.getenv("SENDER_EMAIL", "karan@oxflow.studio")
    sender_name: str = os.getenv("SENDER_NAME", "Karan Saini")
    agency_name: str = os.getenv("AGENCY_NAME", "0xFLOW")
    agency_url: str = os.getenv("AGENCY_URL", "https://www.oxflow.studio/")
    booking_url: str = os.getenv("BOOKING_URL", "https://cal.com/hrithik-qkktvp/20min")
    gmail_outreach_label: str = os.getenv("GMAIL_OUTREACH_LABEL", "0xFLOW")
    include_unsubscribe_button: bool = _bool_env("INCLUDE_UNSUBSCRIBE_BUTTON", True)
    unsubscribe_base_url: str = os.getenv("UNSUBSCRIBE_BASE_URL", "").strip()

    auto_send: bool = _bool_env("AUTO_SEND", True)
    daily_send_limit: int = _int_env("DAILY_SEND_LIMIT", 20)
    daily_warmup_start: int = _int_env("DAILY_WARMUP_START", 8)
    warmup_increment_per_day: int = _int_env("WARMUP_INCREMENT_PER_DAY", 2)
    max_daily_send_limit: int = _int_env("MAX_DAILY_SEND_LIMIT", 25)
    max_sends_per_tick: int = _int_env("MAX_SENDS_PER_TICK", 1)
    min_seconds_between_sends: int = _int_env("MIN_SECONDS_BETWEEN_SENDS", 1200)
    min_lead_score: int = _int_env("MIN_LEAD_SCORE", 62)
    followup_1_days: int = _int_env("FOLLOWUP_1_DAYS", 3)
    followup_2_days: int = _int_env("FOLLOWUP_2_DAYS", 7)

    scout_interval_seconds: int = _int_env("SCOUT_INTERVAL_SECONDS", 1800)
    enrich_interval_seconds: int = _int_env("ENRICH_INTERVAL_SECONDS", 300)
    send_interval_seconds: int = _int_env("SEND_INTERVAL_SECONDS", 600)
    monitor_interval_seconds: int = _int_env("MONITOR_INTERVAL_SECONDS", 300)

    dashboard_host: str = os.getenv("DASHBOARD_HOST", "127.0.0.1")
    dashboard_port: int = _int_env("DASHBOARD_PORT", 8787)
    llm_provider: str = os.getenv("LLM_PROVIDER", "auto")


SETTINGS = Settings()


@dataclass(frozen=True)
class SenderConfig:
    account: str
    email: str
    provider: str  # "gmail" | "outlook"
    warmup_start: int = 3
    warmup_increment: int = 2
    max_daily_limit: int = 20
    min_seconds_between_sends: int = 1200


SENDER_ACCOUNTS: list[SenderConfig] = [
    SenderConfig(
        account=SETTINGS.composio_account,
        email=SETTINGS.sender_email,
        provider="gmail",
        warmup_start=SETTINGS.daily_warmup_start,
        warmup_increment=SETTINGS.warmup_increment_per_day,
        max_daily_limit=SETTINGS.max_daily_send_limit,
        min_seconds_between_sends=SETTINGS.min_seconds_between_sends,
    ),
    SenderConfig(
        account="outlook_calix-optics",
        email="oxflowstudio@outlook.com",
        provider="outlook",
        warmup_start=3,
        warmup_increment=2,
        max_daily_limit=20,
        min_seconds_between_sends=SETTINGS.min_seconds_between_sends,
    ),
]

# Strictly verified 0xFLOW facts from https://www.oxflow.studio/
OXFLOW_GROUND_TRUTH = {
    "name": "0xFLOW",
    "url": "https://www.oxflow.studio/",
    "positioning": "Founder-led product studio that scopes, builds, and ships validated products and internal AI/automation software end-to-end.",
    "booking_url": "https://cal.com/hrithik-qkktvp/20min",
    "services": {
        "product_builds": {
            "title": "Product builds",
            "summary": "Scope to production V1: auth, payments, AI, and reliable backend infrastructure.",
        },
        "internal_ai_tools": {
            "title": "Internal software and AI tools",
            "summary": "Custom tools for established businesses built around how teams actually work, with AI where it earns its place.",
        },
        "workflow_automation": {
            "title": "Workflow automation",
            "summary": "Automating busywork between tools using n8n/Zapier where enough, or owned code where reliability matters.",
        },
    },
    "case_studies": {
        "creator_os": {
            "name": "Creator OS",
            "url": "https://www.oxflow.studio/work/creator-os",
            "live_url": "https://creatorconcierge.cc/",
            "summary": (
                "Built for Everbloom from zero to production: watches Gmail inboxes, parses invoices with AI, "
                "reconciles bank feeds via Plaid/Stripe, and lets creators approve payments over SMS via Twilio "
                "(Next.js, TypeScript, PostgreSQL, Claude). Replaced fragile no-code duct tape with owned software."
            ),
        },
        "astro_dadi": {
            "name": "Astro Dadi",
            "url": "https://www.oxflow.studio/work/astro-dadi",
            "live_url": "https://astrodadi.com/",
            "summary": (
                "Live consumer AI product at astrodadi.com computing real Vedic birth charts from scratch and powering "
                "conversational readings with paid subscriptions across web and mobile from one codebase "
                "(Next.js, TypeScript, PostgreSQL, Razorpay, AI SDK)."
            ),
        },
    },
}

PLAYBOOKS = {
    "product_build_v1": {
        "label": "Validated Idea -> Production V1",
        "service": "Product builds",
        "case_study": "astro_dadi",
        "target_description": "Founders with a validated waitlist, beta, or early traction needing a production V1 with auth, payments, and AI.",
    },
    "internal_ops_ai": {
        "label": "Internal Software & AI Ops Replacement",
        "service": "Internal software and AI tools",
        "case_study": "creator_os",
        "target_description": "Teams running invoicing, onboarding, intake, or reconciliation manually across Gmail, spreadsheets, and Stripe.",
    },
    "workflow_automation": {
        "label": "No-Code Duct Tape -> Owned Automation",
        "service": "Workflow automation",
        "case_study": "creator_os",
        "target_description": "Businesses hitting limits with brittle Zapier/Make/n8n zaps or hiring automation/AI ops help.",
    },
    "agency_overflow_partner": {
        "label": "Design/Webflow Studio Technical Build Partner",
        "service": "Product builds",
        "case_study": "creator_os",
        "target_description": "Design, branding, Webflow, or Framer studios whose clients ask for custom SaaS, AI tools, or backend apps.",
    },
}

BANNED_PHRASES = [
    "synergy",
    "synergies",
    "cutting-edge",
    "cutting edge",
    "revolutionary",
    "paradigm",
    "seamlessly integrate",
    "seamlessly",
    "end-to-end paradigm",
    "end-to-end",
    "end to end",
    "from scratch",
    "results-driven",
    "passionate innovator",
    "testament to",
    "hope this email finds you well",
    "i hope you are doing well",
    "quick question",
    "circle back",
    "touch base",
    "leverage ai",
    "delve",
    "intricate",
    "tapestry",
    "pivotal",
    "underscore",
    "landscape",
    "foster",
    "enhance",
    "crucial",
    "serves as",
    "stands as",
    "embodies",
    "clutter your inbox",
    "quick bump",
    "no code duct tape",
    "quiet engineering overflow",
]

ROLE_EMAIL_PREFIXES = {
    "hello",
    "hi",
    "hey",
    "contact",
    "team",
    "founders",
    "founder",
    "info",
    "work",
    "studio",
    "projects",
    "newbiz",
    "orders",
    "wholesale",
    "booking",
    "bookings",
    "inquiries",
    "inquiry",
    "general",
    "office",
    "customercare",
    "customer-care",
    "customerservice",
    "customer-service",
    "concierge",
    "press",
    "media",
    "partnerships",
    "partner",
    "partners",
    "collab",
    "collabs",
    "outreach",
    "affiliates",
    "affiliate",
    "gifting",
    "ops",
    "marketing",
    "growth",
    "community",
    "you",
    "your",
    "me",
    "us",
    "feedback",
    "mail",
    "email",
    "clients",
    "client",
    "signal",
    "newsletter",
    "news",
    "editor",
    "editorial",
    "editors",
    "accounts",
    "desk",
    "official",
    "owner",
    "opensource",
    "open-source",
    "public",
    "hola",
    "bonjour",
    "hallo",
    "ciao",
    "namaste",
    "salut",
    "oi",
    "dev",
    "devs",
    "engineering",
    "tech",
    "sysadmin",
    "webmaster",
}

BLOCKED_EMAIL_PREFIXES = {
    "support",
    "help",
    "security",
    "infosec",
    "admin",
    "sales",
    "media",
    "pr",
    "quotes",
    "trainingregistration",
    "registration",
    "events",
    "webinar",
    "noreply",
    "no-reply",
    "donotreply",
    "do-not-reply",
    "mailer-daemon",
    "postmaster",
    "abuse",
    "privacy",
    "gdpr",
    "dpo",
    "legal",
    "dmca",
    "billing",
    "accounting",
    "finance",
    "invoices",
    "invoicing",
    "payments",
    "payroll",
    "collections",
    "tax",
    "audit",
    "unsubscribe",
    "notifications",
    "alert",
    "alerts",
    "careers",
    "jobs",
    "recruiting",
    "hr",
    "askhr",
    "humanresources",
    "peopleops",
    "press",
    "public_affairs",
    "publicaffairs",
    "public-affairs",
    "investor_relations",
    "investorrelations",
    "comms",
    "communications",
    "corpcomms",
    "service",
    "subpoenas",
    "compliance",
    "talent",
    "accessiblecareers",
    "accessibility",
    "hiring",
    "recruitment",
    "staffing",
}

BLOCKED_DOMAINS = {
    "gmail.com",
    "yahoo.com",
    "hotmail.com",
    "outlook.com",
    "icloud.com",
    "proton.me",
    "protonmail.com",
    "oxflow.studio",
    "github.com",
    "linkedin.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "ycombinator.com",
    "news.ycombinator.com",
    "example.com",
    "sentry.io",
    "wixpress.com",
    "squarespace.com",
    "wordpress.com",
    "lemon.io",
    "toptal.com",
    "upwork.com",
    "fiverr.com",
    "turing.com",
    "andela.com",
    "gun.io",
    "arc.dev",
    "bairesdev.com",
    "aecom.com",
    "experianplc.com",
    "lastpass.com",
    "veeva.com",
    "brillio.com",
    "google.com",
    "paxos.com",
    "echo.com",
    "nvidia.com",
    "microsoft.com",
    "apple.com",
    "meta.com",
    "amazon.com",
    "aws.amazon.com",
    "salesforce.com",
    "oracle.com",
    "sap.com",
    "ibm.com",
    "intel.com",
    "amd.com",
    "cisco.com",
    "adobe.com",
    "cloudflare.com",
    "databricks.com",
    "snowflake.com",
    "producthunt.com",
    "wellfound.com",
    "angel.co",
    "crunchbase.com",
    "clutch.co",
    "sortlist.com",
    "designrush.com",
    "goodfirms.co",
    "awwwards.com",
    "dribbble.com",
    "behance.net",
    "medium.com",
    "substack.com",
    "reddit.com",
    "instagram.com",
    "facebook.com",
    "tiktok.com",
    "wikipedia.org",
    "forbes.com",
    "techcrunch.com",
    "g2.com",
    "capterra.com",
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "workable.com",
    "breezy.hr",
    "rippling.com",
    "myworkdayjobs.com",
    "smartrecruiters.com",
    "icims.com",
    "bamboohr.com",
    "recruitee.com",
    "arxiv.org",
    "indiehackers.com",
    "mastodon.social",
    "bsky.app",
    "threads.net",
    "t.me",
    "discord.gg",
    "discord.com",
    "webflow.com",
    "framer.com",
    "shopify.com",
    "figma.com",
    "stripe.com",
    "notion.so",
    "airtable.com",
    "zapier.com",
    "make.com",
    "vercel.com",
    "netlify.com",
    "heroku.com",
    "hubspot.com",
    "typeform.com",
    "claude.ai",
    "anthropic.com",
    "openai.com",
    "chatgpt.com",
    "npmjs.com",
    "pypi.org",
    "crates.io",
    "doi.org",
    "huggingface.co",
}
