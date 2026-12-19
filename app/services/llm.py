## Provider-agnostic LLM wrapper using plain HTTP requests (default: Gemini free tier).
import json
import re
from typing import Any, Optional

import requests

from app.config import settings


def call_llm(prompt: str, timeout: int = 12) -> Optional[str]:
    ## Send a prompt to Gemini REST API; return None safely if key is missing or call fails.
    if not settings.LLM_API_KEY:
        return None

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.LLM_MODEL}:generateContent?key={settings.LLM_API_KEY}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2},
    }

    try:
        response = requests.post(url, json=payload, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts") or []
        if not parts:
            return None
        return (parts[0].get("text") or "").strip() or None
    except Exception:
        ## Never crash the app if the LLM API is down, slow, or rate-limited.
        return None


def parse_json_from_llm(text: Optional[str]) -> Optional[Any]:
    ## Extract and parse JSON even if the model wraps it in ```json ... ``` markdown fences.
    if not text:
        return None
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        ## Try locating the first JSON object or array inside the text as a fallback.
        match = re.search(r"(\{.*\}|\[.*\])", cleaned, flags=re.DOTALL)
        if not match:
            return None
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            return None
