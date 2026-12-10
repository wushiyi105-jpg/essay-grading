"""Hard-fact tests: counts, rule hits, structure, scores, genre validation."""
from __future__ import annotations

import pytest

from essay_grading.domain import engine
from essay_grading.domain import facts as facts_mod


def analysis(sample_case):
    return engine.build_facts(sample_case)


def test_counts_words_paragraphs_sentences(sample_case) -> None:
    result = analysis(sample_case)
    assert result["counts"]["words"] == 527
    assert result["counts"]["paragraphs"] == 7
    assert result["counts"]["sentences"] == 16
    assert result["counts"]["max_sentence_chars"] == 97


def test_typos_hit_with_anchors(sample_case) -> None:
    result = analysis(sample_case)
    typos = [item for item in result["problems"] if item["code"] == "F-TYPO"]
    assert [item["anchor"] for item in typos] == [
        "P02:F-TYPO", "P05:F-TYPO", "P06:F-TYPO", "P07:F-TYPO",
    ]
    assert {item["suggestion"] for item in typos} == {"按捺", "迫不及待", "一如既往", "再接再厉"}
    assert all(item["severity"] == "阻断" for item in typos)


def test_long_sentence_and_comma_splice(sample_case) -> None:
    result = analysis(sample_case)
    long_items = [item for item in result["problems"] if item["code"] == "F-LONG-SENTENCE"]
    splice = [item for item in result["problems"] if item["code"] == "F-COMMA-SPLICE"]
    assert len(long_items) == 1 and long_items[0]["anchor"] == "P03:F-LONG-SENTENCE"
    assert len(splice) == 1 and splice[0]["anchor"] == "P03:F-COMMA-SPLICE"
    assert long_items[0]["severity"] == "阻断" and splice[0]["severity"] == "提醒"


def test_repeat_and_punctuation(sample_case) -> None:
    result = analysis(sample_case)
    codes = [item["code"] for item in result["problems"]]
    assert codes.count("F-REPEAT") == 1
    assert codes.count("F-PUNCT-MIX") == 3
    punct = [item for item in result["problems"] if item["code"] == "F-PUNCT-MIX"]
    assert [item["anchor"] for item in punct] == [
        "P02:F-PUNCT-MIX", "P03:F-PUNCT-MIX", "P07:F-PUNCT-MIX",
    ]


def test_structure_thin_paragraph_is_flagged(sample_case) -> None:
    result = analysis(sample_case)
    assert result["structure"]["thin_paragraphs"] == ["P06"]
    balance = [item for item in result["problems"] if item["code"] == "F-STRUCT-BALANCE"]
    assert len(balance) == 1 and balance[0]["severity"] == "提醒"


def test_scores_are_deterministic(sample_case) -> None:
    first = analysis(sample_case)["scores"]
    second = analysis(sample_case)["scores"]
    assert first == second
    assert first["dimensions"] == {"内容": 100.0, "结构": 92.0, "语言": 82.0, "规范": 59.0}
    assert first["total"] == 87.3
    assert first["band"] == "良好"


def test_short_essay_gets_word_count_and_paragraph_hits() -> None:
    short = "今天我很开心。我们去了公园。然后回家了。"
    result = facts_mod.analyze_essay(short, "记叙文")
    codes = {item["code"] for item in result["problems"]}
    assert {"F-WORD-COUNT-LOW", "F-PARAGRAPH-LOW"} <= codes
    assert result["scores"]["total"] < 87.3
    assert result["scores"]["band"] != "优秀"


def test_unknown_genre_is_rejected(sample_case) -> None:
    sample_case["facts"]["essay"]["genre"] = "诗歌"
    with pytest.raises(engine.CaseValidationError):
        engine.build_facts(sample_case)


def test_empty_essay_is_rejected(sample_case) -> None:
    sample_case["facts"]["essay"]["text"] = "   \n  "
    with pytest.raises(engine.CaseValidationError):
        engine.build_facts(sample_case)
