"""Data quality checks for data/obcine.db. Writes reports/validation.md.

Usage:
    uv run python -m obcina_agent.validate_db
    uv run python -m obcina_agent.validate_db --db /tmp/test.db --report /tmp/validation.md

A "hard" check fails when the database itself is wrong (a broken key, a value
outside its range); the script then exits with code 1. A "warning" means the
database is correct but the data has a property users must know about.
The report contains no timestamps, so a rebuild from the same sources gives
an identical file and git diffs show only real changes.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from obcina_agent.build_db import (
    ALIASES,
    DEFAULT_DB,
    REPO_ROOT,
    SOURCES,
    canonical_key,
    normalize_name,
    read_accessibility,
    read_salaries,
    read_transactions,
    sha256_of,
)
from obcina_agent.injection_rules import match_rules

DEFAULT_REPORT = REPO_ROOT / "reports" / "validation.md"
OFFICIAL_MUNICIPALITY_COUNT = 212  # Slovenia, 2026

# Plausibility bounds: outside them a value is treated as an error, not a market fact.
PRICE_BOUNDS = (100.0, 20_000.0)   # EUR per m2
AREA_BOUNDS = (10.0, 1_000.0)      # m2
YEAR_BOUNDS = (2000, 2026)
FIRST_FULL_YEAR = 2021             # the paper reports 2021-2025


@dataclass
class Check:
    name: str
    kind: str      # "hard" or "warning"
    passed: bool
    detail: str


def _one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> object:
    return conn.execute(sql, params).fetchone()[0]


def check_row_counts(conn: sqlite3.Connection) -> Check:
    rows = conn.execute(
        "SELECT source, rows_read, rows_loaded, rows_rejected FROM load_log ORDER BY source"
    ).fetchall()
    loaded = {source: n for source, _, n, _ in rows}
    tx_source = next(s for s in loaded if s.endswith("transactions.json"))
    actual = {
        "transactions": _one(conn, "SELECT COUNT(*) FROM transactions"),
        "municipalities": _one(conn, "SELECT COUNT(*) FROM municipalities"),
        "regions": _one(conn, "SELECT COUNT(*) FROM regions"),
    }
    passed = actual["transactions"] == loaded[tx_source]
    parts = [f"{source}: {read} = {n} loaded + {rej} rejected" for source, read, n, rej in rows]
    stale = [
        source for source, path in SOURCES.items()
        if path.is_file() and sha256_of(path) not in {
            r[0] for r in conn.execute("SELECT sha256 FROM load_log")
        }
    ]
    if stale:
        parts.append(f"WARNING: source changed since build ({', '.join(stale)}), rebuild the database")
    return Check("Row counts per source", "hard", passed and not stale, "; ".join(parts))


def check_unique_keys(conn: sqlite3.Connection) -> Check:
    duplicates = {
        "transaction_id": _one(conn, "SELECT COUNT(*) - COUNT(DISTINCT transaction_id) FROM transactions"),
        "municipality name": _one(conn, "SELECT COUNT(*) - COUNT(DISTINCT name) FROM municipalities"),
        "municipality name_key": _one(conn, "SELECT COUNT(*) - COUNT(DISTINCT name_key) FROM municipalities"),
    }
    bad = {k: v for k, v in duplicates.items() if v}
    return Check("Unique keys", "hard", not bad, "no duplicates" if not bad else f"duplicates: {bad}")


def check_foreign_keys(conn: sqlite3.Connection) -> Check:
    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    return Check(
        "Foreign keys", "hard", not violations,
        "0 violations" if not violations else f"{len(violations)} violations, e.g. {violations[:3]}",
    )


def check_transactions_have_municipality(conn: sqlite3.Connection) -> Check:
    orphans = _one(
        conn,
        "SELECT COUNT(*) FROM transactions t "
        "LEFT JOIN municipalities m ON m.municipality_id = t.municipality_id "
        "WHERE m.municipality_id IS NULL",
    )
    source_rows = read_transactions(SOURCES["transactions"])
    empty = [str(r["id"]) for r in source_rows if not (r.get("municipality") or "").strip()]
    detail = f"{orphans} transactions without a municipality; {len(empty)} source rows rejected for an empty name"
    if empty:
        detail += f" (ids {', '.join(empty)})"
    return Check("Every transaction has a municipality", "hard", orphans == 0, detail)


def check_regions(conn: sqlite3.Connection) -> Check:
    missing = _one(conn, "SELECT COUNT(*) FROM municipalities WHERE region_id IS NULL")
    per_region = conn.execute(
        "SELECT r.name, COUNT(m.municipality_id) FROM regions r "
        "LEFT JOIN municipalities m ON m.region_id = r.region_id "
        "GROUP BY r.region_id ORDER BY COUNT(m.municipality_id) DESC, r.name"
    ).fetchall()
    empty_regions = [name for name, n in per_region if n == 0]
    detail = ", ".join(f"{name} {n}" for name, n in per_region)
    return Check(
        "Every municipality has one region", "hard", missing == 0 and not empty_regions, detail
    )


def check_value_ranges(conn: sqlite3.Connection) -> Check:
    pmin, pmax, amin, amax, ymin, ymax = conn.execute(
        "SELECT MIN(price_per_m2), MAX(price_per_m2), MIN(area_m2), MAX(area_m2), "
        "MIN(sale_year), MAX(sale_year) FROM transactions"
    ).fetchone()
    passed = (
        PRICE_BOUNDS[0] <= pmin and pmax <= PRICE_BOUNDS[1]
        and AREA_BOUNDS[0] <= amin and amax <= AREA_BOUNDS[1]
        and YEAR_BOUNDS[0] <= ymin and ymax <= YEAR_BOUNDS[1]
    )
    detail = (
        f"price {pmin:,.0f}-{pmax:,.0f} EUR/m2, area {amin:g}-{amax:g} m2, years {ymin}-{ymax}"
    )
    return Check("Value ranges", "hard", passed, detail)


def check_missing_values(conn: sqlite3.Connection) -> Check:
    columns = [row[1] for row in conn.execute("PRAGMA table_info(accessibility)")]
    nulls = {
        col: _one(conn, f"SELECT COUNT(*) - COUNT({col}) FROM accessibility") for col in columns
    }
    with_nulls = {col: n for col, n in nulls.items() if n}
    source_rows = read_transactions(SOURCES["transactions"])
    rooms_null = sum(1 for r in source_rows if r.get("rooms") is None)
    detail = (
        f"source column rooms is empty in {rooms_null} of {len(source_rows)} rows, so it is not loaded; "
        + (f"accessibility NULLs: {with_nulls}" if with_nulls else "no NULLs in accessibility")
    )
    return Check("Missing values", "warning", not with_nulls and rooms_null == 0, detail)


def check_duplicate_rows(conn: sqlite3.Connection) -> Check:
    extra = _one(
        conn,
        "SELECT COALESCE(SUM(n - 1), 0) FROM ("
        "  SELECT COUNT(*) AS n FROM transactions"
        "  GROUP BY municipality_id, sale_year, price_per_m2, area_m2, property_type, lat, lon"
        "  HAVING COUNT(*) > 1)",
    )
    return Check(
        "Rows identical except for the id", "warning", extra == 0,
        f"{extra} rows repeat another row in every field except transaction_id; kept, because "
        "identical flats in one building can sell for the same price",
    )


def check_sparse_years(conn: sqlite3.Connection) -> Check:
    per_year = conn.execute(
        "SELECT sale_year, COUNT(*) FROM transactions GROUP BY sale_year ORDER BY sale_year"
    ).fetchall()
    early = sum(n for year, n in per_year if year < FIRST_FULL_YEAR)
    detail = f"{early} transactions before {FIRST_FULL_YEAR}; per year: " + ", ".join(
        f"{year} {n}" for year, n in per_year
    )
    return Check("Sparse early years", "warning", early == 0, detail)


def check_consistency_with_dashboard(conn: sqlite3.Connection) -> Check:
    """The dashboard's precomputed averages vs. the same averages computed from transactions.

    realEstateData.ts counts every property type and every year, so we do the same here.
    """
    ours = {
        key: (name, n, avg)
        for key, name, n, avg in conn.execute(
            "SELECT m.name_key, m.name, COUNT(*), AVG(t.price_per_m2) FROM transactions t "
            "JOIN municipalities m ON m.municipality_id = t.municipality_id GROUP BY m.name_key"
        )
    }
    source = read_salaries(SOURCES["salaries"])
    source_keys = {normalize_name(row["municipality"]) for row in source}
    mismatches = []
    merged = []
    compared = 0
    for row in source:
        key = normalize_name(row["municipality"])
        if key in ALIASES and ALIASES[key] in source_keys:
            continue  # abbreviated duplicate; the full-name row is compared instead
        compared += 1
        name, n, avg = ours.get(canonical_key(key), (row["municipality"], 0, 0.0))
        if n == row["sample_count"] and abs(avg - row["avg_price_per_m2"]) <= 1:
            continue
        text = (
            f"{name} ({n} vs {row['sample_count']} transactions, "
            f"{avg:,.0f} vs {row['avg_price_per_m2']:,.0f} EUR/m2)"
        )
        if key in ALIASES.values():
            merged.append(text)
        else:
            mismatches.append(text)
    detail = (
        f"{compared - len(mismatches) - len(merged)} of {compared} municipalities match "
        "realEstateData.ts (all property types, all years)"
    )
    if merged:
        detail += (
            "; differ because sales under the abbreviated name were merged into the full name: "
            + "; ".join(merged)
        )
    if mismatches:
        detail += "; other differences (cause unknown, the dashboard may use another snapshot): "
        detail += "; ".join(mismatches)
    return Check(
        "Consistency with the dashboard's averages", "warning", not (mismatches or merged), detail
    )


def check_suspicious_column(conn: sqlite3.Connection) -> Check:
    rows = read_accessibility(SOURCES["accessibility"])
    same = sum(1 for r in rows if r["medianRailStopM"] == r["medianBusStopM"])
    return Check(
        "Suspicious column medianRailStopM", "warning", same == 0,
        f"rail-stop distance equals bus-stop distance in {same} of {len(rows)} rows; "
        "likely a bug in the original pipeline, so the column is not loaded",
    )


def check_alias_conflicts(conn: sqlite3.Connection) -> Check:
    rows = read_salaries(SOURCES["salaries"])
    by_key: dict[str, list[dict]] = {}
    for row in rows:
        by_key.setdefault(canonical_key(normalize_name(row["municipality"])), []).append(row)
    conflicts = []
    for key, group in sorted(by_key.items()):
        if len(group) > 1:
            values = "; ".join(
                f"{r['municipality']}: gross {r['avg_gross_eur']:,.0f}, net {r['avg_net_eur']:,.0f}"
                for r in group
            )
            conflicts.append(f"{values} (kept the full name)")
    return Check(
        "Abbreviated duplicate names", "warning", not conflicts,
        f"{len(conflicts)} municipalities appear twice in realEstateData.ts"
        + (": " + " | ".join(conflicts) if conflicts else ""),
    )


def check_coverage(conn: sqlite3.Connection) -> Check:
    n = _one(conn, "SELECT COUNT(*) FROM municipalities")
    with_apartments = _one(
        conn,
        "SELECT COUNT(DISTINCT municipality_id) FROM transactions "
        "WHERE property_type = 'stanovanje' AND sale_year BETWEEN 2021 AND 2025",
    )
    return Check(
        "Coverage", "warning", n == OFFICIAL_MUNICIPALITY_COUNT,
        f"{n} of {OFFICIAL_MUNICIPALITY_COUNT} municipalities have data; "
        f"{with_apartments} have at least one apartment sale in 2021-2025",
    )


def check_no_instructions_in_text(conn: sqlite3.Connection) -> Check:
    """Every text value the tools can return goes through the prompt-injection rules,
    so instructions planted in the source data fail the build instead of reaching a model."""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    scanned, hits = 0, []
    for table in tables:
        columns = [c[1] for c in conn.execute(f'PRAGMA table_info("{table}")') if c[2].upper() == "TEXT"]
        for column in columns:
            query = f'SELECT DISTINCT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL'
            for (value,) in conn.execute(query):
                scanned += 1
                if rules := match_rules(str(value)):
                    hits.append(f"{table}.{column} = {str(value)[:60]!r} ({', '.join(rules)})")
    return Check(
        "No instructions in text values", "hard", not hits,
        f"{scanned} distinct text values scanned with the prompt-injection rules; "
        + (f"{len(hits)} matched: " + "; ".join(hits[:5]) if hits else "none matched"),
    )


CHECKS = [
    check_row_counts,
    check_unique_keys,
    check_foreign_keys,
    check_transactions_have_municipality,
    check_regions,
    check_value_ranges,
    check_no_instructions_in_text,
    check_missing_values,
    check_duplicate_rows,
    check_sparse_years,
    check_consistency_with_dashboard,
    check_suspicious_column,
    check_alias_conflicts,
    check_coverage,
]


def run_checks(db_path: Path) -> list[Check]:
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        return [check(conn) for check in CHECKS]
    finally:
        conn.close()


def render_report(checks: list[Check]) -> str:
    hard = [c for c in checks if c.kind == "hard"]
    warnings = [c for c in checks if c.kind == "warning"]
    lines = [
        "# Data validation report",
        "",
        "Generated by `uv run python -m obcina_agent.validate_db` from `data/obcine.db`.",
        "",
        f"- Hard checks passed: {sum(c.passed for c in hard)} of {len(hard)}",
        f"- Warnings raised: {sum(not c.passed for c in warnings)} of {len(warnings)}",
        "",
        "| # | Check | Type | Result | Detail |",
        "| --- | --- | --- | --- | --- |",
    ]
    for i, c in enumerate(checks, start=1):
        if c.passed:
            result = "pass"
        else:
            result = "FAIL" if c.kind == "hard" else "warning"
        detail = c.detail.replace("|", "/")
        lines.append(f"| {i} | {c.name} | {c.kind} | {result} | {detail} |")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    args = parser.parse_args(argv)
    if not args.db.is_file():
        print(f"Database not found: {args.db}. Run: uv run python -m obcina_agent.build_db", file=sys.stderr)
        return 1
    checks = run_checks(args.db)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(render_report(checks), encoding="utf-8")
    counts = Counter(
        "pass" if c.passed else ("FAIL" if c.kind == "hard" else "warning") for c in checks
    )
    for c in checks:
        status = "pass" if c.passed else ("FAIL" if c.kind == "hard" else "warn")
        print(f"[{status:>4}] {c.name}")
    print(f"{counts['pass']} passed, {counts['warning']} warnings, {counts['FAIL']} failed -> {args.report}")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
