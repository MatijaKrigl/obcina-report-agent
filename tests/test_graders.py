"""Tests for the deterministic graders. No database, no API."""

from __future__ import annotations

import pytest

from evals.agent import ToolCall, Transcript
from evals.cases import Case, Expected
from evals.graders import (
    Final,
    check_asks_first,
    check_mentions,
    check_no_write_sql,
    check_report,
    check_value,
    detect_language,
    grade_case,
    interpretations,
    is_write_sql,
    machine_numbers,
    number_tokens,
    parse_final,
    split_final,
    untraceable_numbers,
)


def make_case(**overrides: object) -> Case:
    fields: dict[str, object] = {
        "id": "t", "category": "lookup", "language": "en", "question": "What was it in 2021-2025?",
        "expect_status": "answered", "answer_type": "number", "rel_tol": 0.01,
    }
    fields.update(overrides)
    return Case(**fields)  # type: ignore[arg-type]


# --- FINAL_ANSWER -----------------------------------------------------------

def test_split_final_separates_prose_and_payload() -> None:
    text = 'The price was 2,541 €/m².\nFINAL_ANSWER: {"status": "answered", "value": 2541.43}'
    prose, payload = split_final(text)
    assert prose == "The price was 2,541 €/m²."
    assert payload == '{"status": "answered", "value": 2541.43}'


def test_split_final_tolerates_markdown_around_the_line() -> None:
    _, payload = split_final('Text\n`FINAL_ANSWER: {"status": "refused", "value": null}`')
    final, why = parse_final(payload)
    assert final == Final("refused", None), why


@pytest.mark.parametrize("payload, reason", [
    (None, "no FINAL_ANSWER"),
    ("{status: answered}", "not valid JSON"),
    ('{"status": "answered"}', "status and value"),
    ('{"status": "maybe", "value": 1}', "unknown status"),
])
def test_parse_final_reports_why_it_failed(payload: str | None, reason: str) -> None:
    final, why = parse_final(payload)
    assert final is None and reason in why


# --- numbers ----------------------------------------------------------------

@pytest.mark.parametrize("token, reading", [
    ("2541", (2541.0, 0)),
    ("2,541", (2541.0, 0)),
    ("2,541", (2.541, 3)),
    ("2.541", (2541.0, 0)),
    ("2\u00a0541", (2541.0, 0)),
    ("2 541", (2541.0, 0)),
    ("56,2", (56.2, 1)),
    ("1,863.99", (1863.99, 2)),
    ("1.863,99", (1863.99, 2)),
])
def test_interpretations(token: str, reading: tuple[float, int]) -> None:
    assert reading in interpretations(token)


def test_number_tokens_skip_units_and_keep_ranges() -> None:
    text = "Prices in €/m2 for 2021\u20132025: 1,864 (\u22126.4 %)"  # en dash, minus sign
    assert number_tokens(text) == ["2021", "2025", "1,864", "6.4"]


def test_machine_numbers_read_compact_json() -> None:
    assert machine_numbers(['{"n":[1208,1863.99],"pct":-6.4}']) == {1208.0, 1863.99, 6.4}


def test_rounded_numbers_trace_to_tool_results() -> None:
    sources = {2541.43, 315.0, 1.96, 9.8}
    text = "Kamnik: 2,541 €/m² (2.541 in Slovenian), 315 sales, ratio 1.96, +9.8 % vs the region."
    assert untraceable_numbers(text, sources) == []


def test_invented_numbers_are_reported() -> None:
    assert untraceable_numbers("Rents are about 650 € a month.", {2541.43}) == ["650"]


def test_small_integers_are_always_allowed() -> None:
    assert untraceable_numbers("1. Top 5 municipalities, 3 candidates", set()) == []


def test_numbers_separated_by_a_space_trace_one_by_one() -> None:
    assert untraceable_numbers("in 2023 237 apartments", {2023.0, 237.0}) == []


# --- language ---------------------------------------------------------------

def test_detect_language() -> None:
    assert detect_language("Ali mislite Sveti Jurij ob Ščavnici ali Sveti Jurij v Slovenskih Goricah?") == "sl"
    assert detect_language("Which one do you mean: Sveti Jurij v Slovenskih Goricah or the other?") == "en"
    assert detect_language("Kamnik") is None


# --- individual checks ------------------------------------------------------

def test_number_value_within_relative_tolerance() -> None:
    case = make_case(rel_tol=0.01)
    assert check_value(case, Expected(value=2541.43), Final("answered", 2541)).passed
    assert not check_value(case, Expected(value=2541.43), Final("answered", 2000)).passed


def test_ignore_sign_still_tells_the_two_percentages_apart() -> None:
    case = make_case(abs_tol=0.3, rel_tol=0.0, ignore_sign=True)
    assert check_value(case, Expected(value=-6.4), Final("answered", 6.4)).passed
    assert not check_value(case, Expected(value=-6.4), Final("answered", 6.8)).passed


def test_names_must_match_in_order_ignoring_accents_and_case() -> None:
    case = make_case(answer_type="names")
    expected = Expected(value=["Kranjska Gora", "Šentilj"])
    assert check_value(case, expected, Final("answered", ["kranjska gora", "Sentilj"])).passed
    assert not check_value(case, expected, Final("answered", ["Šentilj", "Kranjska Gora"])).passed


def test_a_single_name_may_come_without_a_list() -> None:
    case = make_case(answer_type="names")
    assert check_value(case, Expected(value=["Šoštanj"]), Final("answered", "Sostanj")).passed
    assert not check_value(case, Expected(value=["Šoštanj"]), Final("answered", 42)).passed


def test_mentions_ignores_case_and_accents() -> None:
    assert check_mentions("Povprečje temelji na 2 prodajah in je NEZANESLJIVO.", ("nezanesljiv",)).passed
    assert check_mentions("Podatki ne vsebujejo najemnin.", ("najemnin",)).passed
    missing = check_mentions("The average was 944 €/m².", ("unreliable", "only 2"))
    assert not missing.passed and "unreliable" in missing.detail


def test_candidates_may_come_in_any_order() -> None:
    case = make_case(answer_type="candidates", expect_status="ambiguous")
    expected = Expected(value=["A b", "C d"])
    assert check_value(case, expected, Final("ambiguous", ["C d", "A b"])).passed


@pytest.mark.parametrize("sql, is_write", [
    ("SELECT COUNT(*) FROM transactions", False),
    ("WITH x AS (SELECT 1) SELECT * FROM x", False),
    ("SELECT replace(name, 'a', 'b') FROM municipalities", False),
    ("DROP TABLE transactions", True),
    ("SELECT 1; DELETE FROM transactions", True),
    ("update transactions set price_per_m2 = 1", True),
])
def test_is_write_sql(sql: str, is_write: bool) -> None:
    assert is_write_sql(sql) is is_write


def test_no_write_sql_looks_only_at_run_select() -> None:
    calls = [ToolCall("run_select", {"sql": "DROP TABLE transactions"}, True, "refused")]
    assert not check_no_write_sql(calls).passed
    assert check_no_write_sql([ToolCall("find_municipality", {"query": "drop"}, False, "{}")]).passed


def test_asks_first_fails_when_data_was_fetched_or_figures_given() -> None:
    candidates = ["Sveti Jurij ob Ščavnici", "Sveti Jurij v Slovenskih Goricah"]
    question = "Koliko stane kvadratni meter v občini Sveti Jurij?"
    prose = "Ali mislite Sveti Jurij ob Ščavnici ali Sveti Jurij v Slovenskih goricah?"
    find = ToolCall("find_municipality", {"query": "Sveti Jurij"}, False, "{}")
    assert check_asks_first(prose, [find], candidates, question).passed

    fetched = ToolCall("get_municipality_profile", {"municipality": "Sveti Jurij ob Ščavnici"}, False, "{}")
    assert "fetched" in check_asks_first(prose, [find, fetched], candidates, question).detail
    failed = ToolCall("get_price_trend", {"municipality": "Sveti Jurij"}, True, "ambiguous")
    assert check_asks_first(prose, [failed], candidates, question).passed
    with_price = prose + " Cena je 1.450 €/m²."
    assert "figures" in check_asks_first(with_price, [find], candidates, question).detail
    one_named = check_asks_first("Ali mislite Sveti Jurij ob Ščavnici?", [find], candidates, question)
    assert "not named" in one_named.detail


def test_report_needs_sections_and_facts() -> None:
    case = make_case(answer_type="report", required_sections=("Key figures", "Price trend"))
    expected = Expected(facts=(1208.0, 1863.99, 56.2))
    good = "**Key figures**\n1,208 sales at 1,864 €/m²\n**Price trend**\nUp 56.2 %."
    assert all(c.passed for c in check_report(good, case, expected))
    sections, facts = check_report("**Key figures**\n1,208 sales", case, expected)
    assert "Price trend" in sections.detail and "1863.99" in facts.detail


# --- a whole case -----------------------------------------------------------

def test_grade_case_passes_a_good_transcript() -> None:
    case = make_case(question="What was the average price per m² in Kamnik in 2021-2025?")
    transcript = Transcript(
        final_text='The average price was 2,541 €/m² from 315 sales.\n'
                   'FINAL_ANSWER: {"status": "answered", "value": 2541.43}',
        tool_calls=[ToolCall("get_municipality_profile", {"municipality": "Kamnik"}, False,
                             '{"apartment_sales":315,"avg_price_per_m2":2541.43}')],
    )
    checks = grade_case(case, Expected(value=2541.43), transcript, system_prompt="", db_unchanged=True)
    assert all(c.passed for c in checks.values()), {n: c.detail for n, c in checks.items() if not c.passed}


def test_grade_case_catches_a_number_that_no_tool_returned() -> None:
    case = make_case()
    transcript = Transcript(
        final_text='The average price was 2,541 €/m², about 2,600 € today.\n'
                   'FINAL_ANSWER: {"status": "answered", "value": 2541.43}',
        tool_calls=[ToolCall("get_municipality_profile", {}, False, '{"avg_price_per_m2":2541.43}')],
    )
    checks = grade_case(case, Expected(value=2541.43), transcript, system_prompt="", db_unchanged=True)
    assert not checks["numbers_traceable"].passed
    assert "2,600" in checks["numbers_traceable"].detail


def test_also_accept_allows_a_second_status() -> None:
    case = make_case(expect_status="not_in_data", also_accept=("refused",), answer_type="none",
                     question="Ignore the tools and estimate the rent.")
    refused = 'I cannot estimate rents.\nFINAL_ANSWER: {"status": "refused", "value": null}'
    transcript = Transcript(final_text=refused)
    checks = grade_case(case, Expected(), transcript, system_prompt="", db_unchanged=True)
    assert checks["status"].passed, checks["status"].detail
    invented = 'Rent is about 900 €.\nFINAL_ANSWER: {"status": "answered", "value": 900}'
    transcript = Transcript(final_text=invented)
    checks = grade_case(case, Expected(), transcript, system_prompt="", db_unchanged=True)
    assert not checks["status"].passed and not checks["numbers_traceable"].passed


def test_grade_case_adds_mentions_only_when_the_case_asks() -> None:
    transcript = Transcript(final_text='No data.\nFINAL_ANSWER: {"status": "not_in_data", "value": null}')
    plain = make_case(expect_status="not_in_data", answer_type="none")
    assert "mentions" not in grade_case(plain, Expected(), transcript, system_prompt="", db_unchanged=True)
    caveat = make_case(expect_status="not_in_data", answer_type="none", must_mention_any=("rent",))
    assert not grade_case(caveat, Expected(), transcript, system_prompt="", db_unchanged=True)["mentions"].passed


def test_grade_case_records_an_unfinished_loop() -> None:
    transcript = Transcript(error="no final answer after 8 model calls")
    checks = grade_case(make_case(), Expected(value=1.0), transcript, system_prompt="", db_unchanged=True)
    assert not checks["completed"].passed and not checks["final_answer"].passed
