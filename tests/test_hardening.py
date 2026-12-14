"""EG-R1/R2 regression tests: revalidation, stage binding and BYOK resolution."""
from __future__ import annotations

import copy
import os

import pytest

from essay_grading.domain import ai_settings, engine, model
from essay_grading.domain.engine import GateRejected
from tests.fixture_model import valid_output
from tests.test_agent import PLAN_STEPS


def _agent_payload(sample_case, state):
    facts = engine.build_facts(sample_case)
    state.enqueue([
        *PLAN_STEPS,
        {"action": "final", "output": valid_output(facts), "reason": "证据已足够"},
    ])
    return engine.run_agent_review(sample_case)


def test_b_stage_has_no_plan_and_edits_are_replayable(
    sample_case, model_server, monkeypatch
) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    facts = engine.build_facts(sample_case)
    model_server.answer(valid_output(facts))
    payload = engine.run_review(sample_case)
    assert payload["stage"] == "B" and payload["agent_plan"] is None
    edited = engine.apply_edits(
        payload, {"summary": payload["model_output"]["summary"] + "本次复核保留原判分。"}
    )
    assert edited["edited"] is True
    assert edited["original_output"] == payload["original_output"]
    assert edited["edit_log"][0]["before"]["summary"] == payload["model_output"]["summary"]
    assert engine.confirm_review(edited, "2026-12-14T22:20:00+08:00")["status"] == "confirmed"


def test_confirm_rejects_case_or_meta_tamper(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload = _agent_payload(sample_case, model_server)

    case_tampered = copy.deepcopy(payload)
    case_tampered["case"]["facts"]["essay"]["text"] += "多一句。"
    with pytest.raises(GateRejected, match="input_sha256|不一致"):
        engine.confirm_review(case_tampered, "2026-12-14T22:20:00+08:00")

    meta_tampered = copy.deepcopy(payload)
    meta_tampered["model_meta"]["http_requests"] = 99
    with pytest.raises(GateRejected, match="模型调用信息摘要"):
        engine.confirm_review(meta_tampered, "2026-12-14T22:20:00+08:00")


def test_confirm_rejects_stage_plan_mismatch(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    facts = engine.build_facts(sample_case)
    model_server.answer(valid_output(facts))
    b_payload = engine.run_review(sample_case)
    b_payload["agent_plan"] = {"trace": []}
    with pytest.raises(GateRejected, match="B 阶段"):
        engine.confirm_review(b_payload, "2026-12-14T22:20:00+08:00")

    c_payload = _agent_payload(sample_case, model_server)
    c_payload["agent_plan"] = None
    with pytest.raises(GateRejected, match="C 阶段"):
        engine.confirm_review(c_payload, "2026-12-14T22:20:00+08:00")


def test_no_change_edit_returns_same_record(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload = _agent_payload(sample_case, model_server)
    same = engine.apply_edits(payload, {"summary": payload["model_output"]["summary"]})
    assert same["review_id"] == payload["review_id"]
    assert same["edited"] is False and same["edit_log"] == []


def test_edit_log_replay_detects_tamper(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload = _agent_payload(sample_case, model_server)
    edited = engine.apply_edits(payload, {"summary": payload["model_output"]["summary"] + "补充。"})
    edited["model_output"]["summary"] = "伪造的当前稿"
    with pytest.raises(GateRejected, match="编辑日志|摘要|门禁"):
        engine.confirm_review(edited, "2026-12-14T22:20:00+08:00")


def test_field_level_env_precedence_and_clear(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ESSAY_GRADING_DB", str(tmp_path / "settings.sqlite3"))
    for name in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    ai_settings.save_settings("https://saved.test/v1", "saved-model", "saved-key")
    monkeypatch.setenv("LLM_MODEL", "env-model")
    resolved = ai_settings.effective_config()
    assert resolved.base_url == "https://saved.test/v1"
    assert resolved.model == "env-model"
    assert resolved.api_key == "saved-key"

    ai_settings.apply_env()
    assert os.environ.get("LLM_MODEL") == "env-model"
    assert ai_settings.settings_view()["sources"]["LLM_MODEL"] == "environment"

    monkeypatch.setenv("LLM_API_KEY", "")
    cleared = ai_settings.clear_key()
    assert cleared["saved"]["key_masked"] == ""
    assert cleared["key_masked"] == ""
    assert model.resolve_config().base_url == "https://saved.test/v1"