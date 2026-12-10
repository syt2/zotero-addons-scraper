"""JSON chat completions shared by PR tag review and catalog enrichment."""

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import requests

RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class JsonChatClient:
    base_url: str
    api_key: str = field(repr=False)
    model: str
    timeout: int = 30

    def complete(self, system: str, user: str) -> dict[str, Any]:
        endpoint = self.base_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        for attempt in range(2):
            response = None
            try:
                response = requests.post(
                    endpoint,
                    headers=headers,
                    json=payload,
                    timeout=self.timeout,
                )
                if response.status_code in RETRYABLE_STATUSES and attempt == 0:
                    time.sleep(1)
                    continue
                response.raise_for_status()
                data = response.json()
                return parse_json_object(_extract_message_content(data))
            except requests.exceptions.RequestException:
                if attempt == 0 and (
                    response is None or response.status_code in RETRYABLE_STATUSES
                ):
                    time.sleep(1)
                    continue
                raise

        raise RuntimeError("AI request did not produce a response")


def _extract_message_content(data: Any) -> str:
    choices = data.get("choices") if isinstance(data, dict) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise ValueError("Model response did not include text content")
    return content


def parse_json_object(text: str) -> dict[str, Any]:
    """Extract a JSON object from model text, tolerating fences or wrapper prose."""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    decoder = json.JSONDecoder()
    pos = 0
    while (start := cleaned.find("{", pos)) != -1:
        try:
            parsed, _ = decoder.raw_decode(cleaned, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        if isinstance(parsed, dict):
            return parsed
        pos = start + 1
    raise ValueError("Model response did not contain a JSON object")
