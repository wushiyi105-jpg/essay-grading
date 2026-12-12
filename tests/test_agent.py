"""Agent-path tests: evidence tools, tool-or-final plan, BYOK settings."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from essay_grading.domain import ai_settings, engine, model
from essay_grading.domain.engine import GateRejected
from essay_grading.domain.plan import PlanError
from essay_grading.iface.web import app as web_app
from tests.fixture_model import valid_output

PLAN_STEPS = [
    {
        "action": "tool",
        "tool": "essay_overview",
        "args": {},
        "reason": "先确认字数、段数、总分与阻断问题分布",
    },
    {
        "action": "tool",
        "tool": "paragraph_detail",
        "args": {"pid": "P02"},
        "reason": "读取第二段原文，保证批注引文逐字可查",
    },
]


def _plan(sample_case) -> list[dict[str, object]]:
    facts = engine.build_facts(sample_case)
    return [*PLAN_STEPS, {
        "action": "final",
        "output": valid_output(facts),
        "reason": "证据已足够，给出分层批注与局部修订",
    }]


@pytest.fixture
def agent_env(model_server, monkeypatch, tmp_path: Path) -> object:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    monkeypatch.setenv("ESSAY_GRADING_DB", str(tmp_path / "agent.sqlite3"))
    return model_server


def test_agent_review_collects_evidence(sample_case, agent_env) -> None:
    agent_env.enqueue(_plan(sample_case))
    payload = engine.run_agent_review(sample_case)
    assert payload["status"] == "model_validated"
    assert payload["gate"]["passed"] is True and payload["gate"]["checks_count"] == 18
    plan = payload["agent_plan"]
    assert plan["tool_calls"] == 2 and plan["step_count"] == 3
    assert plan["tools"] == ["essay_overview", "paragraph_detail"]
    assert payload["http_requests"] == 3
    assert plan["trace"][0]["observation_sha256"]
    assert payload["plan_sha256"]
    assert payload["final_sha256"] != payload["plan_sha256"]
    assert engine.confirm_review(payload, "2026-12-12T20:00:00+08:00")["status"] == "confirmed"


def test_agent_rejects_final_before_tool(sample_case, agent_env) -> None:
    facts = engine.build_facts(sample_case)
    agent_env.enqueue([{
        "action": "final",
        "output": valid_output(facts),
        "reason": "直接收口",
    }])
    with pytest.raises(PlanError, match="final before any successful tool call"):
        engine.run_agent_review(sample_case)


def test_agent_survives_tool_argument_error(sample_case, agent_env) -> None:
    plan = _plan(sample_case)
    plan.insert(0, {
        "action": "tool",
        "tool": "paragraph_detail",
        "args": {"pid": "P99"},
        "reason": "故意查一个不存在的段落",
    })
    agent_env.enqueue(plan)
    payload = engine.run_agent_review(sample_case)
    failed = [item for item in payload["agent_plan"]["trace"] if not item["ok"]]
    assert failed and "unknown paragraph" in failed[0]["error"]
    assert payload["agent_plan"]["tool_calls"] == 2


def test_confirm_rejects_tampered_trace(sample_case, agent_env) -> None:
    agent_env.enqueue(_plan(sample_case))
    payload = engine.run_agent_review(sample_case)
    payload["agent_plan"]["trace"][0]["observation"]["counts"]["words"] = 999
    with pytest.raises(GateRejected, match="digest mismatch"):
        engine.confirm_review(payload, "2026-12-12T20:00:00+08:00")


def test_web_agent_endpoint_and_error_mapping(sample_case, agent_env) -> None:
    client = TestClient(web_app)
    agent_env.enqueue(_plan(sample_case))
    created = client.post("/agent/reviews", json=sample_case)
    assert created.status_code == 200, created.text
    review_id = created.json()["review_id"]
    assert created.json()["agent_plan"]["tool_calls"] == 2
    assert client.get(f"/reviews/{review_id}").json()["agent_plan"]["step_count"] == 3
    assert client.get("/workbench").status_code == 200
    assert client.get("/detail/" + review_id).status_code == 200
    for path in ("/method", "/assistant", "/settings", "/about"):
        assert client.get(path).status_code == 200

    agent_env.answer({"not": "a plan"})
    assert client.post("/agent/reviews", json=sample_case).status_code == 409


def test_agent_without_model_returns_502(sample_case, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ESSAY_GRADING_DB", str(tmp_path / "empty.sqlite3"))
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    client = TestClient(web_app)
    with pytest.raises(model.ModelNotConfigured):
        engine.run_agent_review(sample_case)
    response = client.post("/agent/reviews", json=sample_case)
    assert response.status_code == 502


def test_agent_evidence_file(sample_case, agent_env) -> None:
    target = os.environ.get("ESSAY_GRADING_AGENT_EVIDENCE")
    if not target:
        pytest.skip("no agent evidence target requested")
    agent_env.enqueue(_plan(sample_case))
    payload = engine.run_agent_review(sample_case)
    plan = payload["agent_plan"]
    evidence = {
        "synthetic": True,
        "case_id": payload["case_id"],
        "model_run_status": payload["status"],
        "http_requests": payload["http_requests"],
        "gate_passed": payload["gate"]["passed"],
        "gate_checks": payload["gate"]["checks_count"],
        "tool_version": plan["tool_version"],
        "step_limit": plan["step_limit"],
        "step_count": plan["step_count"],
        "tool_calls": plan["tool_calls"],
        "tools": plan["tools"],
        "tool_observations": [
            {
                "tool": item["tool"],
                "args": item["args"],
                "observation_sha256": item["observation_sha256"],
            }
            for item in plan["trace"]
            if item["action"] == "tool" and item["ok"]
        ],
        "review_id": payload["review_id"],
        "plan_sha256": payload["plan_sha256"],
        "final_sha256": payload["final_sha256"],
        "confirmed": engine.confirm_review(payload, "2026-12-12T20:00:00+08:00")["status"],
    }
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert evidence["tool_calls"] == 2
    assert evidence["confirmed"] == "confirmed"


def test_settings_mask_and_env_overlay(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ESSAY_GRADING_DB", str(tmp_path / "settings.sqlite3"))
    keys = ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY")
    saved = {key: os.environ.get(key) for key in keys}
    for key in keys:
        monkeypatch.delenv(key, raising=False)
    view = ai_settings.save_settings("https://example.test/v1", "glm-4.6", "sk-test-abcd1234")
    assert view["source"] == "database"
    assert view["key_masked"] == "••••1234"
    assert "sk-test-abcd1234" not in json.dumps(view, ensure_ascii=False)
    try:
        ai_settings.apply_env()
        assert model.config_from_env().model == "glm-4.6"
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    cleared = ai_settings.clear_key()
    assert cleared["key_masked"] == ""
    with pytest.raises(ValueError):
        ai_settings.save_settings("", "glm-4.6", None)
