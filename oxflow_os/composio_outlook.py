"""Composio CLI wrapper for Outlook accounts (e.g. oxflowstudio@outlook.com)."""

from __future__ import annotations

import re
from typing import Any

from oxflow_os.composio_gmail import run_composio_tool


def _strip_html(html: str) -> str:
    text = re.sub(r"<style[^>]*>.*?</style>", " ", html, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def fetch_messages(
    *,
    folder_id: str = "inbox",
    top: int = 25,
    account: str,
) -> list[dict[str, Any]]:
    """Fetch recent messages from an Outlook folder and normalize fields."""
    res = run_composio_tool(
        "OUTLOOK_LIST_MAIL_FOLDER_MESSAGES",
        {"mail_folder_id": folder_id, "top": max(1, min(top, 100))},
        account=account,
        timeout=90,
    )
    raw_items = res.get("data", {}).get("value", []) or []
    normalized: list[dict[str, Any]] = []
    for item in raw_items:
        sender_addr = (
            ((item.get("from") or {}).get("emailAddress") or {}).get("address") or ""
        ).strip()
        body_obj = item.get("body") or {}
        body_content = body_obj.get("content") or ""
        if (body_obj.get("contentType") or "").lower() == "html":
            body_text = _strip_html(body_content)
        else:
            body_text = body_content.strip()
        if not body_text:
            body_text = (item.get("bodyPreview") or "").strip()
        normalized.append(
            {
                "messageId": item.get("id") or "",
                "threadId": item.get("conversationId") or "",
                "sender": sender_addr,
                "subject": (item.get("subject") or "").strip(),
                "messageText": body_text,
                "messageTimestamp": item.get("receivedDateTime") or item.get("createdDateTime") or "",
            }
        )
    return normalized


def send_email(
    *,
    to: str,
    subject: str,
    body: str,
    is_html: bool = False,
    account: str,
) -> dict[str, Any]:
    """Send an email via Outlook (OUTLOOK_SEND_EMAIL)."""
    res = run_composio_tool(
        "OUTLOOK_SEND_EMAIL",
        {
            "to": to,
            "subject": subject,
            "body": body,
            "is_html": is_html,
        },
        account=account,
    )
    data = res.get("data")
    return data if isinstance(data, dict) else {}


def reply_to_email(
    *,
    message_id: str,
    comment: str,
    is_html: bool = False,
    account: str,
) -> dict[str, Any]:
    """Reply to an Outlook message via OUTLOOK_REPLY_EMAIL."""
    res = run_composio_tool(
        "OUTLOOK_REPLY_EMAIL",
        {
            "message_id": message_id,
            "comment": comment,
            "is_html": is_html,
        },
        account=account,
    )
    data = res.get("data")
    return data if isinstance(data, dict) else {}
