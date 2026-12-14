"""The 5 specialized 0xFLOW client acquisition agents."""

from oxflow_os.agents.closer import run_monitor, run_sender, sync_existing_gmail_suppression
from oxflow_os.agents.copywriter import run_copywriter
from oxflow_os.agents.enricher import run_enricher
from oxflow_os.agents.scout import ingest_manual_lead, run_scout
from oxflow_os.agents.strategist import run_strategist

__all__ = [
    "run_scout",
    "ingest_manual_lead",
    "run_enricher",
    "run_strategist",
    "run_copywriter",
    "run_sender",
    "run_monitor",
    "sync_existing_gmail_suppression",
]
