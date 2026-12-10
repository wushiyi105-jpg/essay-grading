"""Build a gate-passing model answer from the program facts, for tests.

Every value here is derived from the computed facts, so the fixture stays valid
when the sample essay changes. Tests mutate one field at a time to prove each
gate actually fires.
"""
from __future__ import annotations

from typing import Any

ACTION = "改为"


def _paragraph_map(facts: dict[str, Any]) -> dict[str, str]:
    return {row["pid"]: row["text"] for row in facts["paragraphs"]}


def _scope(anchor: str, paragraphs: dict[str, str], fallback: str) -> str:
    return paragraphs.get(anchor.split(":", 1)[0], fallback)


def _window(text: str, probe: str, size: int = 18) -> str:
    index = text.find(probe)
    if index < 0 or not probe:
        return text[:size]
    start = max(0, index - 4)
    return text[start : start + size]


def _suggestion(problem: dict[str, Any]) -> str:
    name = problem["name"]
    if problem["code"] == "F-TYPO":
        return f"把「{problem['evidence']}」改为「{problem['suggestion']}」，整句其余不动"
    if problem["code"] == "F-LONG-SENTENCE":
        return "把这一句拆成两到三句短句，在动作转换处改为句号"
    if problem["code"] == "F-COMMA-SPLICE":
        return "把连用的逗号改为句号，按动作顺序拆成短句"
    if problem["code"] == "F-REPEAT":
        return f"删去重复的「{problem['evidence']}」，改用动作或时间词衔接"
    if problem["code"] == "F-PUNCT-MIX":
        return "把中文正文里的英文逗号改为全角逗号，再通读一遍"
    if problem["code"] == "F-STRUCT-BALANCE":
        return "把偏短那一段补上细节，调整到与其他段落相近的篇幅"
    return f"针对{name}补写一处具体细节，删去空泛修饰"


def valid_output(facts: dict[str, Any]) -> dict[str, Any]:
    paragraphs = _paragraph_map(facts)
    full_text = "\n".join(paragraphs.values())
    problems = facts["problems"]
    blocking = [item for item in problems if item["severity"] == "阻断"]

    annotations = []
    for problem in problems:
        scope = _scope(problem["anchor"], paragraphs, full_text)
        quote = _window(scope, str(problem["evidence"]))
        level = "字词" if problem["code"] == "F-TYPO" else (
            "句子" if problem["code"] in {"F-LONG-SENTENCE", "F-COMMA-SPLICE"} else "篇章"
        )
        annotations.append(
            {
                "anchor": problem["anchor"],
                "level": level,
                "quote": quote,
                "issue": f"{problem['detail']}（{problem['anchor']}）",
                "suggestion": _suggestion(problem),
                "problem_refs": [problem["anchor"]],
            }
        )

    revisions = []
    for problem in blocking:
        scope = _scope(problem["anchor"], paragraphs, full_text)
        original = _window(scope, str(problem["evidence"]), 24)
        if problem["code"] == "F-TYPO":
            revised = original.replace(str(problem["evidence"]), str(problem["suggestion"]))
        else:
            revised = original.replace("，", "。", 1)
            if revised == original:
                revised = original + "。这一段停下来喘口气。"
        revisions.append(
            {
                "anchor": problem["anchor"],
                "original": original,
                "revised": revised,
                "reason": f"按批注把{problem['name']}改为更清楚的写法",
                "problem_refs": [problem["anchor"]],
            }
        )

    first_pid = facts["paragraphs"][0]["pid"]
    second_pid = facts["paragraphs"][1]["pid"]
    last_pid = facts["paragraphs"][-1]["pid"]
    highlights = [
        {
            "anchor": first_pid,
            "quote": paragraphs[first_pid][:16],
            "point": "开头用具体时间与场景切入，一句话交代了起因，读者很快进入情境",
        },
        {
            "anchor": second_pid,
            "quote": paragraphs[second_pid][:16],
            "point": "起跑前的动作与手心出汗写出了紧张感，比直接说紧张更有画面",
        },
        {
            "anchor": last_pid,
            "quote": paragraphs[last_pid][:16],
            "point": "结尾把一次长跑和后来遇到的困难连起来，点题不空喊口号",
        },
    ]

    counts = facts["counts"]
    scores = facts["scores"]
    summary = (
        f"本次批改覆盖全文 {counts['words']} 字、{counts['paragraphs']} 段。"
        f"程序按评分细则给出总分 {scores['total']} 分，等级为{scores['band']}。"
        f"主要问题集中在规范与语言两项：错别字 {counts['typos']} 处、"
        f"长句与逗号连句各 1 处，另有口头词重复与中英标点混用。"
        "本次批注逐条给出可执行改法，修订只动局部，不替学生重写整篇。"
    )

    return {
        "summary": summary,
        "annotations": annotations,
        "revisions": revisions,
        "highlights": highlights,
    }
