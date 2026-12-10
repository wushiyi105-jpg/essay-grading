"""Transport and parsing tests: every failure mode must raise, never fake data."""
from __future__ import annotations

import json
from typing import Any

import pytest

from essay_grading.domain import engine, model
from tests.fixture_model import valid_output


class StubTransport:
    def __init__(self, response: dict[str, Any] | Exception) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def post(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((url, headers, payload))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _envelope(content: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": content}}]}


def test_parse_output_accepts_plain_json() -> None:
    data = model.parse_output(json.dumps({"summary": "x", "annotations": [], "revisions": [],
                                          "highlights": []}))
    assert data["summary"] == "x"


def test_parse_output_strips_code_fence() -> None:
    text = "```json\n" + json.dumps({"summary": "y", "annotations": [], "revisions": [],
                                    "highlights": []}) + "\n```"
    assert model.parse_output(text)["summary"] == "y"


def test_parse_output_rejects_missing_key() -> None:
    with pytest.raises(model.ModelOutputError, match="缺少键"):
        model.parse_output(json.dumps({"summary": "x", "annotations": [], "revisions": []}))


def test_parse_output_rejects_unknown_key() -> None:
    payload = {"summary": "x", "annotations": [], "revisions": [], "highlights": [], "extra": 1}
    with pytest.raises(model.ModelOutputError, match="未知键"):
        model.parse_output(json.dumps(payload))


def test_parse_output_rejects_broken_json() -> None:
    with pytest.raises(model.ModelOutputError, match="不是合法 JSON"):
        model.parse_output("{not-json")


def test_missing_config_raises() -> None:
    with pytest.raises(model.ModelNotConfigured):
        model.config_from_env({})


def test_call_model_uses_one_request_and_sends_facts(sample_case) -> None:
    facts = engine.build_facts(sample_case)
    transport = StubTransport(_envelope(json.dumps(valid_output(facts), ensure_ascii=False)))
    config = model.ModelConfig(base_url="http://stub/v1", model="m", api_key="", timeout=5)
    output, requests = model.call_model(sample_case, facts, config=config, transport=transport)
    assert requests == 1 and len(transport.calls) == 1
    url, headers, payload = transport.calls[0]
    assert url.endswith("/chat/completions")
    assert payload["model"] == "m"
    user_text = payload["messages"][1]["content"]
    assert "P03:F-LONG-SENTENCE" in user_text
    assert "527" in user_text
    assert output["annotations"]


def test_http_error_is_explicit() -> None:
    from essay_grading.domain.model import HttpTransport, ModelHTTPError

    transport = HttpTransport(timeout=1)
    with pytest.raises((ModelHTTPError, model.ModelTimeout)):
        transport.post("http://127.0.0.1:9/v1/chat/completions", {}, {})


def test_empty_content_is_rejected(sample_case) -> None:
    facts = engine.build_facts(sample_case)
    transport = StubTransport(_envelope("   "))
    config = model.ModelConfig(base_url="http://stub/v1", model="m", api_key="", timeout=5)
    with pytest.raises(model.ModelOutputError, match="空内容"):
        model.call_model(sample_case, facts, config=config, transport=transport)
