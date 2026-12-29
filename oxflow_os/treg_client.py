"""Treg CLI wrapper for pay-per-call web search and verified work email discovery."""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any

TREG_BIN = os.getenv("TREG_BIN", "/home/karan/.local/bin/treg")


def treg_call(
    endpoint: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    try_free_first: bool = True,
    timeout: int = 35,
) -> dict[str, Any] | None:
    """Execute a treg catalog call, trying :free first and falling back to paid."""
    targets = [f"{endpoint}:free", endpoint] if try_free_first else [endpoint]
    data_str = json.dumps(payload, ensure_ascii=False)

    for target in targets:
        cmd = [TREG_BIN, "--json", "call", target, "--data", data_str]
        if headers:
            for k, v in headers.items():
                cmd.extend(["-H", f"{k}: {v}"])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        except Exception:
            continue
        if proc.returncode != 0:
            continue
        for line in reversed((proc.stdout or "").splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    inner = parsed.get("result")
                    if isinstance(inner, dict) and "output" in inner:
                        return inner
                    if "output" in parsed:
                        return parsed
            except json.JSONDecodeError:
                continue
    return None


def web_search(query: str, *, limit: int = 10, contents: bool = True) -> list[dict[str, Any]]:
    """Search the web via treg.web.search."""
    res = treg_call(
        "treg.web.search",
        {"q": query, "limit": max(1, min(limit, 20)), "contents": contents},
        try_free_first=True,
    )
    if not res:
        return []
    out = res.get("output") or {}
    results = out.get("results") or []
    return results if isinstance(results, list) else []


def find_work_email(
    *,
    domain: str,
    full_name: str,
    verify: bool = True,
) -> tuple[str | None, float, bool]:
    """Find a person's work email via treg.people.email.find."""
    if not domain or not full_name or len(full_name.strip().split()) < 2:
        return None, 0.0, False
    headers = {"X-Treg-Route-Verify": "true"} if verify else None
    res = treg_call(
        "treg.people.email.find",
        {"domain": domain.strip().lower(), "full_name": full_name.strip()},
        headers=headers,
        try_free_first=True,
    )
    if not res:
        return None, 0.0, False
    out = res.get("output") or {}
    email = (out.get("email") or "").strip().lower() or None
    conf = float(out.get("confidence") or 0.0)
    verified = bool(out.get("verified"))
    return email, conf, verified
