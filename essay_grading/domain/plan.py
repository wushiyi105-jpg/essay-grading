"""Model-driven tool-or-final planning for essay-grading."""

from __future__ import annotations

import hashlib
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


def _digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

TRACE_KEYS = frozenset(
    {
        "step",
        "action",
        "tool",
        "args",
        "reason",
        "ok",
        "observation",
        "observation_sha256",
        "error",
        "output",
    }
)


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
    output: dict[str, Any] | None = None,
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
        "output": output,
    }


def _decision(step: Any, index: int) -> dict[str, Any]:
    if not isinstance(step, dict):
        raise PlanError(f"step {index} must be an object")
    action = step.get("action")
    if action not in {"tool", "final"}:
        raise PlanError(f"step {index} action must be tool or final")
    expected = (
        {"action", "tool", "args", "reason"}
        if action == "tool"
        else {"action", "output", "reason"}
    )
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
        raise GateRejected(report)
    return output


def _check_tool_step(item: dict[str, Any], registry: ToolRegistry, index: int) -> None:
    tool = item.get("tool")
    args = item.get("args")
    if not isinstance(tool, str) or not tool.strip():
        raise PlanError(f"step {index} tool must be a non-empty string")
    if not isinstance(args, dict):
        raise PlanError(f"step {index} args must be an object")
    if item.get("output") is not None:
        raise PlanError(f"step {index} tool step must not carry final output")
    if item.get("ok") is True:
        observation = item.get("observation")
        digest = item.get("observation_sha256")
        if not isinstance(observation, dict):
            raise PlanError(f"step {index} successful tool must carry observation object")
        if not isinstance(digest, str) or not digest:
            raise PlanError(f"step {index} successful tool must carry observation_sha256")
        if item.get("error") != "":
            raise PlanError(f"step {index} successful tool must not carry error")
        if _digest(observation) != digest:
            raise PlanError(f"tool observation digest mismatch at step {index}")
        result = registry.call(tool, args)
        if result["observation_sha256"] != digest:
            raise PlanError(f"tool observation digest mismatch at step {index}")
        if result["observation"] != observation:
            raise PlanError(f"tool observation content mismatch at step {index}")
        return
    if item.get("ok") is not False:
        raise PlanError(f"step {index} ok must be boolean")
    if item.get("observation") is not None or item.get("observation_sha256") != "":
        raise PlanError(f"step {index} failed tool must not carry observation")
    error = item.get("error")
    if not isinstance(error, str) or not error.strip():
        raise PlanError(f"step {index} failed tool must carry error")
    try:
        registry.call(tool, args)
    except ToolError as exc:
        expected = f"{type(exc).__name__}: {exc}"
        if expected != error:
            raise PlanError(f"tool error mismatch at step {index}: {expected}") from exc
    else:
        raise PlanError(f"step {index} claims failure but tool succeeded")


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
        trace.append(_step_record(index, "final", step, ok=True, output=checked))
        return checked, trace
    raise PlanStepLimitError(f"plan exceeded {max_steps} steps without final")


def validate_plan(
    trace: Any,
    output: Any,
    facts: dict[str, Any],
    source_refs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not isinstance(trace, list) or not trace:
        raise PlanError("plan trace must be a non-empty array")
    checked_output = validate_output(facts, output)
    registry = ToolRegistry(facts, source_refs)
    seen_final = False
    tool_calls = 0
    for index, item in enumerate(trace, start=1):
        if not isinstance(item, dict):
            raise PlanError(f"step {index} must be an object")
        if set(item) != TRACE_KEYS:
            raise PlanError(f"step {index} keys must be exactly {sorted(TRACE_KEYS)}")
        if item.get("step") != index:
            raise PlanError(f"step {index} number must be {index}")
        if item.get("action") not in {"tool", "final"}:
            raise PlanError(f"step {index} action must be tool or final")
        if not isinstance(item.get("reason"), str) or not item["reason"].strip():
            raise PlanError(f"step {index} reason must be a non-empty string")
        if item["action"] == "tool":
            if seen_final:
                raise PlanError(f"step {index} appears after final")
            _check_tool_step(item, registry, index)
            if item.get("ok") is True:
                tool_calls += 1
            continue
        if seen_final:
            raise PlanError("plan must contain exactly one final step")
        seen_final = True
        if item.get("ok") is not True:
            raise PlanError("final step must be successful")
        if tool_calls == 0:
            raise PlanError("plan must contain at least one successful tool call")
        if item.get("tool") is not None or item.get("args") != {}:
            raise PlanError("final step must not carry tool arguments")
        if item.get("observation") is not None or item.get("observation_sha256") != "":
            raise PlanError("final step must not carry observation")
        if item.get("error") != "":
            raise PlanError("final step must not carry error")
        if item.get("output") != checked_output:
            raise PlanError("final step output must equal the raw model output")
    if not seen_final or trace[-1].get("action") != "final":
        raise PlanError("plan must end with a successful final step")
    if len(trace) > TOOL_STEP_LIMIT:
        raise PlanError(f"plan trace exceeds {TOOL_STEP_LIMIT} steps")
    return checked_output


def replay_tools(
    facts: dict[str, Any],
    source_refs: list[dict[str, Any]],
    trace: list[dict[str, Any]],
) -> None:
    """Recompute every tool step, including failures, without a final output."""
    registry = ToolRegistry(facts, source_refs)
    for index, item in enumerate(trace, start=1):
        if isinstance(item, dict) and item.get("action") == "tool":
            _check_tool_step(item, registry, index)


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