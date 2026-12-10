"""Tests for transient failures and response parsing in the shared AI client."""

import json

import pytest

from zotero_scraper.clients.ai import JsonChatClient, parse_json_object


def test_complete_retries_transient_http_failure(requests_mock, monkeypatch):
    """A temporary provider failure gets one retry before surfacing."""
    endpoint = "https://model.test/v1/chat/completions"
    response = {"choices": [{"message": {"content": json.dumps({"ok": True})}}]}
    requests_mock.post(endpoint, [{"status_code": 503}, {"json": response}])
    monkeypatch.setattr("zotero_scraper.clients.ai.time.sleep", lambda _: None)

    result = JsonChatClient("https://model.test/v1", "key", "model").complete(
        "system", "user"
    )

    assert result == {"ok": True}
    assert requests_mock.call_count == 2


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"choices": []},
        {"choices": [{"message": {"content": None}}]},
    ],
)
def test_complete_rejects_missing_text_content(requests_mock, payload):
    """Malformed or content-filtered envelopes fail with a clean ValueError."""
    endpoint = "https://model.test/v1/chat/completions"
    requests_mock.post(endpoint, json=payload)

    with pytest.raises(ValueError, match="Model response did not include text content"):
        JsonChatClient("https://model.test/v1", "key", "model").complete(
            "system", "user"
        )


def test_parse_json_object_handles_thinking_and_wrapper_braces():
    """Reasoning blocks or non-JSON braces before the payload must not break parsing."""
    raw = (
        '<think>If insufficient return {} or {"tags": ["utility"]}.</think>\n'
        "Result for {owner/repo}:\n"
        '```json\n{"tags": ["ai"], "confidence": "high"}\n```'
    )

    assert parse_json_object(raw) == {"tags": ["ai"], "confidence": "high"}


def test_parse_json_object_rejects_non_object():
    """The shared parser must preserve the dictionary contract."""
    with pytest.raises(
        ValueError, match="Model response did not contain a JSON object"
    ):
        parse_json_object("[1, 2]")
