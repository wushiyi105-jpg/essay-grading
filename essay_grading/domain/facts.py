"""Deterministic facts for essay grading: counts, rule hits, dimension scores."""
from __future__ import annotations

import re
import statistics
from typing import Any

from essay_grading.domain import spec


def split_paragraphs(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = [block.strip() for block in normalized.split("\n")]
    return [block for block in blocks if block]


def split_sentences(paragraph: str) -> list[str]:
    parts = re.split(r"(?<=[。！？!?])", paragraph)
    return [part.strip() for part in parts if part.strip()]


def count_chars(text: str) -> int:
    return len(re.sub(r"\s", "", text))


def _sentence_body(sentence: str) -> str:
    return sentence.rstrip(spec.SENTENCE_END).strip()


def _dedupe(anchors: dict[str, int], base: str) -> str:
    count = anchors.get(base, 0) + 1
    anchors[base] = count
    return base if count == 1 else f"{base}#{count}"


def _problem(
    code: str,
    anchor: str,
    paragraph: str,
    evidence: str,
    detail: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rule = spec.PROBLEMS[code]
    item: dict[str, Any] = {
        "code": code,
        "anchor": anchor,
        "name": rule["name"],
        "dimension": rule["dimension"],
        "severity": rule["severity"],
        "basis": rule["basis"],
        "paragraph": paragraph,
        "evidence": evidence,
        "detail": detail,
        "required_verdict": "需修改" if rule["severity"] == "阻断" else "建议复核",
    }
    if extra:
        item.update(extra)
    return item


def analyze_essay(text: str, genre: str) -> dict[str, Any]:
    profile = spec.genre_profile(genre)
    paragraphs = split_paragraphs(text)
    if not paragraphs:
        raise ValueError("作文正文为空")

    paragraph_rows: list[dict[str, Any]] = []
    problems: list[dict[str, Any]] = []
    anchors: dict[str, int] = {}

    total_chars = 0
    all_sentences: list[dict[str, Any]] = []
    for index, paragraph in enumerate(paragraphs, start=1):
        pid = f"P{index:02d}"
        chars = count_chars(paragraph)
        total_chars += chars
        sentences = split_sentences(paragraph)
        for sentence in sentences:
            all_sentences.append(
                {"pid": pid, "text": sentence, "chars": count_chars(_sentence_body(sentence))}
            )
        paragraph_rows.append(
            {
                "pid": pid,
                "chars": chars,
                "sentences": len(sentences),
                "text": paragraph,
            }
        )

    # 1) 字数与段落层次
    min_words = int(profile["min_words"])  # type: ignore[arg-type]
    min_paragraphs = int(profile["min_paragraphs"])  # type: ignore[arg-type]
    if total_chars < min_words:
        problems.append(
            _problem(
                "F-WORD-COUNT-LOW",
                _dedupe(anchors, "DOC:F-WORD-COUNT-LOW"),
                "DOC",
                f"全文 {total_chars} 字",
                f"低于 {genre} 最低字数 {min_words} 字，缺 {min_words - total_chars} 字",
            )
        )
    if len(paragraphs) < min_paragraphs:
        problems.append(
            _problem(
                "F-PARAGRAPH-LOW",
                _dedupe(anchors, "DOC:F-PARAGRAPH-LOW"),
                "DOC",
                f"共 {len(paragraphs)} 段",
                f"{genre} 至少需要 {min_paragraphs} 段层次，"
                f"缺 {min_paragraphs - len(paragraphs)} 段",
            )
        )

    # 2) 要素覆盖
    element_terms: dict[str, tuple[str, ...]] = profile["element_terms"]  # type: ignore[assignment]
    element_hits: dict[str, list[str]] = {}
    for element in profile["elements"]:  # type: ignore[union-attr]
        hits = [term for term in element_terms[element] if term in text]
        element_hits[element] = hits
        if not hits:
            problems.append(
                _problem(
                    "F-ELEMENT-MISSING",
                    _dedupe(anchors, "DOC:F-ELEMENT-MISSING"),
                    "DOC",
                    f"未出现「{element}」线索词",
                    f"{genre}必备要素「{element}」在原文中找不到落点",
                    {"element": element},
                )
            )

    # 3) 段落均衡
    chars_list = [row["chars"] for row in paragraph_rows]
    mean_chars = statistics.fmean(chars_list) if chars_list else 0.0
    stdev = statistics.pstdev(chars_list) if len(chars_list) > 1 else 0.0
    balance_ratio = round(stdev / mean_chars, 3) if mean_chars else 0.0
    thin_floor = spec.LIMITS["paragraph_min_chars"]  # type: ignore[operator]
    thin = [row["pid"] for row in paragraph_rows if row["chars"] < thin_floor]
    if (balance_ratio > spec.LIMITS["balance_ratio"] or thin) and len(paragraph_rows) > 3:  # type: ignore[operator]
        problems.append(
            _problem(
                "F-STRUCT-BALANCE",
                _dedupe(anchors, "DOC:F-STRUCT-BALANCE"),
                "DOC",
                f"段落字数离散度 {balance_ratio}",
                "段落长短差异过大：" + ("、".join(thin) if thin else "相邻段落字数落差明显"),
                {"thin_paragraphs": thin},
            )
        )

    # 4) 错别字
    for row in paragraph_rows:
        for wrong, right in spec.TYPO_MAP.items():
            start = 0
            while True:
                position = row["text"].find(wrong, start)
                if position < 0:
                    break
                start = position + len(wrong)
                problems.append(
                    _problem(
                        "F-TYPO",
                        _dedupe(anchors, f"{row['pid']}:F-TYPO"),
                        row["pid"],
                        wrong,
                        f"「{wrong}」应为「{right}」",
                        {"suggestion": right},
                    )
                )

    # 5) 长句与逗号连句
    for sentence in all_sentences:
        body = _sentence_body(sentence["text"])
        commas = body.count("，") + body.count(",")
        if sentence["chars"] > spec.LIMITS["long_sentence"]:  # type: ignore[operator]
            problems.append(
                _problem(
                    "F-LONG-SENTENCE",
                    _dedupe(anchors, f"{sentence['pid']}:F-LONG-SENTENCE"),
                    sentence["pid"],
                    body[:30],
                    f"单句 {sentence['chars']} 字，句内没有句末标点，读者需要一口气读完",
                )
            )
        if commas >= spec.LIMITS["comma_splice_commas"]:  # type: ignore[operator]
            problems.append(
                _problem(
                    "F-COMMA-SPLICE",
                    _dedupe(anchors, f"{sentence['pid']}:F-COMMA-SPLICE"),
                    sentence["pid"],
                    body[:30],
                    f"一句里连用 {commas} 个逗号，主谓宾被切成碎片",
                )
            )

    # 6) 口头词重复与空泛词密度
    for word in spec.REPEAT_WORDS:
        times = text.count(word)
        if times >= spec.LIMITS["repeat_count"]:  # type: ignore[operator]
            problems.append(
                _problem(
                    "F-REPEAT",
                    _dedupe(anchors, f"DOC:F-REPEAT:{word}"),
                    "DOC",
                    word,
                    f"「{word}」全篇出现 {times} 次，衔接显得单调",
                )
            )

    weak_total = sum(text.count(word) for word in spec.WEAK_WORDS)
    dense_rows = [
        row["pid"]
        for row in paragraph_rows
        if sum(row["text"].count(word) for word in spec.WEAK_WORDS)
        >= spec.LIMITS["weak_paragraph"]  # type: ignore[operator]
    ]
    if weak_total >= spec.LIMITS["weak_total"] or dense_rows:  # type: ignore[operator]
        problems.append(
            _problem(
                "F-WEAK-DENSITY",
                _dedupe(anchors, "DOC:F-WEAK-DENSITY"),
                "DOC",
                f"空泛词共 {weak_total} 处",
                "空泛修饰词偏多，具体动作与细节被稀释",
                {"weak_total": weak_total, "dense_paragraphs": dense_rows},
            )
        )

    # 7) 中英标点混用
    for row in paragraph_rows:
        hits = [char for char in row["text"] if char in spec.ENGLISH_PUNCT]
        if hits:
            problems.append(
                _problem(
                    "F-PUNCT-MIX",
                    _dedupe(anchors, f"{row['pid']}:F-PUNCT-MIX"),
                    row["pid"],
                    "".join(sorted(set(hits))),
                    f"中文正文里出现 {len(hits)} 个英文标点",
                    {"count": len(hits)},
                )
            )

    # 8) 四维得分
    penalties: dict[str, float] = {name: 0.0 for name in spec.DIMENSIONS}
    for item in problems:
        rule = spec.PROBLEMS[item["code"]]
        penalties[str(rule["dimension"])] += float(rule["penalty"])  # type: ignore[arg-type]
    dimension_scores = {
        name: spec.round1(spec.clamp(100.0 - penalties[name])) for name in spec.DIMENSIONS
    }
    total = spec.round1(
        sum(dimension_scores[name] * spec.DIMENSION_WEIGHTS[name] for name in spec.DIMENSIONS)
    )

    sentence_chars = [item["chars"] for item in all_sentences]
    closing_chars = paragraph_rows[-1]["chars"] if paragraph_rows else 0
    opening_chars = paragraph_rows[0]["chars"] if paragraph_rows else 0

    counts_by_code: dict[str, int] = {}
    counts_by_severity: dict[str, int] = {}
    for item in problems:
        counts_by_code[item["code"]] = counts_by_code.get(item["code"], 0) + 1
        severity = str(item["severity"])
        counts_by_severity[severity] = counts_by_severity.get(severity, 0) + 1

    return {
        "genre": genre,
        "paragraphs": paragraph_rows,
        "sentences": all_sentences,
        "problems": problems,
        "counts": {
            "words": total_chars,
            "paragraphs": len(paragraphs),
            "sentences": len(all_sentences),
            "avg_sentence_chars": (
                round(statistics.fmean(sentence_chars), 1) if sentence_chars else 0.0
            ),
            "max_sentence_chars": max(sentence_chars) if sentence_chars else 0,
            "problems": len(problems),
            "blocking": counts_by_severity.get("阻断", 0),
            "reminders": counts_by_severity.get("提醒", 0),
            "typos": counts_by_code.get("F-TYPO", 0),
            "by_code": counts_by_code,
        },
        "structure": {
            "opening_chars": opening_chars,
            "closing_chars": closing_chars,
            "opening_share": round(opening_chars / total_chars, 3) if total_chars else 0.0,
            "closing_share": round(closing_chars / total_chars, 3) if total_chars else 0.0,
            "balance_ratio": balance_ratio,
            "thin_paragraphs": thin,
            "min_words": min_words,
            "min_paragraphs": min_paragraphs,
        },
        "elements": element_hits,
        "scores": {
            "dimensions": dimension_scores,
            "total": total,
            "band": spec.score_band(total),
            "penalties": {name: spec.round1(value) for name, value in penalties.items()},
        },
        "numerals": sorted({int(number) for number in spec.DIGIT.findall(text)}
                           | {total_chars, len(paragraphs), len(all_sentences), len(problems)}),
    }
