"""End-to-end flows: model -> gate -> store -> edits -> confirm, plus CLI and Web."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from essay_grading.domain import engine, model
from essay_grading.domain.engine import GateRejected
from essay_grading.domain.store import Store
from essay_grading.iface.cli import app as cli_app
from essay_grading.iface.web import app as web_app
from tests.fixture_model import valid_output

runner = CliRunner()


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "essay.sqlite3"
    monkeypatch.setenv("ESSAY_GRADING_DB", str(path))
    return path


def run_with_server(sample_case, model_server):
    facts = engine.build_facts(sample_case)
    model_server.answer(valid_output(facts))
    return engine.run_review(sample_case), facts


def test_end_to_end_review(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload, facts = run_with_server(sample_case, model_server)
    assert payload["status"] == "model_validated"
    assert payload["review_id"].startswith("EG-")
    assert payload["http_requests"] == 1
    assert payload["gate"]["checks_count"] == 18
    assert payload["gate"]["passed"] is True
    assert payload["facts"]["counts"]["problems"] == len(facts["problems"])
    assert "作文批注与修订稿" in payload["sheet_markdown"]
    assert len(payload["input_sha256"]) == 64 and len(payload["final_sha256"]) == 64
    assert payload["sheet_markdown"].count("## ") >= 6


def test_unconfigured_model_fails_loudly(sample_case, monkeypatch) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    with pytest.raises(model.ModelNotConfigured):
        engine.run_review(sample_case)


def test_gate_failure_blocks_sheet(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    facts = engine.build_facts(sample_case)
    broken = valid_output(facts)
    broken["annotations"] = broken["annotations"][1:]
    model_server.answer(broken)
    with pytest.raises(GateRejected, match="G2-1"):
        engine.run_review(sample_case)


def test_store_upsert_keeps_one_row(sample_case, model_server, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload, _ = run_with_server(sample_case, model_server)
    store = Store(tmp_path / "store.sqlite3")
    store.upsert(payload, payload["sheet_markdown"], "2026-12-11T02:00:00+08:00")
    store.upsert(payload, payload["sheet_markdown"], "2026-12-11T02:05:00+08:00")
    rows = store.list_reviews()
    assert len(rows) == 1 and rows[0]["total"] == 87.3
    assert store.get(payload["review_id"])["payload"]["review_id"] == payload["review_id"]
    assert store.summary()["reviews"] == 1


def test_edits_create_new_version(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload, _ = run_with_server(sample_case, model_server)
    edited = engine.apply_edits(
        payload, {"summary": payload["output"]["summary"] + "本次另做了一轮人工复核。"}
    )
    assert edited["review_id"] != payload["review_id"]
    assert edited["input_sha256"] == payload["input_sha256"]
    assert edited["edits"]


def test_edits_rejected_when_gate_fails(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload, _ = run_with_server(sample_case, model_server)
    with pytest.raises(GateRejected, match="G1-1"):
        engine.apply_edits(payload, {"summary": "太短"})


def test_confirm_is_idempotent_and_locks_edits(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload, _ = run_with_server(sample_case, model_server)
    confirmed = engine.confirm_review(payload, "2026-12-11T02:10:00+08:00")
    assert confirmed["status"] == "confirmed"
    assert engine.confirm_review(confirmed, "2026-12-11T02:11:00+08:00") == confirmed
    with pytest.raises(GateRejected):
        engine.apply_edits(confirmed, {"summary": payload["output"]["summary"]})


def test_confirm_rejects_tampered_sheet(sample_case, model_server, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload, _ = run_with_server(sample_case, model_server)
    payload["sheet_markdown"] = payload["sheet_markdown"] + "\n偷偷加一行"
    with pytest.raises(GateRejected, match="摘要"):
        engine.confirm_review(payload, "2026-12-11T02:12:00+08:00")


def test_web_full_surface(sample_case, model_server, monkeypatch, db_path) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    facts = engine.build_facts(sample_case)
    model_server.answer(valid_output(facts))
    client = TestClient(web_app)
    assert client.get("/healthz").json()["status"] == "ok"
    assert client.get("/sample").json()["case_id"] == "essay-grading-synthetic-001"
    assert client.get("/").status_code == 200
    created = client.post("/reviews", json=sample_case)
    assert created.status_code == 200, created.text
    review_id = created.json()["review_id"]
    listed = client.get("/reviews").json()
    assert listed["summary"]["reviews"] == 1
    detail = client.get(f"/reviews/{review_id}").json()
    assert detail["counts"]["problems"] == 11
    card = client.get(f"/reviews/{review_id}/card").json()
    assert card["annotations"] == 11 and card["highlights"] == 3
    sheet = client.get(f"/reviews/{review_id}/sheet")
    assert sheet.status_code == 200 and "分层批注" in sheet.text
    confirmed = client.post(f"/reviews/{review_id}/confirm")
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "confirmed"
    assert client.get("/reviews/NOPE").status_code == 404
    assert client.post("/reviews/EG-NOPE/confirm").status_code == 404


def test_web_intake_and_model_failure(sample_case, model_server, monkeypatch, db_path) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    client = TestClient(web_app)
    draft = client.post("/intake", json=sample_case)
    assert draft.status_code == 200 and draft.json()["hard_fact_summary"]["words"] == 527
    model_server.fail(500)
    failed = client.post("/reviews", json=sample_case)
    assert failed.status_code == 502
    assert client.get("/reviews").json()["summary"]["reviews"] == 0


def test_web_edit_endpoint(sample_case, model_server, monkeypatch, db_path) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    facts = engine.build_facts(sample_case)
    model_server.answer(valid_output(facts))
    client = TestClient(web_app)
    review_id = client.post("/reviews", json=sample_case).json()["review_id"]
    payload = client.get(f"/reviews/{review_id}").json()
    edits = {
        "summary": payload["output"]["summary"] + "复核补充：建议下周再改一遍错别字。",
    }
    edited = client.post(f"/reviews/{review_id}/edits", json=edits)
    assert edited.status_code == 200, edited.text
    new_id = edited.json()["review_id"]
    assert new_id != review_id
    bad = client.post(f"/reviews/{new_id}/edits", json={"summary": "太短"})
    assert bad.status_code == 422


def test_cli_round_trip(sample_case, model_server, monkeypatch, tmp_path, db_path) -> None:
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    facts = engine.build_facts(sample_case)
    model_server.answer(valid_output(facts))
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(sample_case, ensure_ascii=False), encoding="utf-8")
    db = str(db_path)

    intake = runner.invoke(cli_app, ["intake", "--input", str(case_path), "--out",
                                     str(tmp_path / "draft.json")])
    assert intake.exit_code == 0, intake.output
    run = runner.invoke(cli_app, ["run", "--input", str(case_path), "--db", db,
                                  "--out", str(tmp_path / "review.json")])
    assert run.exit_code == 0, run.output
    review = json.loads((tmp_path / "review.json").read_text(encoding="utf-8"))
    review_id = review["review_id"]

    history = runner.invoke(cli_app, ["history", "--db", db])
    assert review_id in history.output
    exported = tmp_path / "sheet.md"
    assert runner.invoke(cli_app, ["export", "--review-id", review_id, "--out", str(exported),
                                   "--db", db]).exit_code == 0
    assert "分层批注" in exported.read_text(encoding="utf-8")
    assert runner.invoke(cli_app, ["show", "--review-id", review_id, "--db", db]).exit_code == 0
    assert runner.invoke(cli_app, ["revise", "--review-id", review_id, "--edits",
                                   str(tmp_path / "missing.json"), "--db", db]).exit_code == 2
    assert runner.invoke(cli_app, ["confirm", "--review-id", review_id, "--db", db]).exit_code == 0
    assert runner.invoke(cli_app, ["doctor"]).exit_code == 0


def test_cli_run_reports_model_failure(sample_case, monkeypatch, tmp_path, db_path) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    case_path = tmp_path / "case.json"
    case_path.write_text(json.dumps(sample_case, ensure_ascii=False), encoding="utf-8")
    result = runner.invoke(cli_app, ["run", "--input", str(case_path), "--db", str(db_path)])
    assert result.exit_code == 3
    assert "批改失败" in result.output


def test_synthetic_evidence_file(sample_case, model_server, monkeypatch, tmp_path) -> None:
    target = os.environ.get("ESSAY_GRADING_SYNTHETIC_EVIDENCE")
    if not target:
        pytest.skip("no evidence target requested")
    monkeypatch.setenv("LLM_BASE_URL", model_server.base_url)
    monkeypatch.setenv("LLM_MODEL", "synthetic-essay-grader")
    payload, facts = run_with_server(sample_case, model_server)
    evidence = {
        "synthetic": True,
        "case_id": payload["case_id"],
        "model_run_status": payload["status"],
        "http_requests": payload["http_requests"],
        "gate_passed": payload["gate"]["passed"],
        "gate_checks": payload["gate"]["checks_count"],
        "counts": facts["counts"],
        "structure": facts["structure"],
        "scores": facts["scores"],
        "problems": len(facts["problems"]),
        "blocking": facts["counts"]["blocking"],
        "annotations": len(payload["output"]["annotations"]),
        "revisions": len(payload["output"]["revisions"]),
        "highlights": len(payload["output"]["highlights"]),
        "review_id": payload["review_id"],
        "input_sha256": payload["input_sha256"],
        "facts_sha256": payload["facts_sha256"],
        "final_sha256": payload["final_sha256"],
        "sheet_bytes": len(payload["sheet_markdown"].encode("utf-8")),
    }
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert evidence["scores"]["total"] == 87.3
