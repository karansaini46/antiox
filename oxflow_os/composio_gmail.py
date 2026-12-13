"""Composio CLI wrapper for karan@oxflow.studio (gmail_ges-unfine)."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from oxflow_os.config import SETTINGS

COMPOSIO_BIN = os.getenv("COMPOSIO_BIN", "/home/karan/.local/bin/composio")


class ComposioError(RuntimeError):
    """Raised when a Composio tool invocation fails."""


def _extract_json_payload(stdout: str) -> dict[str, Any]:
    """Extract the trailing JSON object from Composio CLI output."""
    text = stdout.strip()
    if not text:
        raise ComposioError("Empty output from composio CLI")

    # Find first '{' that parses as valid JSON object up to the end (or balanced braces).
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(text[idx:])
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    raise ComposioError(f"Could not parse JSON from composio output: {text[:400]}")


def run_composio_tool(
    slug: str,
    payload: dict[str, Any],
    *,
    account: str | None = None,
    timeout: int = 90,
) -> dict[str, Any]:
    """Execute a Composio Gmail tool and return the parsed response dict."""
    acct = account or SETTINGS.composio_account
    cmd = [
        COMPOSIO_BIN,
        "execute",
        slug,
        "--account",
        acct,
        "-d",
        json.dumps(payload, ensure_ascii=False),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise ComposioError(
            f"composio execute {slug} failed (rc={proc.returncode}): "
            f"{(proc.stderr or proc.stdout).strip()[:500]}"
        )

    parsed = _extract_json_payload(proc.stdout)
    if parsed.get("storedInFile") and parsed.get("outputFilePath"):
        file_path = Path(parsed["outputFilePath"])
        if file_path.exists():
            parsed = json.loads(file_path.read_text(encoding="utf-8"))

    if parsed.get("successful") is False:
        raise ComposioError(f"{slug} unsuccessful: {parsed.get('error')}")
    return parsed


def get_profile(account: str | None = None) -> dict[str, Any]:
    res = run_composio_tool("GMAIL_GET_PROFILE", {}, account=account)
    return res.get("data", {})


def fetch_emails(
    *,
    query: str = "",
    max_results: int = 25,
    include_payload: bool = True,
    label_ids: list[str] | None = None,
    account: str | None = None,
) -> list[dict[str, Any]]:
    payload: dict[str, Any] = {
        "max_results": max(1, min(max_results, 100)),
        "include_payload": include_payload,
        "verbose": include_payload,
    }
    if query:
        payload["query"] = query
    if label_ids:
        payload["label_ids"] = label_ids
    res = run_composio_tool("GMAIL_FETCH_EMAILS", payload, account=account, timeout=120)
    return res.get("data", {}).get("messages", []) or []


def send_email(
    *,
    to: str,
    subject: str,
    body: str,
    from_email: str | None = None,
    is_html: bool = False,
    account: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "recipient_email": to,
        "subject": subject,
        "body": body,
        "is_html": is_html,
        "user_id": "me",
        "include_signature": True,
    }
    if from_email:
        payload["from_email"] = from_email
    res = run_composio_tool("GMAIL_SEND_EMAIL", payload, account=account)
    return res.get("data", {})


def reply_to_thread(
    *,
    thread_id: str,
    to: str,
    body: str,
    is_html: bool = False,
    timezone_name: str = "Asia/Kolkata",
    account: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "thread_id": thread_id,
        "recipient_email": to,
        "message_body": body,
        "is_html": is_html,
        "user_id": "me",
        "timezone": timezone_name,
        "include_signature": True,
    }
    res = run_composio_tool("GMAIL_REPLY_TO_THREAD", payload, account=account)
    return res.get("data", {})


def create_draft(
    *,
    to: str,
    subject: str,
    body: str,
    thread_id: str | None = None,
    account: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "recipient_email": to,
        "subject": subject,
        "body": body,
        "is_html": False,
        "user_id": "me",
    }
    if thread_id:
        payload["thread_id"] = thread_id
    res = run_composio_tool("GMAIL_CREATE_EMAIL_DRAFT", payload, account=account)
    return res.get("data", {})


_LABEL_ID_CACHE: dict[tuple[str, str], str] = {}


def list_labels(account: str | None = None) -> list[dict[str, Any]]:
    res = run_composio_tool("GMAIL_LIST_LABELS", {"user_id": "me"}, account=account)
    return res.get("data", {}).get("labels", []) or []


def ensure_label(
    name: str,
    *,
    background_color: str = "#4a86e8",
    text_color: str = "#ffffff",
    account: str | None = None,
) -> str:
    """Return the Gmail label ID for `name`, creating it if missing."""
    acct = account or SETTINGS.composio_account
    cache_key = (acct, name.lower())
    if cache_key in _LABEL_ID_CACHE:
        return _LABEL_ID_CACHE[cache_key]

    for lbl in list_labels(account=acct):
        if (lbl.get("name") or "").lower() == name.lower() and lbl.get("id"):
            _LABEL_ID_CACHE[cache_key] = str(lbl["id"])
            return _LABEL_ID_CACHE[cache_key]

    res = run_composio_tool(
        "GMAIL_CREATE_LABEL",
        {
            "user_id": "me",
            "label_name": name,
            "background_color": background_color,
            "text_color": text_color,
            "label_list_visibility": "labelShow",
            "message_list_visibility": "show",
        },
        account=acct,
    )
    lbl_id = str(res.get("data", {}).get("id") or "")
    if not lbl_id:
        raise ComposioError(f"GMAIL_CREATE_LABEL returned no id for {name}")
    _LABEL_ID_CACHE[cache_key] = lbl_id
    return lbl_id


def add_label_to_message(
    message_id: str,
    label_id: str,
    *,
    account: str | None = None,
) -> dict[str, Any]:
    """Attach a Gmail label ID to one message (private to the sender's mailbox)."""
    res = run_composio_tool(
        "GMAIL_ADD_LABEL_TO_EMAIL",
        {"user_id": "me", "message_id": message_id, "add_label_ids": [label_id]},
        account=account,
    )
    return res.get("data", {})


def batch_add_label_to_messages(
    message_ids: list[str],
    label_id: str,
    *,
    account: str | None = None,
) -> dict[str, Any]:
    """Attach a Gmail label ID to up to 1,000 messages in one call."""
    res = run_composio_tool(
        "GMAIL_BATCH_MODIFY_MESSAGES",
        {"userId": "me", "messageIds": message_ids, "addLabelIds": [label_id]},
        account=account,
        timeout=120,
    )
    return res.get("data", {})


_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def extract_email_addr(raw: str | None) -> str | None:
    if not raw:
        return None
    m = _EMAIL_RE.search(raw)
    return m.group(1).lower() if m else None
