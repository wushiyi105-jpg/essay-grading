"""Markdown rendering for a graded essay sheet."""
from __future__ import annotations

from typing import Any

from essay_grading.domain import spec


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(header: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * len(header)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(_cell(item) for item in row) + " |")
    return lines


def render_sheet(payload: dict[str, Any]) -> str:
    facts = payload["facts"]
    output = payload["output"]
    gate = payload["gate"]
    scores = facts["scores"]
    counts = facts["counts"]
    structure = facts["structure"]

    lines: list[str] = []
    lines.append(f"# 作文批注与修订稿 · {payload['title']}")
    lines.append("")
    lines.append(f"- 复核编号：`{payload['review_id']}`｜版本 v{payload['version']}")
    lines.append(
        f"- 原模型稿 `{payload['original_output_sha256'][:8]}`｜当前稿 "
        f"`{payload['model_output_sha256'][:8]}`｜编辑终稿 "
        f"`{payload.get('edited_output_sha256', '')[:8] or '—'}`"
        f"｜编辑 {len(payload.get('edit_log', []))} 条"
    )
    lines.append(f"- 文体/年级：{facts['genre']} / {facts['grade']}｜题目：{facts['prompt']}")
    lines.append(
        f"- 字数 {counts['words']}｜段落 {counts['paragraphs']}｜句子 {counts['sentences']}"
        f"｜平均句长 {counts['avg_sentence_chars']} 字"
    )
    lines.append(
        f"- 程序总分 **{scores['total']}**（{scores['band']}）｜四维 "
        + " / ".join(f"{name}{scores['dimensions'][name]}" for name in spec.DIMENSIONS)
    )
    lines.append(
        f"- 规则命中 {counts['problems']} 处（阻断 {counts['blocking']} / 提醒 "
        f"{counts['reminders']}）｜模型批注 {len(output['annotations'])} 条｜"
        f"修订 {len(output['revisions'])} 条"
    )
    lines.append("")

    lines.append("## 一、四维得分")
    lines.append("")
    rows = []
    for name in spec.DIMENSIONS:
        value = scores["dimensions"][name]
        penalty = f"{scores['penalties'][name]:g}"
        rows.append([name, f"{value}", penalty, _dimension_note(facts, name)])
    lines.extend(_table(["维度", "得分", "扣分", "扣分来源"], rows))
    lines.append("")

    lines.append("## 二、结构与要素")
    lines.append("")
    rows = [
        [row["pid"], row["chars"], row["sentences"],
         "偏短" if row["pid"] in structure["thin_paragraphs"] else ""]
        for row in facts["paragraphs"]
    ]
    lines.extend(_table(["段落", "字数", "句数", "标记"], rows))
    lines.append("")
    elements = "、".join(
        f"{name}{'✓' if hits else '✗'}" for name, hits in (
            (name, facts["elements"][name])
            for name in spec.GENRES[facts["genre"]]["elements"]
        )
    )
    lines.append(
        f"要素命中：{elements}；开头占比 {structure['opening_share']:.1%}，"
        f"结尾占比 {structure['closing_share']:.1%}，段落离散度 {structure['balance_ratio']}"
    )
    lines.append("")

    lines.append("## 三、规则命中清单")
    lines.append("")
    if facts["problems"]:
        rows = [
            [
                item["anchor"],
                item["name"],
                item["severity"],
                _short(item["evidence"], 24),
                item["detail"],
                item["required_verdict"],
            ]
            for item in facts["problems"]
        ]
        lines.extend(_table(["锚点", "问题", "严重度", "证据", "说明", "要求"], rows))
    else:
        lines.append("程序未命中任何规则。")
    lines.append("")

    lines.append("## 四、分层批注")
    lines.append("")
    for item in output["annotations"]:
        lines.append(
            f"- **{item['anchor']}｜{item['level']}**：原文「{_short(item['quote'], 40)}」"
        )
        lines.append(f"  - 问题：{item['issue']}")
        lines.append(f"  - 怎么改：{item['suggestion']}")
    lines.append("")

    lines.append("## 五、修订稿（局部可采纳）")
    lines.append("")
    rows = [
        [item["anchor"], _short(item["original"], 30), _short(item["revised"], 30), item["reason"]]
        for item in output["revisions"]
    ]
    lines.extend(_table(["锚点", "原文", "改后", "理由"], rows))
    lines.append("")

    lines.append("## 六、优点")
    lines.append("")
    for item in output["highlights"]:
        lines.append(f"- {item['anchor']}｜「{_short(item['quote'], 40)}」：{item['point']}")
    lines.append("")

    lines.append("## 七、综述与校验")
    lines.append("")
    lines.append(output["summary"])
    lines.append("")
    lines.append(
        f"门禁 {gate['counts']['checks']} 项全部通过（结构/覆盖/一致/证据/可执行/引用/禁用）；"
        f"输入摘要 `{payload['input_sha256'][:8]}`，事实摘要 `{payload['facts_sha256'][:8]}`，"
        f"成稿摘要 `{payload['final_sha256'][:8]}`。"
    )
    lines.append("")
    sources = "；".join(f"{ref['name']}（{ref['version']}）" for ref in payload["source_refs"])
    lines.append("来源：" + sources)
    lines.append("")
    return "\n".join(lines)


def _short(text: str, limit: int) -> str:
    text = str(text).replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _dimension_note(facts: dict[str, Any], name: str) -> str:
    codes = [item["name"] for item in facts["problems"] if item["dimension"] == name]
    return "、".join(codes) if codes else "无扣分"
