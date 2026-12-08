"""Tests for obcina_agent.db: name resolution, the query functions and the
layers that keep run_select read-only. Expected values are recomputed with
plain SQL, so a test fails if a tool and the data disagree."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from obcina_agent import db
from obcina_agent.db import QueryError


@pytest.fixture()
def ro(db_path: Path) -> Iterator[sqlite3.Connection]:
    """A connection opened exactly the way the MCP server opens it."""
    with db.connect(db_path) as connection:
        yield connection


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- names -----------------------------------------------------------------

def test_fold_ignores_case_accents_dots_and_hyphens() -> None:
    assert db.fold("Škofja  loka") == "SKOFJA LOKA"
    assert db.fold("Hoče - Slivnica") == "HOCE SLIVNICA"
    assert db.fold("Sv. Trojica") == "SV TROJICA"


@pytest.mark.parametrize(
    ("query", "name", "match_type"),
    [
        ("Kamnik", "Kamnik", "exact"),
        ("skofja loka", "Škofja Loka", "exact"),
        ("Novo mesto", "Novo Mesto", "exact"),
        ("Sv. Trojica v Slov. goricah", "Sveta Trojica v Slovenskih Goricah", "alias"),
        ("Kranjska", "Kranjska Gora", "partial"),
    ],
)
def test_find_single_match(ro: sqlite3.Connection, query: str, name: str, match_type: str) -> None:
    found = db.find_municipalities(ro, query)
    assert found.status == "unique" and found.total_matches == 1
    assert (found.matches[0].name, found.matches[0].match_type) == (name, match_type)


def test_find_ambiguous_name_lists_both(ro: sqlite3.Connection) -> None:
    found = db.find_municipalities(ro, "Sveti Jurij")
    assert found.status == "ambiguous"
    assert [m.name for m in found.matches] == ["Sveti Jurij ob Ščavnici", "Sveti Jurij v Slovenskih Goricah"]
    assert found.note and "wait for the answer" in found.note


def test_find_caps_matches_at_ten(ro: sqlite3.Connection) -> None:
    found = db.find_municipalities(ro, "a")
    assert found.total_matches > db.MAX_MATCHES
    assert len(found.matches) == db.MAX_MATCHES


def test_find_unknown_name_returns_no_matches(ro: sqlite3.Connection) -> None:
    found = db.find_municipalities(ro, "Atlantis")
    assert found.status == "not_found"
    assert found.matches == [] and found.total_matches == 0


def test_resolve_errors_name_the_candidates(ro: sqlite3.Connection) -> None:
    with pytest.raises(QueryError, match="Sveti Jurij ob Ščavnici, Sveti Jurij v Slovenskih Goricah"):
        db.resolve_municipality(ro, "Sveti Jurij")
    with pytest.raises(QueryError, match="No municipality matches"):
        db.resolve_municipality(ro, "Atlantis")


def test_resolve_region(ro: sqlite3.Connection) -> None:
    assert db.resolve_region(ro, "obalno kraska") == "Obalno-kraška"
    assert db.resolve_region(ro, "Jugovzhodna") == "Jugovzhodna Slovenija"
    with pytest.raises(QueryError, match="Regions: "):
        db.resolve_region(ro, "Dalmacija")


# --- profile, trend, comparison, ranking -----------------------------------

def test_profile_matches_summary_view(ro: sqlite3.Connection) -> None:
    profile = db.municipality_profile(ro, "Kamnik")
    n, price, ratio, rel = ro.execute(
        "SELECT n_transactions, avg_price_per_m2, affordability_ratio, reliability "
        "FROM v_municipality_summary WHERE municipality = 'Kamnik'"
    ).fetchone()
    assert (profile.apartment_sales, profile.avg_price_per_m2) == (n, price)
    assert (profile.affordability_ratio, profile.reliability) == (ratio, rel)
    assert profile.region == "Osrednjeslovenska"
    assert profile.accessibility is not None
    assert profile.accessibility.median_distance_m["grocery"] is not None


def test_region_context_matches_ranking_and_sql(ro: sqlite3.Connection) -> None:
    context = db.municipality_profile(ro, "Celje").region_context
    assert context is not None and context.region == "Savinjska"
    ranking = db.rank_municipalities(ro, "avg_price_per_m2", "desc", limit=20,
                                     min_apartment_sales=db.REGION_RANK_MIN_SALES, region="Savinjska")
    position = next(r.rank for r in ranking.rows if r.municipality == "Celje")
    assert context.price_rank_in_region == position
    assert context.ranked_municipalities == ranking.eligible_municipalities
    n, avg = ro.execute(
        "SELECT COUNT(*), AVG(t.price_per_m2) FROM transactions t "
        "JOIN municipalities m USING (municipality_id) JOIN regions r USING (region_id) "
        "WHERE r.name = 'Savinjska' AND t.property_type = 'stanovanje' AND t.sale_year BETWEEN 2021 AND 2025"
    ).fetchone()
    assert context.region_apartment_sales == n
    assert context.region_avg_price_per_m2 == round(avg, 2)


def test_region_context_without_enough_sales(ro: sqlite3.Connection) -> None:
    context = db.municipality_profile(ro, "Mirna Peč").region_context
    assert context is not None
    assert context.price_rank_in_region is None and context.price_vs_region_pct is None
    assert context.ranked_municipalities > 0


def test_profile_with_custom_years(ro: sqlite3.Connection) -> None:
    profile = db.municipality_profile(ro, "Kamnik", 2023, 2023)
    expected = ro.execute(
        "SELECT COUNT(*) FROM transactions t JOIN municipalities m USING (municipality_id) "
        "WHERE m.name = 'Kamnik' AND t.property_type = 'stanovanje' AND t.sale_year = 2023"
    ).fetchone()[0]
    assert profile.apartment_sales == expected


def test_profile_without_sales_says_so(ro: sqlite3.Connection) -> None:
    profile = db.municipality_profile(ro, "Mirna Peč")
    assert profile.apartment_sales == 0
    assert profile.avg_price_per_m2 is None and profile.affordability_ratio is None
    assert profile.reliability == "low"
    assert any("No apartment sales" in note for note in profile.notes)


def test_profile_rejects_reversed_years(ro: sqlite3.Connection) -> None:
    with pytest.raises(QueryError, match="after"):
        db.municipality_profile(ro, "Kamnik", 2025, 2021)


def test_price_trend(ro: sqlite3.Connection) -> None:
    trend = db.price_trend(ro, "Kamnik")
    assert [y.year for y in trend.years] == [2021, 2022, 2023, 2024, 2025]
    first, last = trend.years[0].avg_price_per_m2, trend.years[-1].avg_price_per_m2
    assert trend.change_pct == round((last / first - 1) * 100, 1)


def test_compare_gives_both_directions(ro: sqlite3.Connection) -> None:
    result = db.compare_municipalities(ro, ["Ljubljana", "Maribor"])
    diff = {(d.municipality, d.compared_to): d.price_difference_pct for d in result.price_differences}
    lj, mb = (row.avg_price_per_m2 for row in result.municipalities)
    assert diff[("Ljubljana", "Maribor")] == round((lj / mb - 1) * 100, 1)
    assert diff[("Maribor", "Ljubljana")] == round((mb / lj - 1) * 100, 1)


@pytest.mark.parametrize("names", [["Kamnik"], ["Kamnik", "kamnik"], ["A", "B", "C", "D", "E", "F"]])
def test_compare_rejects_bad_lists(ro: sqlite3.Connection, names: list[str]) -> None:
    with pytest.raises(QueryError):
        db.compare_municipalities(ro, names)


def test_rank_matches_plain_sql(ro: sqlite3.Connection) -> None:
    ranking = db.rank_municipalities(ro, "avg_price_per_m2", "desc", limit=5)
    expected = [
        row[0]
        for row in ro.execute(
            "SELECT municipality FROM v_municipality_summary WHERE n_transactions >= 15 "
            "ORDER BY avg_price_per_m2 DESC LIMIT 5"
        )
    ]
    assert [r.municipality for r in ranking.rows] == expected
    assert [r.rank for r in ranking.rows] == [1, 2, 3, 4, 5]


def test_rank_within_region(ro: sqlite3.Connection) -> None:
    ranking = db.rank_municipalities(ro, "affordability_ratio", "asc", limit=20, region="Zasavska")
    assert {r.region for r in ranking.rows} == {"Zasavska"}
    values = [r.value for r in ranking.rows]
    assert values == sorted(values)


def test_rank_rejects_unknown_metric(ro: sqlite3.Connection) -> None:
    with pytest.raises(QueryError, match="Unknown metric"):
        db.rank_municipalities(ro, "price; DROP TABLE transactions")  # type: ignore[arg-type]


def test_describe_data_lists_every_table(ro: sqlite3.Connection) -> None:
    description = db.describe_data(ro)
    rows = {t.name: t.rows for t in description.tables}
    assert rows["transactions"] == 25480
    assert rows["municipalities"] == 196
    assert {"v_municipality_year", "v_municipality_summary"} <= rows.keys()


# --- run_select: what is allowed --------------------------------------------

def test_select_returns_columns_and_rows(ro: sqlite3.Connection) -> None:
    result = db.run_select(ro, "SELECT name FROM regions ORDER BY name")
    assert result.columns == ["name"]
    assert result.row_count == 12 and not result.truncated


def test_select_with_cte_window_and_view(ro: sqlite3.Connection) -> None:
    sql = (
        "WITH ranked AS (SELECT municipality, region, "
        "RANK() OVER (PARTITION BY region ORDER BY avg_price_per_m2 DESC) AS r "
        "FROM v_municipality_summary WHERE n_transactions >= 15) "
        "SELECT region, municipality FROM ranked WHERE r = 1 ORDER BY region"
    )
    assert db.run_select(ro, sql).row_count == 12


def test_select_marks_truncated_results(ro: sqlite3.Connection) -> None:
    result = db.run_select(ro, "SELECT transaction_id FROM transactions", max_rows=5)
    assert result.row_count == 5 and result.truncated


# --- run_select: each defence layer -------------------------------------------

@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM transactions",
        "UPDATE transactions SET price_per_m2 = 1000",
        "INSERT INTO regions VALUES (99, 'X', 1)",
        "DROP TABLE transactions",
        "CREATE TABLE x (a)",
        "PRAGMA table_info(transactions)",
        "ATTACH DATABASE 'x.db' AS x",
        "-- comment first\nSELECT 1",
    ],
)
def test_text_check_allows_only_select_or_with(ro: sqlite3.Connection, sql: str) -> None:
    with pytest.raises(QueryError, match="Only a single SELECT"):
        db.run_select(ro, sql)


@pytest.mark.parametrize(
    ("sql", "blocked"),
    [
        ("WITH x AS (SELECT 1) DELETE FROM transactions", "DELETE"),
        ("WITH x AS (SELECT 1) UPDATE regions SET name = 'X'", "UPDATE"),
        ("WITH x AS (SELECT 1) INSERT INTO regions SELECT 99, 'X', 1", "INSERT"),
        ("SELECT * FROM pragma_table_info('transactions')", "PRAGMA"),
        ("SELECT load_extension('evil')", "function load_extension()"),
        ("SELECT zeroblob(1000000000)", "function zeroblob()"),
    ],
)
def test_authorizer_blocks_writes_hidden_behind_select_or_with(
    ro: sqlite3.Connection, sql: str, blocked: str
) -> None:
    with pytest.raises(QueryError, match=re.escape(f"Blocked: {blocked}")):
        db.run_select(ro, sql)


def test_only_one_statement(ro: sqlite3.Connection) -> None:
    with pytest.raises(QueryError, match="one statement"):
        db.run_select(ro, "SELECT 1; DROP TABLE transactions")


def test_slow_query_is_stopped(ro: sqlite3.Connection) -> None:
    cross_join = "SELECT COUNT(*) FROM transactions a, transactions b"
    with pytest.raises(QueryError, match="stopped"):
        db.run_select(ro, cross_join, timeout_s=0.05)


def test_sql_errors_are_short(ro: sqlite3.Connection) -> None:
    with pytest.raises(QueryError, match="no such table: rents") as info:
        db.run_select(ro, "SELECT * FROM rents")
    assert "Traceback" not in str(info.value) and "/" not in str(info.value)


def test_connection_is_read_only_even_without_authorizer(ro: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.OperationalError, match="readonly|query_only"):
        ro.execute("DELETE FROM transactions")


def test_database_file_is_unchanged_after_attacks(db_path: Path) -> None:
    before = sha256(db_path)
    attacks = [
        "DELETE FROM transactions",
        "WITH x AS (SELECT 1) DELETE FROM transactions",
        "SELECT 1; DROP TABLE transactions",
        "ATTACH DATABASE 'x.db' AS x",
    ]
    for sql in attacks:
        with db.connect(db_path) as connection, pytest.raises(QueryError):
            db.run_select(connection, sql)
    assert sha256(db_path) == before


def test_missing_database_gives_build_hint(tmp_path: Path) -> None:
    with pytest.raises(QueryError, match="build_db"), db.connect(tmp_path / "missing.db"):
        pass


def test_db_path_is_relative_to_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(db.DB_PATH_ENV, "data/other.db")
    assert db.db_path() == db.REPO_ROOT / "data" / "other.db"
    monkeypatch.delenv(db.DB_PATH_ENV)
    assert db.db_path() == db.REPO_ROOT / "data" / "obcine.db"
