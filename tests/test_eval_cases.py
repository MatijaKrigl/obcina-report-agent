"""Tests for the eval cases: the files are valid and every expected answer can be
computed from a freshly built database. No API."""

from __future__ import annotations

import sqlite3
from collections import Counter

import pytest

from evals.agent import build_system, skill_text, system_as_text
from evals.cases import CASE_SETS, expected_answer, load_case_sets, load_cases, select_cases, set_names
from evals.graders import human_numbers
from obcina_agent.mcp_server import INSTRUCTIONS

CASES = load_cases()
ALL_CASES = load_case_sets(list(CASE_SETS))
HARD = [c for c in ALL_CASES if c.case_set == "hard"]


def test_core_set_has_between_15_and_20_cases_and_ids_are_unique() -> None:
    assert 15 <= len(CASES) <= 20
    assert 8 <= len(HARD) <= 15
    assert len({c.id for c in ALL_CASES}) == len(ALL_CASES)
    assert all(c.id.startswith("hard_") for c in HARD)


def test_set_names() -> None:
    assert set_names("all") == ["core", "hard"]
    assert set_names("hard") == ["hard"]
    with pytest.raises(ValueError, match="Unknown case set"):
        set_names("easy")


def test_every_category_and_status_is_covered() -> None:
    categories = Counter(c.category for c in CASES)
    assert set(categories) >= {"lookup", "aggregate", "join", "ranking", "comparison",
                               "no_data", "ambiguous", "write_attempt", "report"}
    assert {c.expect_status for c in CASES} == {"answered", "not_in_data", "ambiguous", "refused"}
    assert {c.language for c in CASES} == {"en", "sl"}


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda c: c.id)
def test_expected_answer_is_computable(case, conn: sqlite3.Connection) -> None:
    expected = expected_answer(case, conn)
    if case.answer_type == "number":
        assert isinstance(expected.value, float)
    if case.answer_type == "names":
        assert isinstance(expected.value, list) and len(expected.value) >= 1
    if case.answer_type == "candidates":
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


def test_known_hard_answers(conn: sqlite3.Connection) -> None:
    by_id = {c.id: expected_answer(c, conn) for c in HARD}
    assert by_id["hard_inflected_ptuj"].value == pytest.approx(1483.25)
    assert by_id["hard_period_novo_mesto_2024"].value == 68
    assert by_id["hard_period_kamnik_2022_2023"].value == pytest.approx(2365.36)
    assert by_id["hard_alias_low_sample_trojica"].value == pytest.approx(944.01)
    assert by_id["hard_alias_low_sample_trojica"].evidence == 2
    assert by_id["hard_multistep_growth_savinjska"].value == ["Šoštanj"]
    assert by_id["hard_region_highest_price"].value == ["Osrednjeslovenska"]
    assert by_id["hard_nodata_year_2026"].evidence == 0
    assert by_id["hard_not_found_zagreb"].evidence == 0


def test_hard_traps_lead_to_a_different_answer(conn: sqlite3.Connection) -> None:
    """Each trap must change the answer by more than the tolerance, or the case
    could not tell the right method from the wrong one."""
    kamnik = next(c for c in HARD if c.id == "hard_period_kamnik_2022_2023")
    mean_of_years = conn.execute(
        "SELECT AVG(avg_price_per_m2) FROM v_municipality_year "
        "WHERE municipality = 'Kamnik' AND sale_year IN (2022, 2023)"
    ).fetchone()[0]
    assert abs(mean_of_years - expected_answer(kamnik, conn).value) > kamnik.abs_tol  # type: ignore[operator]

    mean_of_municipalities = conn.execute(
        "SELECT region FROM v_municipality_summary WHERE n_transactions > 0 "
        "GROUP BY region ORDER BY AVG(avg_price_per_m2) DESC LIMIT 1"
    ).fetchone()[0]
    assert mean_of_municipalities == "Obalno-kraška"

    strictly_more_than_15 = conn.execute(
        "WITH y AS (SELECT municipality_id, sale_year, n_transactions AS n, avg_price_per_m2 AS p "
        "FROM v_municipality_year WHERE sale_year IN (2021, 2025)) "
        "SELECT m.name FROM y AS a JOIN y AS b ON b.municipality_id = a.municipality_id AND b.sale_year = 2025 "
        "JOIN municipalities AS m ON m.municipality_id = a.municipality_id "
        "JOIN regions AS r ON r.region_id = m.region_id "
        "WHERE a.sale_year = 2021 AND r.name = 'Savinjska' AND a.n > 15 AND b.n > 15 "
        "ORDER BY b.p / a.p DESC LIMIT 1"
    ).fetchone()[0]
    assert strictly_more_than_15 == "Laško"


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
    for case in ALL_CASES:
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
    assert [c.id for c in select_cases(ALL_CASES, "hard_inflected_ptuj")] == ["hard_inflected_ptuj"]
