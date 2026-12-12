"""Read-only evidence tools for essay-grading.

Each tool returns a deterministic observation plus its SHA-256. The planner can
inspect the score sheet, paragraphs, sentences, rule hits, dimensions, severity
and sources, but it can never change counts, scores, anchors or required verdicts.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from essay_grading.domain.spec import DIMENSIONS

TOOL_VERSION = "1.0"
TOOL_STEP_LIMIT = 5
SEVERITIES = ("阻断", "提醒")


class ToolError(ValueError):
    """Unknown tool, bad arguments or unavailable object."""


class ToolNotFoundError(ToolError):
    """The requested tool is not registered."""


class ToolArgumentError(ToolError):
    """Arguments do not match the tool contract."""


def _sha(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _require_str(args: dict[str, Any], key: str) -> str:
    if key not in args:
        raise ToolArgumentError(f"missing argument: {key}")
    value = args[key]
    if not isinstance(value, str) or not value.strip():
        raise ToolArgumentError(f"argument {key} must be a non-empty string")
    return value.strip()


def _only(args: dict[str, Any], keys: tuple[str, ...]) -> None:
    extra = [key for key in args if key not in keys]
    if extra:
        raise ToolArgumentError(f"unexpected arguments: {sorted(extra)}")


class ToolRegistry:
    """Deterministic read-only view over programme facts and score sheet."""

    def __init__(self, facts: dict[str, Any], source_refs: list[dict[str, Any]]) -> None:
        self.facts = facts
        self.source_refs = source_refs
        self._paragraphs = {row["pid"]: row for row in facts["paragraphs"]}
        self._problems = {item["anchor"]: item for item in facts["problems"]}
        self._tools: dict[str, tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
            "essay_overview": (
                "总览：文体、年级、题目、字数/段落/句子计数、结构占比、四维得分与总分等级",
                self._essay_overview,
            ),
            "paragraph_detail": (
                "按 P 段号读取段落字数、句数与原文",
                self._paragraph_detail,
            ),
            "sentence_detail": (
                "按段号读取该段全部句子及其字数",
                self._sentence_detail,
            ),
            "problem_detail": (
                "按证据锚点读取问题码、名称、维度、严重度、依据、证据与要求处理结论",
                self._problem_detail,
            ),
            "dimension_detail": (
                "按 内容/结构/语言/规范 读取维度得分、扣分与该维度全部问题",
                self._dimension_detail,
            ),
            "severity_detail": (
                "按 阻断/提醒 读取锚点、问题码、证据与处理结论",
                self._severity_detail,
            ),
            "source_lookup": (
                "按 S 序号读取来源名称与版本",
                self._source_lookup,
            ),
        }

    @property
    def names(self) -> list[str]:
        return sorted(self._tools)

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "description": desc}
            for name, (desc, _) in sorted(self._tools.items())
        ]

    def call(self, name: Any, args: Any) -> dict[str, Any]:
        if not isinstance(name, str) or name not in self._tools:
            raise ToolNotFoundError(f"unknown tool: {name!r}")
        if not isinstance(args, dict):
            raise ToolArgumentError("arguments must be an object")
        _, handler = self._tools[name]
        observation = handler(args)
        return {
            "tool": name,
            "args": args,
            "observation": observation,
            "observation_sha256": _sha(observation),
        }

    def _essay_overview(self, args: dict[str, Any]) -> dict[str, Any]:
        _only(args, ())
        facts = self.facts
        return {
            "title": facts["title"],
            "genre": facts["genre"],
            "grade": facts["grade"],
            "prompt": facts["prompt"],
            "counts": facts["counts"],
            "structure": facts["structure"],
            "scores": facts["scores"],
            "paragraph_order": [
                {"pid": row["pid"], "chars": row["chars"], "sentences": row["sentences"]}
                for row in facts["paragraphs"]
            ],
        }

    def _paragraph_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        pid = _require_str(args, "pid")
        _only(args, ("pid",))
        row = self._paragraphs.get(pid)
        if row is None:
            raise ToolArgumentError(f"unknown paragraph: {pid}")
        return dict(row)

    def _sentence_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        pid = _require_str(args, "pid")
        _only(args, ("pid",))
        if pid not in self._paragraphs:
            raise ToolArgumentError(f"unknown paragraph: {pid}")
        rows = [item for item in self.facts["sentences"] if item["pid"] == pid]
        return {"pid": pid, "count": len(rows), "sentences": rows}

    def _problem_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        anchor = _require_str(args, "anchor")
        _only(args, ("anchor",))
        item = self._problems.get(anchor)
        if item is None:
            raise ToolArgumentError(f"unknown anchor: {anchor}")
        return dict(item)

    def _dimension_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        dimension = _require_str(args, "dimension")
        _only(args, ("dimension",))
        if dimension not in DIMENSIONS:
            raise ToolArgumentError(f"unknown dimension: {dimension}")
        scores = self.facts["scores"]
        rows = [
            {
                "anchor": item["anchor"],
                "name": item["name"],
                "severity": item["severity"],
                "evidence": item["evidence"],
                "required_verdict": item["required_verdict"],
            }
            for item in self.facts["problems"]
            if item["dimension"] == dimension
        ]
        return {
            "dimension": dimension,
            "score": scores["dimensions"][dimension],
            "penalty": scores["penalties"][dimension],
            "count": len(rows),
            "problems": rows,
        }

    def _severity_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        severity = _require_str(args, "severity")
        _only(args, ("severity",))
        if severity not in SEVERITIES:
            raise ToolArgumentError(f"unknown severity: {severity}")
        rows = [
            {
                "anchor": item["anchor"],
                "code": item["code"],
                "name": item["name"],
                "dimension": item["dimension"],
                "paragraph": item["paragraph"],
                "evidence": item["evidence"],
                "required_verdict": item["required_verdict"],
            }
            for item in self.facts["problems"]
            if item["severity"] == severity
        ]
        return {"severity": severity, "count": len(rows), "problems": rows}

    def _source_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        source_id = _require_str(args, "source_id")
        _only(args, ("source_id",))
        if not source_id.startswith("S") or not source_id[1:].isdigit():
            raise ToolArgumentError("source_id must look like S1")
        position = int(source_id[1:]) - 1
        if position < 0 or position >= len(self.source_refs):
            raise ToolArgumentError(f"unknown source: {source_id}")
        return {"source_id": source_id, **self.source_refs[position]}
