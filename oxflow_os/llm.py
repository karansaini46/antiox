"""Optional headless LLM client with clean deterministic fallback."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from oxflow_os.config import SETTINGS


def _http_post_json(url: str, body: dict[str, Any], headers: dict[str, str], timeout: int = 35) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def llm_available() -> str | None:
    """Return active external LLM provider name if configured, else None."""
    pref = SETTINGS.llm_provider.lower()
    if pref in ("none", "off", "deterministic"):
        return None
    if os.getenv("GEMINI_API_KEY") and pref in ("auto", "gemini"):
        return "gemini"
    if os.getenv("ANTHROPIC_API_KEY") and pref in ("auto", "anthropic"):
        return "anthropic"
    if os.getenv("OPENAI_API_KEY") and pref in ("auto", "openai"):
        return "openai"
    return None


def generate_json(prompt: str, *, system: str = "", temperature: float = 0.3) -> dict[str, Any] | None:
    """Call an optional configured LLM to produce JSON. Returns None if unavailable or on error."""
    provider = llm_available()
    if not provider:
        return None

    try:
        if provider == "gemini":
            key = os.environ["GEMINI_API_KEY"]
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={key}"
            full_prompt = f"{system}\n\n{prompt}".strip() if system else prompt
            data = _http_post_json(
                url,
                {
                    "contents": [{"parts": [{"text": full_prompt}]}],
                    "generationConfig": {
                        "temperature": temperature,
                        "responseMimeType": "application/json",
                    },
                },
                {},
            )
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)

        if provider == "anthropic":
            key = os.environ["ANTHROPIC_API_KEY"]
            data = _http_post_json(
                "https://api.anthropic.com/v1/messages",
                {
                    "model": os.getenv("ANTHROPIC_MODEL_HEADLESS", "claude-3-5-sonnet-latest"),
                    "max_tokens": 1000,
                    "temperature": temperature,
                    "system": system or "Respond strictly with valid JSON.",
                    "messages": [{"role": "user", "content": prompt}],
                },
                {"x-api-key": key, "anthropic-version": "2023-06-01"},
            )
            text = data["content"][0]["text"]
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1:
                return json.loads(text[start : end + 1])

        if provider == "openai":
            key = os.environ["OPENAI_API_KEY"]
            data = _http_post_json(
                "https://api.openai.com/v1/chat/completions",
                {
                    "model": os.getenv("OPENAI_MODEL_HEADLESS", "gpt-4o-mini"),
                    "temperature": temperature,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system or "Respond strictly with valid JSON."},
                        {"role": "user", "content": prompt},
                    ],
                },
                {"Authorization": f"Bearer {key}"},
            )
            text = data["choices"][0]["message"]["content"]
            return json.loads(text)
    except (urllib.error.URLError, KeyError, IndexError, ValueError, TimeoutError):
        return None

    return None
