"""Tests for the database build and the validation checks.

The database is built once per test session from the real source files
into a temporary directory, so the tests never touch data/obcine.db.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from obcina_agent import build_db, validate_db
from obcina_agent.build_db import BuildError, display_name, normalize_name, point_in_polygon


@pytest.fixture(scope="session")
def db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("db") / "obcine.db"
    build_db.build(path)
    return path


@pytest.fixture()
def conn(db_path: Path):
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    yield connection
    connection.close()


# --- pure functions --------------------------------------------------------

def test_normalize_name() -> None:
    assert normalize_name("  Cerklje  Na gorenjskem ") == "CERKLJE NA GORENJSKEM"
    assert normalize_name("Črna na Koroškem") == "ČRNA NA KOROŠKEM"


def test_display_name() -> None:
    assert display_name("CERKLJE NA GORENJSKEM") == "Cerklje na Gorenjskem"
    assert display_name("ZAGORJE OB SAVI") == "Zagorje ob Savi"
    assert display_name("DOBROVA-POLHOV GRADEC") == "Dobrova-Polhov Gradec"
    assert display_name("V TEST") == "V Test"  # a first word is never lower-cased


def test_point_in_polygon_with_hole() -> None:
    outer = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    hole = [(4.0, 4.0), (6.0, 4.0), (6.0, 6.0), (4.0, 6.0)]
    polygon = [outer, hole]
    assert point_in_polygon(1.0, 1.0, polygon)
    assert not point_in_polygon(5.0, 5.0, polygon)   # inside the hole
    assert not point_in_polygon(11.0, 5.0, polygon)  # outside


# --- the built database ----------------------------------------------------

def test_table_counts(conn: sqlite3.Connection) -> None:
    def count(table: str) -> int:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    assert count("regions") == 12
    assert count("municipalities") == 196
    assert count("municipality_aliases") == 3
    assert count("transactions") == 25_480
    assert count("salaries") == 196
    assert count("accessibility") == 196


def test_load_log_adds_up(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT source, rows_read, rows_loaded, rows_rejected FROM load_log").fetchall()
    assert all(read == loaded + rejected for _, read, loaded, rejected in rows)
    tx = next(r for r in rows if r[0].endswith("transactions.json"))
    assert tx[1:] == (25_488, 25_480, 8)


def test_aliases_resolve_to_full_names(conn: sqlite3.Connection) -> None:
    rows = dict(
        conn.execute(
            "SELECT a.alias_key, m.name FROM municipality_aliases a "
            "JOIN municipalities m ON m.municipality_id = a.municipality_id"
        ).fetchall()
    )
    assert rows["SV. TROJICA V SLOV. GORICAH"] == "Sveta Trojica v Slovenskih Goricah"
    assert rows["SVETI ANDRAŽ V SLOV. GORICAH"] == "Sveti Andraž v Slovenskih Goricah"


def test_two_municipalities_named_sveti_jurij(conn: sqlite3.Connection) -> None:
    names = [r[0] for r in conn.execute(
        "SELECT name FROM municipalities WHERE name_key LIKE 'SVETI JURIJ%' ORDER BY name"
    )]
    assert names == ["Sveti Jurij ob Ščavnici", "Sveti Jurij v Slovenskih Goricah"]


@pytest.mark.parametrize(
    ("municipality", "region"),
    [
        ("Ljubljana", "Osrednjeslovenska"),
        ("Maribor", "Podravska"),
        ("Koper", "Obalno-kraška"),
        ("Trbovlje", "Zasavska"),
        ("Novo Mesto", "Jugovzhodna Slovenija"),
    ],
)
def test_known_regions(conn: sqlite3.Connection, municipality: str, region: str) -> None:
    row = conn.execute(
        "SELECT r.name FROM municipalities m JOIN regions r ON r.region_id = m.region_id "
        "WHERE m.name = ?",
        (municipality,),
    ).fetchone()
    assert row == (region,)


def test_summary_view_matches_raw_sql(conn: sqlite3.Connection) -> None:
    n, avg = conn.execute(
        "SELECT COUNT(*), AVG(t.price_per_m2) FROM transactions t "
        "JOIN municipalities m ON m.municipality_id = t.municipality_id "
        "WHERE m.name = 'Kamnik' AND t.property_type = 'stanovanje' "
        "AND t.sale_year BETWEEN 2021 AND 2025"
    ).fetchone()
    view = conn.execute(
        "SELECT n_transactions, avg_price_per_m2, avg_net_eur, affordability_ratio, reliability "
        "FROM v_municipality_summary WHERE municipality = 'Kamnik'"
    ).fetchone()
    assert view[0] == n
    assert view[1] == pytest.approx(avg, abs=0.01)
    assert view[3] == pytest.approx(avg / view[2], abs=0.01)
    assert view[4] == "high"


def test_summary_view_keeps_every_municipality(conn: sqlite3.Connection) -> None:
    assert conn.execute("SELECT COUNT(*) FROM v_municipality_summary").fetchone()[0] == 196


def test_hard_checks_pass(db_path: Path) -> None:
    failed = [c for c in validate_db.run_checks(db_path) if c.kind == "hard" and not c.passed]
    assert failed == []


# --- failure behaviour -----------------------------------------------------

def test_failed_build_leaves_no_database(tmp_path: Path) -> None:
    """A source that cannot be parsed must not produce a half-built database."""
    broken = tmp_path / "municipalityCoordinates.ts"
    text = build_db.SOURCES["coordinates"].read_text(encoding="utf-8")
    broken.write_text(text.replace('"Ljubljana": [', '"Ljubljana": [oops ', 1), encoding="utf-8")
    sources = {**build_db.SOURCES, "coordinates": broken}
    db_path = tmp_path / "obcine.db"
    with pytest.raises(BuildError):
        build_db.build(db_path, sources)
    assert not db_path.exists()
    assert not db_path.with_name("obcine.db.tmp").exists()


def test_rebuild_replaces_existing_database(tmp_path: Path, db_path: Path) -> None:
    target = tmp_path / "obcine.db"
    shutil.copy(db_path, target)
    build_db.build(target)
    conn = sqlite3.connect(target)
    try:
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 25_480
    finally:
        conn.close()
