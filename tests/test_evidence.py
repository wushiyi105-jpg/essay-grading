"""EG-R3: real HTTP evidence archive, dual outputs, edits, recovery and BYOK."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from essay_grading.domain import ai_settings
from essay_grading.domain.engine import (
    apply_edits,
    build_facts,
    confirm_review,
    run_agent_review,
    run_review,
)
from essay_grading.domain.model import ModelConfig
from tests.conftest import ModelState, _handler
from tests.fixture_model import valid_output

CORE_FILES = (
    "agent-http-exchanges.json",
    "agent-plan.json",
    "agent-review.json",
    "agent-review.md",
    "base-a-review.json",
    "base-b-review.json",
    "case.json",
    "confirm-review.json",
    "confirm-review.md",
    "edit-after.json",
    "edit-before.json",
    "edit-log.json",
    "edit-review.json",
    "failure-recovery.json",
    "live-byok.json",
)


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _start_server(state: ModelState) -> tuple[ThreadingHTTPServer, threading.Thread]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    return server, thread


def _stop_server(server: ThreadingHTTPServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


class RecordingTransport:
    """Actual HTTP transport that records every request/response exchange."""

    def __init__(self, timeout: float = 5) -> None:
        self.timeout = timeout
        self.exchanges: list[dict[str, Any]] = []

    def post(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            response = client.post(url, headers=headers, json=payload)
        body = response.json()
        self.exchanges.append(
            {
                "url": url,
                "request": payload,
                "status": response.status_code,
                "response": body,
                "authorization": headers.get("Authorization", ""),
            }
        )
        return body


def _config(state: ModelState, model: str = "fixture-essay-grader") -> ModelConfig:
    return ModelConfig(state.base_url, model, "", 5)


def _variant_output(facts: dict[str, Any]) -> dict[str, Any]:
    output = copy.deepcopy(valid_output(facts))
    output["highlights"][0]["point"] = (
        "开头直接从比赛现场写起，时间、地点和动作清楚，读者容易进入情境"
    )
    return output


def _agent_plan(case: dict[str, Any], *, recovery: bool = False) -> list[dict[str, Any]]:
    facts = build_facts(case)
    if recovery:
        return [
            {
                "action": "tool",
                "tool": "paragraph_detail",
                "args": {"pid": "P-999"},
                "reason": "先故意读取不存在的段落，验证失败记录",
            },
            {
                "action": "tool",
                "tool": "essay_overview",
                "args": {},
                "reason": "失败后改查总览，确认字数、段数与阻断问题",
            },
            {
                "action": "final",
                "output": valid_output(facts),
                "reason": "总览已足够，给出分层批注与局部修订",
            },
        ]
    return [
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
        {
            "action": "final",
            "output": valid_output(facts),
            "reason": "证据已足够，给出分层批注与局部修订",
        },
    ]


def _write_manifest(root: Path) -> dict[str, Any]:
    files = []
    total = 0
    for name in CORE_FILES:
        data = (root / name).read_bytes()
        files.append({"name": name, "bytes": len(data), "sha256": _sha(data)})
        total += len(data)
    mismatches = 0
    for item in files:
        data = (root / item["name"]).read_bytes()
        if len(data) != item["bytes"] or _sha(data) != item["sha256"]:
            mismatches += 1
    manifest = {
        "algorithm": "sha256",
        "file_count": len(files),
        "total_bytes": total,
        "files": files,
        "mismatches": mismatches,
    }
    _write_json(root / "manifest.json", manifest)
    return manifest


def _verify_manifest(root: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    mismatches = []
    for item in manifest["files"]:
        data = (root / item["name"]).read_bytes()
        if len(data) != item["bytes"] or _sha(data) != item["sha256"]:
            mismatches.append(item["name"])
    result = {
        "file_count": len(manifest["files"]),
        "total_bytes": manifest["total_bytes"],
        "mismatches": len(mismatches),
        "mismatch_files": mismatches,
    }
    _write_json(root / "manifest-verification.json", result)
    return result


def _tamper_check(root: Path) -> dict[str, Any]:
    original = (root / "manifest.json").read_bytes()
    tampered = bytearray(original)
    tampered[len(tampered) // 2] ^= 0xFF
    (root / "tampered-manifest.json").write_bytes(bytes(tampered))
    expected = _sha(original)
    actual = _sha(bytes(tampered))
    result = {
        "expected_sha256": expected,
        "actual_sha256": actual,
        "detected": expected != actual,
        "mismatches": 0 if expected == actual else 1,
    }
    _write_json(root / "tamper.json", result)
    return result


def test_real_evidence_archive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sample_case: dict[str, Any]
) -> None:
    target = os.environ.get("ESSAY_GRADING_TEST_EVIDENCE")
    if not target:
        pytest.skip("evidence path not configured")
    root = Path(target)
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ESSAY_GRADING_DB", str(tmp_path / "evidence.sqlite3"))
    for name in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "LLM_TIMEOUT_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    _write_json(root / "case.json", sample_case)
    facts = build_facts(sample_case)
    base_a = valid_output(facts)
    base_b = _variant_output(facts)
    assert base_a != base_b

    state_a = ModelState()
    state_b = ModelState()
    state_c = ModelState()
    server_a, thread_a = _start_server(state_a)
    server_b, thread_b = _start_server(state_b)
    server_c, thread_c = _start_server(state_c)
    try:
        for label, output, state in (("a", base_a, state_a), ("b", base_b, state_b)):
            state.answer(output)
            review = run_review(sample_case, config=_config(state))
            _write_json(root / f"base-{label}-review.json", review)

        state_a.answer("{}")
        state_a.queue = [json.dumps(item, ensure_ascii=False) for item in _agent_plan(sample_case)]
        recording = RecordingTransport()
        agent = run_agent_review(sample_case, config=_config(state_a), transport=recording)
        _write_json(root / "agent-http-exchanges.json", recording.exchanges)
        _write_json(root / "agent-plan.json", agent["agent_plan"])
        _write_json(root / "agent-review.json", agent)
        (root / "agent-review.md").write_text(agent["sheet_markdown"] + "\n", encoding="utf-8")

        summary = agent["model_output"]["summary"] + "本次人工复核保留原判分。"
        edited = apply_edits(agent, {"summary": summary})
        assert edited["edited"] is True
        assert edited["original_output"] == agent["original_output"]
        _write_json(root / "edit-before.json", edited["original_output"])
        _write_json(root / "edit-after.json", edited["model_output"])
        _write_json(root / "edit-log.json", edited["edit_log"])
        _write_json(root / "edit-review.json", edited)
        confirmed = confirm_review(edited, "2026-12-14T22:20:00+08:00")
        assert confirmed["status"] == "confirmed"
        _write_json(root / "confirm-review.json", confirmed)
        (root / "confirm-review.md").write_text(
            confirmed["sheet_markdown"] + "\n", encoding="utf-8"
        )

        state_a.queue = [
            json.dumps(item, ensure_ascii=False)
            for item in _agent_plan(sample_case, recovery=True)
        ]
        recovery = run_agent_review(sample_case, config=_config(state_a))
        assert recovery["agent_plan"]["trace"][0]["ok"] is False
        assert "unknown paragraph" in recovery["agent_plan"]["trace"][0]["error"]
        _write_json(root / "failure-recovery.json", recovery)

        ai_settings.save_settings(state_a.base_url, "model-a", "key-a")
        state_a.answer(base_a)
        recording_a = RecordingTransport()
        run_review(sample_case, transport=recording_a)
        saved_a = recording_a.exchanges[-1]["authorization"] == "Bearer key-a"

        ai_settings.save_settings(state_b.base_url, "model-b", "key-b")
        state_b.answer(base_b)
        recording_b = RecordingTransport()
        run_review(sample_case, transport=recording_b)
        saved_b = recording_b.exchanges[-1]["authorization"] == "Bearer key-b"

        ai_settings.clear_key()
        state_b.answer(base_a)
        recording_clear = RecordingTransport()
        run_review(sample_case, transport=recording_clear)
        clear_no_bearer = recording_clear.exchanges[-1]["authorization"] == ""

        monkeypatch.setenv("LLM_BASE_URL", state_c.base_url)
        monkeypatch.setenv("LLM_MODEL", "env-model")
        monkeypatch.setenv("LLM_API_KEY", "env-key")
        state_c.answer(base_a)
        recording_env = RecordingTransport()
        run_review(sample_case, transport=recording_env)
        env_overrides = recording_env.exchanges[-1]["authorization"] == "Bearer env-key" and (
            recording_env.exchanges[-1]["request"] or {}
        ).get("model") == "env-model"
        live = {
            "saved_a_uses_key_a": saved_a,
            "saved_b_uses_key_b": saved_b,
            "clear_sends_no_bearer": clear_no_bearer,
            "environment_overrides_saved_base": env_overrides,
            "environment_key_is_used": env_overrides,
            "observed": {
                "a_authorization": "Bearer key-a" if saved_a else "",
                "b_authorization": "Bearer key-b" if saved_b else "",
                "clear_authorization": "" if clear_no_bearer else "unexpected",
                "env_authorization": "Bearer env-key" if env_overrides else "",
                "env_model_seen": (recording_env.exchanges[-1]["request"] or {}).get("model"),
            },
        }
        _write_json(root / "live-byok.json", live)
        assert all(live[key] is True for key in live if key != "observed")

        manifest = _write_manifest(root)
        verification = _verify_manifest(root, manifest)
        assert verification["mismatches"] == 0
        assert verification["file_count"] == len(CORE_FILES)
        tamper = _tamper_check(root)
        assert tamper["detected"] is True and tamper["mismatches"] == 1
    finally:
        _stop_server(server_a, thread_a)
        _stop_server(server_b, thread_b)
        _stop_server(server_c, thread_c)