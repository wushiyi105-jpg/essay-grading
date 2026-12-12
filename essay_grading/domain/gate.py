"""Seven gate families (18 checks) between model output and a formal sheet.

The program owns counts, rule hits and scores; the model owns judgement. A sheet
is built only when every check passes; otherwise the review fails loudly.
"""
from __future__ import annotations

import re
from typing import Any

from essay_grading.domain import spec

ANNOTATION_KEYS = {"anchor", "level", "quote", "issue", "suggestion", "problem_refs"}
REVISION_KEYS = {"anchor", "original", "revised", "reason", "problem_refs"}
HIGHLIGHT_KEYS = {"anchor", "quote", "point"}

FIELD_LIMITS = spec.LIMITS


class GateRejected(ValueError):
    """Model output failed at least one gate check."""

    def __init__(self, message: str, report: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.report = report or {"passed": False, "failed": []}

GRADE_WORDS = tuple(label for _, label in spec.SCORE_BANDS)


def _check(checks: list[dict[str, Any]], cid: str, family: str, title: str, ok: bool,
           detail: str = "") -> None:
    checks.append({"id": cid, "family": family, "title": title, "ok": bool(ok),
                   "detail": "" if ok else detail})


def _strings(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, str):
        found.append(value)
    elif isinstance(value, list):
        for item in value:
            found.extend(_strings(item))
    elif isinstance(value, dict):
        for item in value.values():
            found.extend(_strings(item))
    return found


def _anchor_paragraph(anchor: str) -> str:
    return anchor.split(":", 1)[0]


def _shape_ok(items: list[Any], keys: set[str]) -> bool:
    for item in items:
        if not isinstance(item, dict) or set(item) != keys:
            return False
    return True


def _texts_ok(items: list[dict[str, Any]], fields: tuple[str, ...]) -> bool:
    for item in items:
        for field in fields:
            value = item[field]
            if not isinstance(value, str) or not value.strip():
                return False
        refs = item.get("problem_refs")
        if refs is not None:
            if not isinstance(refs, list) or not refs:
                return False
            if any(not isinstance(ref, str) or not ref.strip() for ref in refs):
                return False
    return True


def check_output(output: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    problems = facts["problems"]
    anchors = {item["anchor"]: item for item in problems}
    blocking = [item["anchor"] for item in problems if item["severity"] == "阻断"]
    paragraph = {row["pid"]: row["text"] for row in facts["paragraphs"]}
    full_text = "\n".join(paragraph.values())
    summary = output.get("summary", "")
    annotations = output.get("annotations") or []
    revisions = output.get("revisions") or []
    highlights = output.get("highlights") or []
    body_strings = _strings([summary, annotations, revisions, highlights])
    body = "\n".join(body_strings)

    # G1 结构
    _check(checks, "G1-1", "G1 结构", "summary 为 80-500 字",
           isinstance(summary, str) and 80 <= len(summary.strip()) <= 500,
           f"summary 长度 {len(summary) if isinstance(summary, str) else 'N/A'}")
    annotation_shapes = (
        _shape_ok(annotations, ANNOTATION_KEYS)
        and _texts_ok(annotations, ("anchor", "level", "quote", "issue", "suggestion"))
        and all(item["level"] in spec.LEVELS for item in annotations)
    )
    _check(checks, "G1-2", "G1 结构", "annotations 形状与层级枚举合法", annotation_shapes,
           "annotations 键集/文本/level 不合规")
    revision_shapes = _shape_ok(revisions, REVISION_KEYS) and _texts_ok(
        revisions, ("anchor", "original", "revised", "reason")
    )
    _check(checks, "G1-3", "G1 结构", "revisions 形状合法", revision_shapes,
           "revisions 键集或文本不合规")
    highlight_ok = (
        _shape_ok(highlights, HIGHLIGHT_KEYS)
        and _texts_ok(highlights, ("anchor", "quote", "point"))
        and 3 <= len(highlights) <= 5
        and all(15 <= len(str(item["point"])) <= 120 for item in highlights)
    )
    _check(checks, "G1-4", "G1 结构", "highlights 3-5 条且 15-120 字", highlight_ok,
           "highlights 数量或长度不合规")
    _check(checks, "G1-5", "G1 结构", "annotations 非空且不超过问题数",
           1 <= len(annotations) <= len(problems), f"annotations={len(annotations)}")
    _check(checks, "G1-6", "G1 结构", "revisions 非空、不超问题数且单条 ≤200 字",
           1 <= len(revisions) <= len(problems)
           and all(len(str(item.get("revised", ""))) <= FIELD_LIMITS["revised_max_chars"]
                   for item in revisions),
           "revisions 数量或长度不合规")

    # G2 覆盖
    covered_by_annotation = {ref for item in annotations for ref in item.get("problem_refs", [])}
    missing_annotation = [item["anchor"] for item in problems
                          if item["anchor"] not in covered_by_annotation]
    _check(checks, "G2-1", "G2 覆盖", "annotations 覆盖全部程序问题", not missing_annotation,
           f"漏批注：{missing_annotation}")
    covered_by_revision = {ref for item in revisions for ref in item.get("problem_refs", [])}
    missing_revision = [anchor for anchor in blocking if anchor not in covered_by_revision]
    _check(checks, "G2-2", "G2 覆盖", "revisions 覆盖全部阻断问题", not missing_revision,
           f"漏修订：{missing_revision}")
    unknown_refs = sorted((covered_by_annotation | covered_by_revision) - set(anchors))
    _check(checks, "G2-3", "G2 覆盖", "problem_refs 均能解析到程序问题", not unknown_refs,
           f"未知引用：{unknown_refs}")

    # G3 一致
    number_claims: list[tuple[str, float, float]] = []
    for pattern, truth, label in (
        (r"(?:全文|共|总计|篇幅)[^\d]{0,3}(\d+)\s*字", facts["counts"]["words"], "字数"),
        (r"(\d+(?:\.\d+)?)\s*分", facts["scores"]["total"], "总分"),
        (r"(\d+)\s*(?:个)?段", facts["counts"]["paragraphs"], "段数"),
    ):
        for match in re.finditer(pattern, body):
            number_claims.append((label, float(match.group(1)), float(truth)))
    bad_numbers = [f"{label}声明{value:g}≠{truth:g}" for label, value, truth in number_claims
                   if abs(value - truth) > 1e-6]
    _check(checks, "G3-1", "G3 一致", "数字声明与程序一致", not bad_numbers, "；".join(bad_numbers))

    false_negative = [phrase for phrase in ("没有错别字", "无错别字", "没有病句", "无病句")
                      if phrase in body] if facts["counts"]["typos"] else []
    typo_claims = [int(match.group(1)) for match in re.finditer(r"(\d+)\s*处错别字", body)]
    typo_mismatch = [value for value in typo_claims if value != facts["counts"]["typos"]]
    _check(checks, "G3-2", "G3 一致", "问题结论与程序一致",
           not false_negative and not typo_mismatch,
           f"否认已知问题：{false_negative}；错别字数不符：{typo_mismatch}")
    claimed_grades = [word for word in GRADE_WORDS if word in body]
    _check(checks, "G3-3", "G3 一致", "等级声明与程序一致",
           all(word == facts["scores"]["band"] for word in claimed_grades),
           f"等级声明 {claimed_grades} ≠ {facts['scores']['band']}")

    # G4 证据
    bad_annotation_quotes: list[str] = []
    for item in annotations:
        anchor = str(item.get("anchor", ""))
        quote = str(item.get("quote", "")).strip()
        scope = paragraph.get(_anchor_paragraph(anchor), full_text)
        if len(quote) < FIELD_LIMITS["quote_min_chars"] or quote not in scope:
            bad_annotation_quotes.append(anchor)
    _check(checks, "G4-1", "G4 证据", "批注引文逐字出自对应段落", not bad_annotation_quotes,
           f"引文不实：{bad_annotation_quotes}")
    bad_revisions = [
        str(item.get("anchor", ""))
        for item in revisions
        if len(str(item.get("original", "")).strip()) < FIELD_LIMITS["original_min_chars"]
        or str(item.get("original", "")) not in full_text
        or str(item.get("revised", "")).strip() == str(item.get("original", "")).strip()
    ]
    _check(checks, "G4-2", "G4 证据", "修订原文逐字来自作文且确有改动", not bad_revisions,
           f"修订不实：{bad_revisions}")
    bad_highlights = [
        str(item.get("anchor", ""))
        for item in highlights
        if str(item.get("quote", "")).strip() not in
        paragraph.get(_anchor_paragraph(str(item.get("anchor", ""))), full_text)
    ]
    _check(checks, "G4-3", "G4 证据", "优点引文逐字出自作文", not bad_highlights,
           f"优点引文不实：{bad_highlights}")

    # G5 可执行
    weak_actions = [
        str(item.get("anchor", ""))
        for item in [*annotations, *revisions]
        if not any(word in str(item.get("suggestion") or item.get("reason") or "")
                   for word in spec.ACTION_WORDS)
    ]
    _check(checks, "G5-1", "G5 可执行", "建议含可直接照做的动作词", not weak_actions,
           f"建议缺动作：{weak_actions}")

    # G6 引用
    unknown_anchors = sorted(
        {
            str(item.get("anchor", ""))
            for item in [*annotations, *revisions, *highlights]
            if _anchor_paragraph(str(item.get("anchor", ""))) not in paragraph
            and _anchor_paragraph(str(item.get("anchor", ""))) != "DOC"
        }
    )
    _check(checks, "G6-1", "G6 引用", "批注锚点可解析到段落或 DOC", not unknown_anchors,
           f"未知锚点：{unknown_anchors}")

    # G7 禁用
    forbidden = [phrase for phrase in spec.FORBIDDEN_PHRASES if phrase in body]
    rewritten_scores = re.findall(r"(?:改成|改为)\s*\d+(?:\.\d+)?\s*分", body)
    _check(checks, "G7-1", "G7 禁用", "无掩盖手法与改分表述",
           not forbidden and not rewritten_scores,
           f"禁用表述：{forbidden}；改分：{rewritten_scores}")

    failed = [item for item in checks if not item["ok"]]
    return {
        "passed": not failed,
        "checks_count": len(checks),
        "checks": checks,
        "failed": [item["id"] for item in failed],
        "counts": {
            "checks": len(checks),
            "passed": len(checks) - len(failed),
            "failed": len(failed),
            "annotations": len(annotations),
            "revisions": len(revisions),
            "highlights": len(highlights),
            "problems": len(problems),
            "blocking": len(blocking),
        },
    }


def require_pass(result: dict[str, Any]) -> None:
    if not result["passed"]:
        raise ValueError("门禁未通过：" + "、".join(result["failed"]))
