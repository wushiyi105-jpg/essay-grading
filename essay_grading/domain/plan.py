"""Model-driven tool-or-final planning for essay-grading."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from essay_grading.domain.gate import GateRejected, check_output
from essay_grading.domain.tools import (
    TOOL_STEP_LIMIT,
    TOOL_VERSION,
    ToolError,
    ToolRegistry,
)

ActionCallback = Callable[[dict[str, Any], list[dict[str, Any]]], dict[str, Any]]


class PlanError(ValueError):
    """The plan violates the tool-or-final protocol."""


class PlanStepLimitError(PlanError):
    """The planner exceeded the allowed number of decisions."""


def _step_record(
    index: int,
    action: str,
    payload: dict[str, Any],
    *,
    ok: bool,
    observation: dict[str, Any] | None = None,
    error: str = "",
    observation_sha256: str = "",
) -> dict[str, Any]:
    return {
        "step": index,
        "action": action,
        "tool": payload.get("tool"),
        "args": payload.get("args", {}),
        "reason": payload.get("reason", ""),
        "ok": ok,
        "observation": observation,
        "observation_sha256": observation_sha256,
        "error": error,
    }


def _decision(step: Any, index: int) -> dict[str, Any]:
    if not isinstance(step, dict):
        raise PlanError(f"step {index} must be an object")
    action = step.get("action")
    if action not in {"tool", "final"}:
        raise PlanError(f"step {index} action must be tool or final")
    if action == "tool":
        expected = {"action", "tool", "args", "reason"}
    else:
        expected = {"action", "output", "reason"}
    extra = [key for key in step if key not in expected]
    missing = [key for key in expected if key not in step]
    if missing or extra:
        raise PlanError(f"step {index} {action} keys must be exactly {sorted(expected)}")
    if not isinstance(step["reason"], str) or not step["reason"].strip():
        raise PlanError(f"step {index} reason must be a non-empty string")
    if action == "tool" and not isinstance(step["args"], dict):
        raise PlanError(f"step {index} args must be an object")
    return step


def validate_output(facts: dict[str, Any], output: Any) -> dict[str, Any]:
    if not isinstance(output, dict):
        raise PlanError("final output must be an object")
    report = check_output(output, facts)
    if not report["passed"]:
        raise GateRejected("门禁未通过：" + "、".join(report["failed"]), report)
    return output


def run_plan(
    facts: dict[str, Any],
    source_refs: list[dict[str, Any]],
    decide: ActionCallback,
    *,
    max_steps: int = TOOL_STEP_LIMIT,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    registry = ToolRegistry(facts, source_refs)
    trace: list[dict[str, Any]] = []
    tool_calls = 0
    for index in range(1, max_steps + 1):
        try:
            step = decide({"step": index, "tools": registry.describe(), "trace": trace}, trace)
        except PlanStepLimitError:
            raise
        except Exception as exc:
            raise PlanError(f"model decision failed at step {index}: {exc}") from exc
        step = _decision(step, index)
        if step["action"] == "tool":
            try:
                result = registry.call(step["tool"], step["args"])
            except ToolError as exc:
                error = f"{type(exc).__name__}: {exc}"
                trace.append(_step_record(index, "tool", step, ok=False, error=error))
                continue
            tool_calls += 1
            trace.append(
                _step_record(
                    index,
                    "tool",
                    step,
                    ok=True,
                    observation=result["observation"],
                    observation_sha256=result["observation_sha256"],
                )
            )
            continue
        if tool_calls == 0:
            message = "final requires tool observation"
            trace.append(_step_record(index, "final", step, ok=False, error=message))
            raise PlanError("final before any successful tool call")
        try:
            checked = validate_output(facts, step["output"])
        except (GateRejected, PlanError) as exc:
            trace.append(_step_record(index, "final", step, ok=False, error=str(exc)))
            raise
        trace.append(_step_record(index, "final", step, ok=True))
        return checked, trace
    raise PlanStepLimitError(f"plan exceeded {max_steps} steps without final")


def validate_plan(trace: Any, output: Any, facts: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(trace, list) or not trace:
        raise PlanError("plan trace must be a non-empty array")
    checked_output = validate_output(facts, output)
    last = trace[-1]
    if not isinstance(last, dict) or last.get("action") != "final" or last.get("ok") is not True:
        raise PlanError("plan must end with a successful final step")
    tool_steps = [
        item
        for item in trace
        if isinstance(item, dict) and item.get("action") == "tool" and item.get("ok")
    ]
    if not tool_steps:
        raise PlanError("plan must contain at least one successful tool call")
    for item in tool_steps:
        if not isinstance(item.get("observation_sha256"), str) or not item["observation_sha256"]:
            raise PlanError("tool step must carry observation_sha256")
        if not isinstance(item.get("observation"), dict):
            raise PlanError("tool step must carry an observation object")
    if len(trace) > TOOL_STEP_LIMIT:
        raise PlanError(f"plan trace exceeds {TOOL_STEP_LIMIT} steps")
    return checked_output


def replay_tools(
    facts: dict[str, Any],
    source_refs: list[dict[str, Any]],
    trace: list[dict[str, Any]],
) -> None:
    """Recompute every successful observation and compare content and digest."""
    registry = ToolRegistry(facts, source_refs)
    for item in trace:
        if not isinstance(item, dict) or item.get("action") != "tool" or item.get("ok") is not True:
            continue
        result = registry.call(item.get("tool"), item.get("args"))
        if result["observation_sha256"] != item.get("observation_sha256"):
            raise PlanError(f"tool observation digest mismatch at step {item.get('step')}")
        if result["observation"] != item.get("observation"):
            raise PlanError(f"tool observation content mismatch at step {item.get('step')}")


def plan_summary(trace: list[dict[str, Any]]) -> dict[str, Any]:
    tools = [item["tool"] for item in trace if item.get("action") == "tool" and item.get("ok")]
    return {
        "tool_version": TOOL_VERSION,
        "step_limit": TOOL_STEP_LIMIT,
        "step_count": len(trace),
        "tool_calls": len(tools),
        "tools": tools,
    }


def explain_trace(trace: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for item in trace:
        if item.get("action") == "tool":
            status = "成功" if item.get("ok") else "失败"
            lines.append(
                f"第 {item['step']} 步：查 {item['tool']}（{status}）；"
                f"原因：{item.get('reason', '')}"
            )
        else:
            lines.append(f"第 {item['step']} 步：给出分层批注与局部修订")
    return "\n".join(lines)


def dump_trace(trace: list[dict[str, Any]]) -> str:
    return json.dumps(trace, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
