"""Engine: facts -> runtime model -> 18 gates -> sheet, with versioning."""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from essay_grading.domain import facts as facts_mod
from essay_grading.domain import gate, model, render, spec
from essay_grading.domain.gate import GateRejected
from essay_grading.domain.plan import (
    PlanError,
    explain_trace,
    plan_summary,
    run_plan,
    validate_plan,
)

VERSION = "0.4.1"
ARTIFACT_KIND = "作文批注与修订稿"
MODEL_TASK = "对原文给出分层批注和可采纳修订建议"
REQUIRED_FIELDS = ("case_id", "title", "context", "facts", "sources")
CST = timezone(timedelta(hours=8))
DRAFT_KEYS = (
    "schema_version",
    "case_id",
    "title",
    "artifact_kind",
    "model_task",
    "input_sha256",
    "hard_fact_summary",
    "source_refs",
)
EDIT_FIELDS = frozenset({"summary", "annotations", "revisions", "highlights"})


class CaseValidationError(ValueError):
    """Raised when an input case misses required facts or sources."""


def now_text() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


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


def _digest(value: Any) -> str:
    return canonical_digest(value)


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
        "schema_version": "0.2",
        "case_id": case["case_id"].strip(),
        "title": case["title"].strip(),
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


def _model_meta_for_final(meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "model": str(meta.get("model", "")),
        "http_requests": int(meta.get("http_requests", 0)),
        "temperature": meta.get("temperature", 0),
    }


def _final_sha(review: dict[str, Any]) -> str:
    return _digest(
        {
            "input": review["input_sha256"],
            "facts": review["hard_facts_sha256"],
            "original": review["original_output_sha256"],
            "output": review["model_output_sha256"],
            "plan": review.get("plan_sha256", ""),
            "edited": bool(review.get("edited")),
            "gate": bool(review["gate"]["passed"]),
            "stage": review["stage"],
            "model_meta": _model_meta_for_final(review.get("model_meta") or {}),
        }
    )


def _assemble(
    case: dict[str, Any],
    facts: dict[str, Any],
    output: dict[str, Any],
    gate_result: dict[str, Any],
    *,
    stage: str,
    plan: dict[str, Any] | None = None,
    model_meta: dict[str, Any] | None = None,
    original_output: dict[str, Any] | None = None,
    model_output: dict[str, Any] | None = None,
    edited: bool = False,
    edit_log: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if stage not in {"B", "C"}:
        raise ValueError("stage 必须是 B 或 C")
    if stage == "B" and plan is not None:
        raise ValueError("B 阶段不允许证据规划，直接四键生成")
    if stage == "C" and plan is None:
        raise ValueError("C 阶段必须携带证据规划")
    draft = build_draft(case)
    original = copy.deepcopy(output if original_output is None else original_output)
    current = copy.deepcopy(output if model_output is None else model_output)
    original_sha = _digest(original)
    current_sha = _digest(current)
    plan_sha = _digest(plan) if plan is not None else ""
    meta = copy.deepcopy(model_meta or {})
    review: dict[str, Any] = {
        "schema_version": draft["schema_version"],
        "case_id": draft["case_id"],
        "title": draft["title"],
        "status": "model_validated",
        "stage": stage,
        "version": VERSION,
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "input_sha256": draft["input_sha256"],
        "facts_sha256": _digest(facts),
        "hard_facts_sha256": _digest(facts),
        "original_output_sha256": original_sha,
        "model_output_sha256": current_sha,
        "edited_output_sha256": current_sha if edited else "",
        "plan_sha256": plan_sha,
        "final_sha256": "",
        "edited": edited,
        "created_at": now_text(),
        "source_refs": copy.deepcopy(draft["source_refs"]),
        "hard_fact_summary": copy.deepcopy(draft["hard_fact_summary"]),
        "case": copy.deepcopy(case),
        "hard_facts": copy.deepcopy(facts),
        "original_output": original,
        "model_output": current,
        "edit_log": copy.deepcopy(edit_log or []),
        "edits": [entry["fields"] for entry in (edit_log or [])],
        "agent_plan": copy.deepcopy(plan),
        "gate": copy.deepcopy(gate_result),
        "model_meta": meta,
        "http_requests": int(meta.get("http_requests", 0)),
        # Compatibility aliases used by the existing API/templates.
        "facts": copy.deepcopy(facts),
        "output": copy.deepcopy(current),
    }
    if meta:
        review["model_meta_sha256"] = _digest(meta)
    review["final_sha256"] = _final_sha(review)
    review["review_id"] = f"EG-{review['final_sha256'][:12].upper()}"
    review["sheet_markdown"] = render.render_sheet(review)
    review["sheet_sha256"] = hashlib.sha256(
        review["sheet_markdown"].encode("utf-8")
    ).hexdigest()
    return review


def run_review(
    case: dict[str, Any],
    config: model.ModelConfig | None = None,
    transport: model.Transport | None = None,
) -> dict[str, Any]:
    validate_case(case)
    facts = build_facts(case)
    cfg = config if config is not None else model.resolve_config()
    output, requests = model.call_model(case, facts, config=cfg, transport=transport)
    gate_result = gate.check_output(output, facts)
    if not gate_result["passed"]:
        raise GateRejected("门禁未通过：" + "、".join(gate_result["failed"]), gate_result)
    meta = {
        "base_url": cfg.base_url,
        "model": cfg.model,
        "http_requests": requests,
        "temperature": 0,
    }
    return _assemble(case, facts, output, gate_result, stage="B", model_meta=meta)


def planner_decider(
    case: dict[str, Any],
    facts: dict[str, Any],
    config: model.ModelConfig | None = None,
    transport: model.Transport | None = None,
) -> tuple[Any, dict[str, int]]:
    """Return a tool-or-final callback and a mutable request counter."""
    cfg = config if config is not None else model.resolve_config()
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
    validate_case(case)
    facts = build_facts(case)
    source_refs = build_draft(case)["source_refs"]
    cfg = config if config is not None else model.resolve_config()
    decide, counters = planner_decider(case, facts, config=cfg, transport=transport)
    output, trace = run_plan(facts, source_refs, decide)
    validate_plan(trace, output, facts, source_refs)
    gate_result = gate.check_output(output, facts)
    if not gate_result["passed"]:
        raise GateRejected("门禁未通过：" + "、".join(gate_result["failed"]), gate_result)
    plan = {
        **plan_summary(trace),
        "trace": trace,
        "explanation": explain_trace(trace),
    }
    meta = {
        "base_url": cfg.base_url,
        "model": cfg.model,
        "http_requests": counters["requests"],
        "temperature": 0,
    }
    return _assemble(
        case, facts, output, gate_result,
        stage="C", plan=plan, model_meta=meta,
    )


def apply_edits(payload: dict[str, Any], edits: dict[str, Any]) -> dict[str, Any]:
    """Edit only the four model fields; preserve original and replayable log."""
    if payload.get("status") == "confirmed":
        raise GateRejected("已确认版本不能再改写；请基于新输入重新运行")
    _verify_review(payload)
    if not isinstance(edits, dict) or not edits:
        raise GateRejected("edits 必须是非空对象")
    unknown = set(edits) - EDIT_FIELDS
    if unknown:
        raise GateRejected(f"未知编辑字段：{sorted(unknown)}")
    base = copy.deepcopy(payload["model_output"])
    output = copy.deepcopy(base)
    output.update(copy.deepcopy(edits))
    if output == base:
        return copy.deepcopy(payload)
    gate_result = gate.check_output(output, payload["hard_facts"])
    if not gate_result["passed"]:
        raise GateRejected("门禁未通过：" + "、".join(gate_result["failed"]), gate_result)
    entry = {
        "fields": sorted(edits),
        "before": {field: copy.deepcopy(base.get(field)) for field in sorted(edits)},
        "after": {field: copy.deepcopy(output.get(field)) for field in sorted(edits)},
        "at": now_text(),
    }
    edited = copy.deepcopy(payload)
    edited["status"] = "model_validated"
    edited["edited"] = True
    edited["model_output"] = output
    edited["model_output_sha256"] = _digest(output)
    edited["edited_output_sha256"] = _digest(output)
    edited["edit_log"] = [*copy.deepcopy(payload.get("edit_log", [])), entry]
    edited["edits"] = [item["fields"] for item in edited["edit_log"]]
    edited["gate"] = gate_result
    edited["updated_at"] = now_text()
    edited["final_sha256"] = _final_sha(edited)
    edited["review_id"] = f"EG-{edited['final_sha256'][:12].upper()}"
    edited["output"] = copy.deepcopy(output)
    edited["sheet_markdown"] = render.render_sheet(edited)
    edited["sheet_sha256"] = hashlib.sha256(
        edited["sheet_markdown"].encode("utf-8")
    ).hexdigest()
    _verify_review(edited)
    return edited


def _verify_review(review: dict[str, Any]) -> None:
    """Recompute the whole record from case, original output and edit log."""
    if not isinstance(review, dict):
        raise GateRejected("复核记录必须是对象")
    case = review.get("case")
    if not isinstance(case, dict):
        raise GateRejected("复核记录缺少原始 case，拒绝确认")
    validate_case(case)
    draft = build_draft(case)
    facts = build_facts(case)
    for key in DRAFT_KEYS:
        if review.get(key) != draft[key]:
            raise GateRejected(f"{key} 与原始 case 重算结果不一致，拒绝确认")
    if review.get("hard_facts") != facts:
        raise GateRejected("硬事实正文与原始 case 重算结果不一致，拒绝确认")
    if review.get("hard_facts_sha256") != _digest(facts):
        raise GateRejected("硬事实摘要与正文不一致，拒绝确认")
    if review.get("facts_sha256") != _digest(facts):
        raise GateRejected("事实摘要兼容字段不一致，拒绝确认")
    if review.get("status") not in {"model_validated", "confirmed"}:
        raise GateRejected("复核状态非法，拒绝确认")
    stage = review.get("stage")
    if stage not in {"B", "C"}:
        raise GateRejected("阶段必须是 B 或 C，拒绝确认")
    plan = review.get("agent_plan")
    if stage == "B" and plan is not None:
        raise GateRejected("B 阶段不允许证据规划，拒绝确认")
    if stage == "C" and not isinstance(plan, dict):
        raise GateRejected("C 阶段缺少证据规划，拒绝确认")

    original = review.get("original_output")
    current = review.get("model_output")
    if not isinstance(original, dict) or not isinstance(current, dict):
        raise GateRejected("复核记录缺少原模型稿或当前稿，拒绝确认")
    original_sha = _digest(original)
    current_sha = _digest(current)
    if review.get("original_output_sha256") != original_sha:
        raise GateRejected("原模型稿摘要不一致，拒绝确认")
    if review.get("model_output_sha256") != current_sha:
        raise GateRejected("当前稿摘要不一致，拒绝确认")
    if review.get("facts") != facts or review.get("output") != current:
        raise GateRejected("兼容字段与当前事实或当前稿不一致，拒绝确认")
    original_gate = gate.check_output(original, facts)
    if not original_gate["passed"]:
        raise GateRejected("原模型稿未通过门禁，拒绝确认")
    current_gate = gate.check_output(current, facts)
    if not current_gate["passed"]:
        raise GateRejected("当前稿未通过门禁，拒绝确认")

    edited = bool(review.get("edited"))
    edit_log = review.get("edit_log")
    if not edited:
        if current != original:
            raise GateRejected("未标记编辑但当前稿与原模型稿不同，拒绝确认")
        if edit_log not in (None, []):
            raise GateRejected("未标记编辑但存在编辑日志，拒绝确认")
        if review.get("edited_output_sha256") not in (None, ""):
            raise GateRejected("未标记编辑但存在编辑终稿摘要，拒绝确认")
    else:
        if not isinstance(edit_log, list) or not edit_log:
            raise GateRejected("编辑日志缺失，拒绝确认")
        replayed = copy.deepcopy(original)
        for index, entry in enumerate(edit_log):
            if not isinstance(entry, dict):
                raise GateRejected(f"编辑日志第 {index + 1} 条格式非法，拒绝确认")
            fields = entry.get("fields")
            before = entry.get("before")
            after = entry.get("after")
            if (
                not isinstance(fields, list)
                or not fields
                or any(field not in EDIT_FIELDS for field in fields)
                or len(set(fields)) != len(fields)
                or not isinstance(before, dict)
                or not isinstance(after, dict)
                or set(before) != set(fields)
                or set(after) != set(fields)
            ):
                raise GateRejected(f"编辑日志第 {index + 1} 条字段非法，拒绝确认")
            for field in fields:
                if replayed.get(field) != before[field]:
                    raise GateRejected(
                        f"编辑日志第 {index + 1} 条 before 无法从原稿重放，拒绝确认"
                    )
                replayed[field] = copy.deepcopy(after[field])
        if replayed != current:
            raise GateRejected("编辑日志无法从原模型稿重放为当前稿，拒绝确认")
        if review.get("edited_output_sha256") != current_sha:
            raise GateRejected("编辑终稿摘要不一致，拒绝确认")

    plan_sha = ""
    if plan is not None:
        trace = plan.get("trace")
        if not isinstance(trace, list):
            raise GateRejected("证据规划轨迹缺失，拒绝确认")
        try:
            validate_plan(trace, original, facts, review["source_refs"])
        except PlanError as exc:
            raise GateRejected(str(exc)) from exc
        expected_plan = {
            **plan_summary(trace),
            "trace": trace,
            "explanation": explain_trace(trace),
        }
        if plan != expected_plan:
            raise GateRejected("证据规划摘要、解释或轨迹不一致，拒绝确认")
        plan_sha = _digest(plan)
    if review.get("plan_sha256") != plan_sha:
        raise GateRejected("证据规划摘要不一致，拒绝确认")

    meta = review.get("model_meta")
    if not isinstance(meta, dict):
        raise GateRejected("模型调用信息缺失，拒绝确认")
    if review.get("model_meta_sha256") != _digest(meta):
        raise GateRejected("模型调用信息摘要不一致，拒绝确认")
    if review.get("gate") != current_gate:
        raise GateRejected("门禁记录与当前稿复算结果不一致，拒绝确认")

    expected_final = _final_sha(review)
    if review.get("final_sha256") != expected_final:
        raise GateRejected("内容摘要与确认记录不一致，拒绝确认")
    if review.get("review_id") != f"EG-{expected_final[:12].upper()}":
        raise GateRejected("复核编号与 final 摘要不一致，拒绝确认")
    expected_sheet = render.render_sheet(review)
    if review.get("sheet_markdown") != expected_sheet:
        raise GateRejected("成稿摘要/Markdown 与当前复核内容不一致，拒绝确认")
    if review.get("sheet_sha256") != hashlib.sha256(
        expected_sheet.encode("utf-8")
    ).hexdigest():
        raise GateRejected("成稿摘要与内容不一致，拒绝确认")


def confirm_review(payload: dict[str, Any], now: str) -> dict[str, Any]:
    _verify_review(payload)
    if payload.get("status") == "confirmed":
        return copy.deepcopy(payload)
    confirmed = copy.deepcopy(payload)
    confirmed["status"] = "confirmed"
    confirmed["confirmed_at"] = now
    confirmed["sheet_markdown"] = render.render_sheet(confirmed)
    confirmed["sheet_sha256"] = hashlib.sha256(
        confirmed["sheet_markdown"].encode("utf-8")
    ).hexdigest()
    _verify_review(confirmed)
    return confirmed


__all__ = [
    "CaseValidationError",
    "GateRejected",
    "PlanError",
    "apply_edits",
    "build_draft",
    "build_facts",
    "canonical_digest",
    "confirm_review",
    "load_case",
    "now_text",
    "planner_decider",
    "run_agent_review",
    "run_review",
    "validate_case",
]