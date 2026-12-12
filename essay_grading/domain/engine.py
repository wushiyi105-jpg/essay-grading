"""Engine: facts -> runtime model -> 18 gates -> sheet, with versioning."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from essay_grading.domain import facts as facts_mod
from essay_grading.domain import gate, model, render, spec
from essay_grading.domain.plan import (
    PlanError,
    explain_trace,
    plan_summary,
    replay_tools,
    run_plan,
)

VERSION = "0.2.0"
ARTIFACT_KIND = "作文批注与修订稿"
MODEL_TASK = "对原文给出分层批注和可采纳修订建议"
REQUIRED_FIELDS = ("case_id", "title", "context", "facts", "sources")


class CaseValidationError(ValueError):
    """Raised when an input case misses required facts or sources."""


class GateRejected(ValueError):
    """Raised when the model output fails any gate check."""


def load_case(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise CaseValidationError("case root must be a JSON object")
    return data


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CaseValidationError(f"{field} must be a non-empty string")
    return value.strip()


def canonical_digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_case(case: dict[str, Any]) -> None:
    for field in REQUIRED_FIELDS:
        if field not in case:
            raise CaseValidationError(f"missing field: {field}")
    for field in ("case_id", "title", "context"):
        _text(case[field], field)
    facts = case["facts"]
    if not isinstance(facts, dict) or not facts:
        raise CaseValidationError("facts must be a non-empty object")
    essay = facts.get("essay")
    if not isinstance(essay, dict):
        raise CaseValidationError("facts.essay must be an object")
    _text(essay.get("text"), "facts.essay.text")
    genre = _text(essay.get("genre"), "facts.essay.genre")
    if genre not in spec.GENRES:
        raise CaseValidationError(f"facts.essay.genre 不支持：{genre}")
    _text(essay.get("prompt"), "facts.essay.prompt")
    sources = case["sources"]
    if not isinstance(sources, list) or not sources:
        raise CaseValidationError("sources must be a non-empty array")
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            raise CaseValidationError(f"sources[{index}] must be an object")
        _text(source.get("name"), f"sources[{index}].name")
        _text(source.get("version"), f"sources[{index}].version")


def build_facts(case: dict[str, Any]) -> dict[str, Any]:
    validate_case(case)
    essay = case["facts"]["essay"]
    student = case["facts"].get("student") or {}
    analysis = facts_mod.analyze_essay(str(essay["text"]), str(essay["genre"]))
    analysis.update(
        {
            "case_id": case["case_id"].strip(),
            "title": case["title"].strip(),
            "grade": str(student.get("grade") or "未标注"),
            "prompt": str(essay["prompt"]).strip(),
            "synthetic": bool(case["facts"].get("synthetic", False)),
        }
    )
    return analysis


def build_draft(case: dict[str, Any]) -> dict[str, Any]:
    facts = build_facts(case)
    source_refs = [
        {"name": item["name"].strip(), "version": item["version"].strip()}
        for item in case["sources"]
    ]
    return {
        "schema_version": "0.1",
        "case_id": case["case_id"].strip(),
        "status": "model_pending",
        "stage": "bootstrap",
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "input_sha256": canonical_digest(case),
        "hard_fact_summary": {
            "words": facts["counts"]["words"],
            "paragraphs": facts["counts"]["paragraphs"],
            "problems": facts["counts"]["problems"],
            "blocking": facts["counts"]["blocking"],
            "total": facts["scores"]["total"],
            "band": facts["scores"]["band"],
            "source_count": len(source_refs),
            "source_versions": sorted({item["version"] for item in source_refs}),
        },
        "source_refs": source_refs,
        "notice": (
            "阶段 A/草稿仅给出硬事实与来源；正式结果必须由运行时模型写出分层批注与修订，"
            "并通过七族 18 项门禁后由用户确认保存。"
        ),
    }


def assemble(
    case: dict[str, Any],
    facts: dict[str, Any],
    output: dict[str, Any],
    gate_result: dict[str, Any],
    *,
    http_requests: int = 0,
    status: str = "model_validated",
    input_sha: str | None = None,
    plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    input_sha = input_sha or canonical_digest(case)
    facts_sha = canonical_digest(facts)
    plan_sha = canonical_digest(plan) if plan is not None else ""
    final_sha = canonical_digest(
        {
            "input_sha256": input_sha,
            "facts_sha256": facts_sha,
            "plan_sha256": plan_sha,
            "output": output,
        }
    )
    source_refs = [
        {"name": item["name"].strip(), "version": item["version"].strip()}
        for item in case["sources"]
    ]
    payload = {
        "schema_version": "0.2",
        "case_id": case["case_id"].strip(),
        "title": facts["title"],
        "status": status,
        "version": VERSION,
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "review_id": f"EG-{final_sha[:12].upper()}",
        "input_sha256": input_sha,
        "facts_sha256": facts_sha,
        "final_sha256": final_sha,
        "plan_sha256": plan_sha,
        "http_requests": http_requests,
        "facts": facts,
        "output": output,
        "agent_plan": plan,
        "gate": gate_result,
        "source_refs": source_refs,
        "synthetic": facts.get("synthetic", False),
        "edits": [],
    }
    payload["sheet_markdown"] = render.render_sheet(payload)
    payload["sheet_sha256"] = hashlib.sha256(
        payload["sheet_markdown"].encode("utf-8")
    ).hexdigest()
    return payload


def run_review(
    case: dict[str, Any],
    config: model.ModelConfig | None = None,
    transport: model.Transport | None = None,
) -> dict[str, Any]:
    facts = build_facts(case)
    output, requests = model.call_model(case, facts, config=config, transport=transport)
    gate_result = gate.check_output(output, facts)
    if not gate_result["passed"]:
        raise GateRejected("门禁未通过：" + "、".join(gate_result["failed"]))
    return assemble(case, facts, output, gate_result, http_requests=requests)


def planner_decider(
    case: dict[str, Any],
    facts: dict[str, Any],
    config: model.ModelConfig | None = None,
    transport: model.Transport | None = None,
) -> tuple[Any, dict[str, int]]:
    """Return a tool-or-final callback and a mutable request counter."""
    cfg = config if config is not None else model.config_from_env()
    counters = {"requests": 0}

    def decide(state: dict[str, Any], trace: list[dict[str, Any]]) -> dict[str, Any]:
        counters["requests"] += 1
        return model.chat_json(
            model.planner_messages(case, facts, state, trace),
            config=cfg,
            transport=transport,
        )

    return decide, counters


def run_agent_review(
    case: dict[str, Any],
    config: model.ModelConfig | None = None,
    transport: model.Transport | None = None,
) -> dict[str, Any]:
    """Tool-or-final agent run: evidence tools first, then the gated sheet."""
    facts = build_facts(case)
    cfg = config if config is not None else model.config_from_env()
    decide, counters = planner_decider(case, facts, config=cfg, transport=transport)
    output, trace = run_plan(facts, case["sources"], decide)
    gate_result = gate.check_output(output, facts)
    if not gate_result["passed"]:
        raise GateRejected("门禁未通过：" + "、".join(gate_result["failed"]))
    plan = {
        **plan_summary(trace),
        "trace": trace,
        "explanation": explain_trace(trace),
    }
    return assemble(
        case, facts, output, gate_result,
        http_requests=counters["requests"], plan=plan,
    )


def apply_edits(payload: dict[str, Any], edits: dict[str, Any]) -> dict[str, Any]:
    if payload["status"] == "confirmed":
        raise GateRejected("已确认版本不能再改写；请基于新输入重新运行")
    if not isinstance(edits, dict) or not edits:
        raise GateRejected("edits 必须是非空对象")
    unknown = set(edits) - {"summary", "annotations", "revisions", "highlights"}
    if unknown:
        raise GateRejected(f"未知编辑字段：{sorted(unknown)}")
    output = json.loads(json.dumps(payload["output"], ensure_ascii=False))
    output.update(edits)
    gate_result = gate.check_output(output, payload["facts"])
    if not gate_result["passed"]:
        raise GateRejected("门禁未通过：" + "、".join(gate_result["failed"]))
    case = {
        "case_id": payload["case_id"],
        "title": payload["title"],
        "context": "",
        "facts": {
            "synthetic": payload.get("synthetic", False),
            "essay": {
                "text": "\n".join(row["text"] for row in payload["facts"]["paragraphs"]),
                "genre": payload["facts"]["genre"],
                "prompt": payload["facts"]["prompt"],
            },
        },
        "sources": payload["source_refs"],
    }
    rebuilt = assemble(
        case,
        payload["facts"],
        output,
        gate_result,
        http_requests=payload.get("http_requests", 0),
        status="model_validated",
        input_sha=payload["input_sha256"],
        plan=payload.get("agent_plan"),
    )
    rebuilt["edits"] = [*payload.get("edits", []), sorted(edits)]
    return rebuilt


def confirm_review(payload: dict[str, Any], now: str) -> dict[str, Any]:
    if payload["status"] == "confirmed":
        return payload
    plan = payload.get("agent_plan")
    if plan is not None:
        trace = plan.get("trace")
        if not isinstance(trace, list):
            raise GateRejected("证据规划轨迹缺失，拒绝确认")
        try:
            replay_tools(payload["facts"], payload["source_refs"], trace)
        except PlanError as exc:
            raise GateRejected(str(exc)) from exc
    recomputed = hashlib.sha256(payload["sheet_markdown"].encode("utf-8")).hexdigest()
    if recomputed != payload["sheet_sha256"]:
        raise GateRejected("成稿摘要与内容不一致，拒绝确认")
    if not payload["gate"]["passed"]:
        raise GateRejected("门禁未通过，不能确认")
    plan_sha = canonical_digest(plan) if plan is not None else ""
    expected = canonical_digest(
        {
            "input_sha256": payload["input_sha256"],
            "facts_sha256": payload["facts_sha256"],
            "plan_sha256": plan_sha,
            "output": payload["output"],
        }
    )
    if expected != payload["final_sha256"]:
        raise GateRejected("内容摘要与确认记录不一致，拒绝确认")
    confirmed = dict(payload)
    confirmed["status"] = "confirmed"
    confirmed["confirmed_at"] = now
    return confirmed
