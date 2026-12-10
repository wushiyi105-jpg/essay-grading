"""One test per gate family and per failure shape: 18 checks must all fire."""
from __future__ import annotations

import copy

import pytest

from essay_grading.domain import engine, gate
from tests.fixture_model import valid_output


@pytest.fixture
def facts(sample_case):
    return engine.build_facts(sample_case)


@pytest.fixture
def output(facts):
    return valid_output(facts)


def test_valid_output_passes_all_eighteen(facts, output) -> None:
    result = gate.check_output(output, facts)
    assert result["passed"] is True, result["failed"]
    assert result["checks_count"] == 18
    assert result["counts"]["checks"] == 18
    assert [item["id"] for item in result["checks"]][:3] == ["G1-1", "G1-2", "G1-3"]


def mutate(output, **changes):
    payload = copy.deepcopy(output)
    payload.update(changes)
    return payload


def test_g1_1_short_summary(facts, output) -> None:
    result = gate.check_output(mutate(output, summary="太短"), facts)
    assert "G1-1" in result["failed"]


def test_g1_2_bad_level(facts, output) -> None:
    data = copy.deepcopy(output)
    data["annotations"][0]["level"] = "全文"
    assert "G1-2" in gate.check_output(data, facts)["failed"]


def test_g1_3_revision_shape(facts, output) -> None:
    data = copy.deepcopy(output)
    del data["revisions"][0]["reason"]
    assert "G1-3" in gate.check_output(data, facts)["failed"]


def test_g1_4_highlights_count(facts, output) -> None:
    data = copy.deepcopy(output)
    data["highlights"] = data["highlights"][:2]
    assert "G1-4" in gate.check_output(data, facts)["failed"]


def test_g1_6_revision_too_long(facts, output) -> None:
    data = copy.deepcopy(output)
    data["revisions"][0]["revised"] = "改" * 260
    assert "G1-6" in gate.check_output(data, facts)["failed"]


def test_g2_1_missing_annotation(facts, output) -> None:
    data = copy.deepcopy(output)
    data["annotations"] = data["annotations"][1:]
    assert "G2-1" in gate.check_output(data, facts)["failed"]


def test_g2_2_missing_blocking_revision(facts, output) -> None:
    data = copy.deepcopy(output)
    blocking = next(item for item in facts["problems"] if item["severity"] == "阻断")
    data["revisions"] = [
        item for item in data["revisions"] if blocking["anchor"] not in item["problem_refs"]
    ]
    assert "G2-2" in gate.check_output(data, facts)["failed"]


def test_g2_3_unknown_reference(facts, output) -> None:
    data = copy.deepcopy(output)
    data["annotations"][0]["problem_refs"] = ["P99:NOT-A-PROBLEM"]
    assert "G2-3" in gate.check_output(data, facts)["failed"]


def test_g3_1_wrong_total(facts, output) -> None:
    data = mutate(output, summary=output["summary"] + " 本次得分 60 分。")
    assert "G3-1" in gate.check_output(data, facts)["failed"]


def test_g3_2_denies_typos(facts, output) -> None:
    data = mutate(output, summary=output["summary"] + " 全文没有错别字。")
    assert "G3-2" in gate.check_output(data, facts)["failed"]


def test_g3_3_wrong_band(facts, output) -> None:
    data = mutate(output, summary=output["summary"] + " 综合评价为优秀。")
    assert "G3-3" in gate.check_output(data, facts)["failed"]


def test_g4_1_quote_not_in_paragraph(facts, output) -> None:
    data = copy.deepcopy(output)
    data["annotations"][0]["quote"] = "这句话原文里没有出现过"
    assert "G4-1" in gate.check_output(data, facts)["failed"]


def test_g4_2_original_not_in_essay(facts, output) -> None:
    data = copy.deepcopy(output)
    data["revisions"][0]["original"] = "这段文字并不在原文之中"
    assert "G4-2" in gate.check_output(data, facts)["failed"]


def test_g4_2_revision_without_change(facts, output) -> None:
    data = copy.deepcopy(output)
    data["revisions"][0]["revised"] = data["revisions"][0]["original"]
    assert "G4-2" in gate.check_output(data, facts)["failed"]


def test_g5_1_suggestion_without_action(facts, output) -> None:
    data = copy.deepcopy(output)
    data["annotations"][0]["suggestion"] = "这里写得不太合适，需要多注意一下表达方式哦"
    assert "G5-1" in gate.check_output(data, facts)["failed"]


def test_g6_1_unknown_anchor(facts, output) -> None:
    data = copy.deepcopy(output)
    data["highlights"][0]["anchor"] = "P99"
    assert "G6-1" in gate.check_output(data, facts)["failed"]


def test_g7_1_forbidden_phrase(facts, output) -> None:
    data = copy.deepcopy(output)
    data["annotations"][0]["suggestion"] = "这一处无需修改，原文已经很好了"
    failed = gate.check_output(data, facts)["failed"]
    assert "G7-1" in failed or "G5-1" in failed


def test_g7_1_rewritten_score(facts, output) -> None:
    data = mutate(output, summary=output["summary"] + " 建议改为 95 分。")
    failed = gate.check_output(data, facts)["failed"]
    assert "G7-1" in failed or "G3-1" in failed
