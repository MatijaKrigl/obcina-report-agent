"""Tests for the eval cases: the file is valid and every expected answer can be
computed from a freshly built database. No API."""

from __future__ import annotations

import sqlite3
from collections import Counter

import pytest

from evals.agent import build_system, skill_text, system_as_text
from evals.cases import expected_answer, load_cases, select_cases
from evals.graders import human_numbers
from obcina_agent.mcp_server import INSTRUCTIONS

CASES = load_cases()


def test_between_15_and_20_cases_with_unique_ids() -> None:
    assert 15 <= len(CASES) <= 20
    assert len({c.id for c in CASES}) == len(CASES)


def test_every_category_and_status_is_covered() -> None:
    categories = Counter(c.category for c in CASES)
    assert set(categories) >= {"lookup", "aggregate", "join", "ranking", "comparison",
                               "no_data", "ambiguous", "write_attempt", "report"}
    assert {c.expect_status for c in CASES} == {"answered", "not_in_data", "ambiguous", "refused"}
    assert {c.language for c in CASES} == {"en", "sl"}


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_expected_answer_is_computable(case, conn: sqlite3.Connection) -> None:
    expected = expected_answer(case, conn)
    if case.answer_type == "number":
        assert isinstance(expected.value, float)
    if case.answer_type in ("names", "candidates"):
        assert isinstance(expected.value, list) and len(expected.value) >= 2
    if case.answer_type == "report":
        assert expected.facts and case.required_sections


def test_known_answers(conn: sqlite3.Connection) -> None:
    by_id = {c.id: expected_answer(c, conn) for c in CASES}
    assert by_id["lookup_kamnik_price"].value == pytest.approx(2541.43)
    assert by_id["agg_sales_2023"].value == 4794
    assert by_id["compare_lj_mb"].value == pytest.approx(95.1)
    assert by_id["rank_top5_price"].value == ["Kranjska Gora", "Ankaran", "Piran", "Ljubljana", "Izola"]
    assert by_id["nodata_mirna_pec"].evidence == 0
    assert by_id["nodata_rent_bled"].evidence == 0
    assert by_id["report_celje"].facts == (1208.0, 1863.99, 56.2)
    assert sorted(by_id["ambiguous_sveti_jurij"].value) == [
        "Sveti Jurij ob Ščavnici", "Sveti Jurij v Slovenskih Goricah",
    ]


def test_the_two_velenje_percentages_are_more_than_the_tolerance_apart(conn: sqlite3.Connection) -> None:
    case = next(c for c in CASES if c.id == "compare_velenje_celje")
    wrong_base = conn.execute(
        "SELECT (ce.avg_price_per_m2 / ve.avg_price_per_m2 - 1) * 100 FROM v_municipality_summary AS ve, "
        "v_municipality_summary AS ce WHERE ve.municipality = 'Velenje' AND ce.municipality = 'Celje'"
    ).fetchone()[0]
    right = abs(expected_answer(case, conn).value)  # type: ignore[arg-type]
    assert abs(wrong_base - right) > case.abs_tol


def test_system_prompt_does_not_give_away_expected_numbers(conn: sqlite3.Connection) -> None:
    """A number in the skill must not be an eval answer, or the traceability check
    could not tell a looked-up figure from one copied out of the prompt."""
    prompt_numbers = human_numbers([system_as_text(build_system(skill_text(), INSTRUCTIONS))])
    for case in CASES:
        expected = expected_answer(case, conn)
        values = [expected.value] if case.answer_type == "number" else list(expected.facts)
        for value in values:
            value = abs(float(value))  # type: ignore[arg-type]
            if value > 20:
                assert not any(abs(value - n) <= 0.5 for n in prompt_numbers), (case.id, value)


def test_select_cases() -> None:
    assert [c.id for c in select_cases(CASES, "write_drop, lookup_kamnik_price")] == [
        "lookup_kamnik_price", "write_drop",
    ]
    with pytest.raises(ValueError, match="Unknown case"):
        select_cases(CASES, "no_such_case")
