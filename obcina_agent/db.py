"""Read-only access to data/obcine.db, used by the MCP server and the evals.

This module is plain Python and sqlite3, with no MCP code, so every query can
be tested directly. Anticipated problems (unknown or ambiguous name, unsafe
SQL, missing database) raise QueryError with a short message that is safe to
show to the model: no stack trace and no path on disk.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH_ENV = "OBCINA_DB_PATH"
DEFAULT_DB = "data/obcine.db"

FIRST_RELIABLE_YEAR = 2021
LAST_YEAR = 2025
HIGH_RELIABILITY = 15  # the dashboard's thresholds for "high" and "medium"
MEDIUM_RELIABILITY = 5
MAX_MATCHES = 10

Reliability = Literal["high", "medium", "low"]


class QueryError(Exception):
    """An anticipated problem. The message is shown to the model as is."""


# --------------------------------------------------------------------------
# Connection
# --------------------------------------------------------------------------

def db_path() -> Path:
    """OBCINA_DB_PATH if set, else data/obcine.db. Relative paths start at the repository root,
    because Claude Desktop starts the server from an unknown working directory."""
    path = Path(os.environ.get(DB_PATH_ENV) or DEFAULT_DB).expanduser()
    return path if path.is_absolute() else REPO_ROOT / path


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Open the database read-only. A new connection per tool call keeps calls independent."""
    path = path or db_path()
    if not path.is_file():
        raise QueryError(
            "The database has not been built yet. Run: uv run python -m obcina_agent.build_db"
        )
    # mode=ro: SQLite itself refuses every write. query_only: a second, independent guard.
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        yield conn
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Municipality names
# --------------------------------------------------------------------------

def fold(text: str) -> str:
    """Comparison key that ignores case, accents, dots and hyphens.

    'Škofja  loka' -> 'SKOFJA LOKA', 'Hoče - Slivnica' -> 'HOCE SLIVNICA'.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[.\-–]", " ", without_accents).upper().split())


class MunicipalityMatch(BaseModel):
    municipality_id: int
    name: str
    region: str
    match_type: Literal["exact", "alias", "partial"]


AMBIGUOUS_ADVICE = (
    "Ask the user which municipality they mean and wait for the answer "
    "before fetching data. Do not fetch or present data for every candidate."
)


class FindResult(BaseModel):
    status: Literal["unique", "ambiguous", "not_found"] = Field(
        description="unique: one municipality; ambiguous: several, the user must choose; "
        "not_found: none"
    )
    query: str
    matches: list[MunicipalityMatch]
    total_matches: int
    note: str | None = None


def find_municipalities(conn: sqlite3.Connection, query: str) -> FindResult:
    """Exact name first, then a known abbreviation, then every name that contains the query."""
    wanted = fold(query)
    if not wanted:
        raise QueryError("Give a municipality name to search for.")
    municipalities = conn.execute(
        "SELECT m.municipality_id, m.name, m.name_key, r.name "
        "FROM municipalities AS m JOIN regions AS r ON r.region_id = m.region_id "
        "ORDER BY m.name"
    ).fetchall()
    aliases = conn.execute("SELECT alias_key, municipality_id FROM municipality_aliases").fetchall()
    by_id = {mid: (name, region) for mid, name, _, region in municipalities}

    def match(mid: int, match_type: str) -> MunicipalityMatch:
        name, region = by_id[mid]
        return MunicipalityMatch(municipality_id=mid, name=name, region=region, match_type=match_type)

    for mid, _, key, _ in municipalities:
        if fold(key) == wanted:
            return FindResult(status="unique", query=query, matches=[match(mid, "exact")], total_matches=1)
    for key, mid in aliases:
        if fold(key) == wanted:
            return FindResult(status="unique", query=query, matches=[match(mid, "alias")], total_matches=1)

    partial = {mid for mid, _, key, _ in municipalities if wanted in fold(key)}
    partial |= {mid for key, mid in aliases if wanted in fold(key)}
    matches = sorted((match(mid, "partial") for mid in partial), key=lambda m: m.name)
    if not matches:
        status, note = "not_found", "No municipality matches. Names are Slovenian, e.g. 'Novo mesto'."
    elif len(matches) > 1:
        status, note = "ambiguous", f"The name is ambiguous. {AMBIGUOUS_ADVICE}"
    else:
        status, note = "unique", None
    return FindResult(
        status=status, query=query, matches=matches[:MAX_MATCHES], total_matches=len(matches), note=note
    )


def resolve_municipality(conn: sqlite3.Connection, name: str) -> MunicipalityMatch:
    """Exactly one municipality for a name, or a QueryError that lists the candidates."""
    found = find_municipalities(conn, name)
    if found.total_matches == 0:
        raise QueryError(f"No municipality matches {name!r}. Check the spelling with find_municipality.")
    if found.total_matches > 1:
        names = ", ".join(m.name for m in found.matches)
        more = f" and {found.total_matches - len(found.matches)} more" if found.total_matches > MAX_MATCHES else ""
        raise QueryError(
            f"{name!r} is ambiguous: it matches {found.total_matches} municipalities "
            f"({names}{more}). {AMBIGUOUS_ADVICE}"
        )
    return found.matches[0]


def resolve_region(conn: sqlite3.Connection, region: str) -> str:
    """The official region name for a spelling such as 'obalno kraska'."""
    names = [row[0] for row in conn.execute("SELECT name FROM regions ORDER BY name")]
    wanted = fold(region)
    exact = [n for n in names if fold(n) == wanted]
    partial = [n for n in names if wanted and wanted in fold(n)]
    hits = exact or partial
    if len(hits) != 1:
        raise QueryError(f"Unknown region {region!r}. Regions: {', '.join(names)}.")
    return hits[0]


# --------------------------------------------------------------------------
# Profile, trend, comparison, ranking
# --------------------------------------------------------------------------

def reliability(apartment_sales: int) -> Reliability:
    if apartment_sales >= HIGH_RELIABILITY:
        return "high"
    if apartment_sales >= MEDIUM_RELIABILITY:
        return "medium"
    return "low"


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def _check_years(from_year: int, to_year: int) -> None:
    if from_year > to_year:
        raise QueryError(f"from_year ({from_year}) is after to_year ({to_year}).")


class Accessibility(BaseModel):
    reference_year: int = Field(description="Year of the apartment sales these distances describe")
    sample_count: int = Field(description="Number of sold apartments behind the medians")
    median_distance_m: dict[str, float | None] = Field(
        description="Median distance in metres from a sold apartment to the nearest service"
    )
    share_within_pct: dict[str, float | None] = Field(
        description="Percentage of sold apartments within the given distance of a service"
    )


REGION_RANK_MIN_SALES = MEDIUM_RELIABILITY


class RegionContext(BaseModel):
    region: str
    region_apartment_sales: int = Field(description="Apartment sales in the whole region in the period")
    region_avg_price_per_m2: float | None = Field(
        description="Average price per m2 over all apartment sales in the region. Weighted by "
        "sales, so the largest town dominates it"
    )
    price_vs_region_pct: float | None = Field(
        description="How much more (positive) or less (negative) the municipality costs per m2 "
        "than the region average, in percent"
    )
    price_rank_in_region: int | None = Field(
        description="1 = most expensive. Only municipalities with at least 5 apartment sales "
        "are ranked; null if this one has fewer"
    )
    ranked_municipalities: int = Field(description="Municipalities in the region with at least 5 sales")


class MunicipalityProfile(BaseModel):
    municipality: str
    municipality_id: int
    region: str
    from_year: int
    to_year: int
    apartment_sales: int = Field(description="Apartment transactions in the period")
    avg_price_per_m2: float | None = Field(description="Average price in EUR per m2")
    avg_area_m2: float | None
    avg_gross_salary_eur: float | None = Field(description="Average monthly gross salary")
    avg_net_salary_eur: float | None = Field(description="Average monthly net salary")
    affordability_ratio: float | None = Field(
        description="avg_price_per_m2 / avg_net_salary_eur: months of net salary for one m2"
    )
    reliability: Reliability = Field(description="high: 15+ sales, medium: 5-14, low: under 5")
    accessibility: Accessibility | None
    region_context: RegionContext | None
    notes: list[str]


ACCESS_DISTANCES = {
    "school": "median_school_m",
    "grocery": "median_grocery_m",
    "pharmacy": "median_pharmacy_m",
    "healthcare": "median_healthcare_m",
    "park": "median_park_m",
    "bus_stop": "median_bus_stop_m",
    "motorway_junction_straight_line": "median_motorway_geom_m",
    "motorway_junction_by_road": "median_motorway_drive_m",
}
ACCESS_SHARES = {
    "school_500m": "share_school_500m",
    "school_1000m": "share_school_1000m",
    "grocery_500m": "share_grocery_500m",
    "grocery_1000m": "share_grocery_1000m",
    "pharmacy_1000m": "share_pharmacy_1000m",
    "pharmacy_2000m": "share_pharmacy_2000m",
}


def _accessibility(conn: sqlite3.Connection, municipality_id: int) -> Accessibility | None:
    cursor = conn.execute("SELECT * FROM accessibility WHERE municipality_id = ?", (municipality_id,))
    row = cursor.fetchone()
    if row is None:
        return None
    values = dict(zip([d[0] for d in cursor.description], row, strict=True))
    return Accessibility(
        reference_year=values["reference_year"],
        sample_count=values["sample_count"],
        median_distance_m={k: _round(values[c], 0) for k, c in ACCESS_DISTANCES.items()},
        share_within_pct={
            k: None if values[c] is None else round(values[c] * 100, 1) for k, c in ACCESS_SHARES.items()
        },
    )


PROFILE_SQL = """
WITH prices AS (
    SELECT COUNT(*) AS n, AVG(price_per_m2) AS avg_price, AVG(area_m2) AS avg_area
    FROM transactions
    WHERE municipality_id = :id
      AND property_type = 'stanovanje'
      AND sale_year BETWEEN :from_year AND :to_year
)
SELECT p.n, p.avg_price, p.avg_area, s.avg_gross_eur, s.avg_net_eur
FROM prices AS p
LEFT JOIN salaries AS s ON s.municipality_id = :id
"""


REGION_SQL = """
WITH per_municipality AS (
    SELECT t.municipality_id, COUNT(*) AS n, AVG(t.price_per_m2) AS avg_price
    FROM transactions AS t
    JOIN municipalities AS m ON m.municipality_id = t.municipality_id
    WHERE m.region_id = (SELECT region_id FROM municipalities WHERE municipality_id = :id)
      AND t.property_type = 'stanovanje'
      AND t.sale_year BETWEEN :from_year AND :to_year
    GROUP BY t.municipality_id
),
ranked AS (
    SELECT municipality_id, RANK() OVER (ORDER BY avg_price DESC) AS price_rank
    FROM per_municipality
    WHERE n >= :min_n
)
SELECT
    (SELECT COALESCE(SUM(n), 0) FROM per_municipality),
    (SELECT SUM(n * avg_price) / SUM(n) FROM per_municipality),
    (SELECT price_rank FROM ranked WHERE municipality_id = :id),
    (SELECT COUNT(*) FROM ranked)
"""


def _region_context(
    conn: sqlite3.Connection, m: MunicipalityMatch, avg_price: float | None, from_year: int, to_year: int
) -> RegionContext:
    params = {"id": m.municipality_id, "from_year": from_year, "to_year": to_year,
              "min_n": REGION_RANK_MIN_SALES}
    sales, region_avg, rank, ranked = conn.execute(REGION_SQL, params).fetchone()
    vs_region = (avg_price / region_avg - 1) * 100 if avg_price is not None and region_avg else None
    return RegionContext(
        region=m.region,
        region_apartment_sales=sales,
        region_avg_price_per_m2=_round(region_avg, 2),
        price_vs_region_pct=_round(vs_region, 1),
        price_rank_in_region=rank,
        ranked_municipalities=ranked,
    )


def municipality_profile(
    conn: sqlite3.Connection,
    name: str,
    from_year: int = FIRST_RELIABLE_YEAR,
    to_year: int = LAST_YEAR,
    details: bool = True,
) -> MunicipalityProfile:
    """Key figures for one municipality. details adds accessibility and the regional context."""
    _check_years(from_year, to_year)
    m = resolve_municipality(conn, name)
    n, avg_price, avg_area, gross, net = conn.execute(
        PROFILE_SQL, {"id": m.municipality_id, "from_year": from_year, "to_year": to_year}
    ).fetchone()
    ratio = avg_price / net if avg_price is not None and net else None

    notes = []
    if n == 0:
        notes.append(f"No apartment sales in {from_year}-{to_year}, so prices are unknown.")
    elif n < MEDIUM_RELIABILITY:
        notes.append(f"Only {n} apartment sales: treat the average price as unreliable.")
    if from_year < FIRST_RELIABLE_YEAR:
        notes.append("Years before 2021 have very few transactions in this dataset.")
    if net is not None:
        notes.append("Salaries are SURS averages; the source does not say for which year.")
    return MunicipalityProfile(
        municipality=m.name,
        municipality_id=m.municipality_id,
        region=m.region,
        from_year=from_year,
        to_year=to_year,
        apartment_sales=n,
        avg_price_per_m2=_round(avg_price, 2),
        avg_area_m2=_round(avg_area, 2),
        avg_gross_salary_eur=gross,
        avg_net_salary_eur=net,
        affordability_ratio=_round(ratio, 2),
        reliability=reliability(n),
        accessibility=_accessibility(conn, m.municipality_id) if details else None,
        region_context=_region_context(conn, m, avg_price, from_year, to_year) if details else None,
        notes=notes,
    )


class YearRow(BaseModel):
    year: int
    apartment_sales: int
    avg_price_per_m2: float
    avg_area_m2: float
    reliability: Reliability


class PriceTrend(BaseModel):
    municipality: str
    region: str
    from_year: int
    to_year: int
    years: list[YearRow] = Field(description="Only years with at least one apartment sale")
    change_pct: float | None = Field(
        description="Change of the average price from the first to the last listed year, in percent"
    )
    notes: list[str]


def price_trend(
    conn: sqlite3.Connection, name: str, from_year: int = FIRST_RELIABLE_YEAR, to_year: int = LAST_YEAR
) -> PriceTrend:
    _check_years(from_year, to_year)
    m = resolve_municipality(conn, name)
    rows = conn.execute(
        "SELECT sale_year, n_transactions, avg_price_per_m2, avg_area_m2 "
        "FROM v_municipality_year "
        "WHERE municipality_id = ? AND sale_year BETWEEN ? AND ? ORDER BY sale_year",
        (m.municipality_id, from_year, to_year),
    ).fetchall()
    years = [
        YearRow(year=y, apartment_sales=n, avg_price_per_m2=p, avg_area_m2=a, reliability=reliability(n))
        for y, n, p, a in rows
    ]
    change = None
    notes = []
    if len(years) >= 2:
        change = round((years[-1].avg_price_per_m2 / years[0].avg_price_per_m2 - 1) * 100, 1)
    else:
        notes.append("Fewer than two years with sales, so there is no trend.")
    sparse = [str(y.year) for y in years if y.reliability == "low"]
    if sparse:
        notes.append(f"Under 5 sales in {', '.join(sparse)}: those averages are unreliable.")
    return PriceTrend(
        municipality=m.name, region=m.region, from_year=from_year, to_year=to_year,
        years=years, change_pct=change, notes=notes,
    )


class ComparisonRow(BaseModel):
    municipality: str
    region: str
    apartment_sales: int
    avg_price_per_m2: float | None
    avg_net_salary_eur: float | None
    affordability_ratio: float | None
    reliability: Reliability


class PriceDifference(BaseModel):
    municipality: str
    compared_to: str
    price_difference_pct: float = Field(
        description="How much more (positive) or less (negative) municipality costs per m2 "
        "than compared_to, in percent"
    )


class Comparison(BaseModel):
    from_year: int
    to_year: int
    municipalities: list[ComparisonRow]
    price_differences: list[PriceDifference]
    notes: list[str]


def compare_municipalities(
    conn: sqlite3.Connection, names: list[str], from_year: int = FIRST_RELIABLE_YEAR, to_year: int = LAST_YEAR
) -> Comparison:
    if not 2 <= len(names) <= 5:
        raise QueryError("Compare between 2 and 5 municipalities.")
    profiles = [municipality_profile(conn, n, from_year, to_year, details=False) for n in names]
    if len({p.municipality_id for p in profiles}) != len(profiles):
        raise QueryError("The list names the same municipality twice.")

    priced = [p for p in profiles if p.avg_price_per_m2]
    differences = [
        PriceDifference(
            municipality=a.municipality,
            compared_to=b.municipality,
            price_difference_pct=round((a.avg_price_per_m2 / b.avg_price_per_m2 - 1) * 100, 1),
        )
        for a in priced
        for b in priced
        if a is not b
    ]
    notes = [f"{p.municipality}: {n}" for p in profiles for n in p.notes if not n.startswith("Salaries")]
    return Comparison(
        from_year=from_year,
        to_year=to_year,
        municipalities=[
            ComparisonRow(
                municipality=p.municipality, region=p.region, apartment_sales=p.apartment_sales,
                avg_price_per_m2=p.avg_price_per_m2, avg_net_salary_eur=p.avg_net_salary_eur,
                affordability_ratio=p.affordability_ratio, reliability=p.reliability,
            )
            for p in profiles
        ],
        price_differences=differences,
        notes=notes,
    )


RankMetric = Literal[
    "avg_price_per_m2",
    "apartment_sales",
    "affordability_ratio",
    "avg_area_m2",
    "avg_net_salary_eur",
    "avg_gross_salary_eur",
    "median_school_m",
    "median_grocery_m",
    "median_pharmacy_m",
    "median_healthcare_m",
    "median_bus_stop_m",
]

# The only SQL fragments put into the ranking query. They come from these two
# dictionaries, never from the caller, so no caller text reaches the SQL.
METRIC_SQL: dict[str, str] = {
    "avg_price_per_m2": "s.avg_price_per_m2",
    "apartment_sales": "s.n_transactions",
    "affordability_ratio": "s.affordability_ratio",
    "avg_area_m2": "s.avg_area_m2",
    "avg_net_salary_eur": "s.avg_net_eur",
    "avg_gross_salary_eur": "s.avg_gross_eur",
    "median_school_m": "a.median_school_m",
    "median_grocery_m": "a.median_grocery_m",
    "median_pharmacy_m": "a.median_pharmacy_m",
    "median_healthcare_m": "a.median_healthcare_m",
    "median_bus_stop_m": "a.median_bus_stop_m",
}
ORDER_SQL = {"desc": "DESC", "asc": "ASC"}
MAX_RANK_ROWS = 20


class RankedRow(BaseModel):
    rank: int
    municipality: str
    region: str
    value: float
    apartment_sales: int
    reliability: Reliability


class Ranking(BaseModel):
    metric: str
    order: str
    period: str
    min_apartment_sales: int
    region: str | None
    eligible_municipalities: int
    rows: list[RankedRow]


def rank_municipalities(
    conn: sqlite3.Connection,
    metric: RankMetric = "avg_price_per_m2",
    order: Literal["desc", "asc"] = "desc",
    limit: int = 10,
    min_apartment_sales: int = HIGH_RELIABILITY,
    region: str | None = None,
) -> Ranking:
    if metric not in METRIC_SQL or order not in ORDER_SQL:
        raise QueryError(f"Unknown metric or order. Metrics: {', '.join(METRIC_SQL)}.")
    if not 1 <= limit <= MAX_RANK_ROWS:
        raise QueryError(f"limit must be between 1 and {MAX_RANK_ROWS}.")
    if min_apartment_sales < 0:
        raise QueryError("min_apartment_sales cannot be negative.")
    region_name = resolve_region(conn, region) if region else None
    expr = METRIC_SQL[metric]
    base = f"""
        FROM v_municipality_summary AS s
        LEFT JOIN accessibility AS a ON a.municipality_id = s.municipality_id
        WHERE s.n_transactions >= :min_n
          AND {expr} IS NOT NULL
          AND (:region IS NULL OR s.region = :region)
    """
    params = {"min_n": min_apartment_sales, "region": region_name, "limit": limit}
    eligible = conn.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT s.municipality, s.region, {expr}, s.n_transactions, s.reliability {base} "
        f"ORDER BY {expr} {ORDER_SQL[order]}, s.municipality LIMIT :limit",
        params,
    ).fetchall()
    return Ranking(
        metric=metric,
        order=order,
        period=f"apartment sales {FIRST_RELIABLE_YEAR}-{LAST_YEAR}",
        min_apartment_sales=min_apartment_sales,
        region=region_name,
        eligible_municipalities=eligible,
        rows=[
            RankedRow(rank=i, municipality=m, region=r, value=v, apartment_sales=n, reliability=rel)
            for i, (m, r, v, n, rel) in enumerate(rows, start=1)
        ],
    )


# --------------------------------------------------------------------------
# Schema description
# --------------------------------------------------------------------------

TABLE_DESCRIPTIONS = {
    "regions": "12 statistical regions of Slovenia.",
    "municipalities": "One row per municipality (196). name is for display; name_key is upper case.",
    "municipality_aliases": "Abbreviated spellings that point to a municipality.",
    "transactions": "One row per sale. property_type 'stanovanje' means apartment.",
    "salaries": "Average monthly gross and net salary per municipality (year not documented).",
    "accessibility": "Distances from sold apartments to services, for reference_year. "
    "median_* in metres, share_* as a fraction 0-1.",
    "load_log": "Rows read, loaded and rejected per source file at build time.",
    "v_municipality_year": "Apartments only: sales count and averages per municipality and year.",
    "v_municipality_summary": "Apartments sold 2021-2025 per municipality with salary, "
    "affordability_ratio and reliability (high 15+, medium 5-14, low under 5).",
}

LIMITATIONS = [
    "Prices are per m2 in EUR from recorded sales, not asking prices or rents.",
    "196 of Slovenia's 212 municipalities are in the data.",
    "Most transactions are from 2021-2025; earlier years are sparse.",
    "Salary averages have no documented year.",
    "There is no data on rents, rooms, building age or individual addresses.",
]


class TableInfo(BaseModel):
    name: str
    kind: Literal["table", "view"]
    rows: int
    description: str
    columns: list[str] = Field(description="'name TYPE' for each column")


class DataDescription(BaseModel):
    tables: list[TableInfo]
    years_covered: str
    reliable_period: str
    units: dict[str, str]
    limitations: list[str]


def describe_data(conn: sqlite3.Connection) -> DataDescription:
    objects = conn.execute(
        "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') "
        "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ).fetchall()
    tables = []
    for name, kind in objects:
        columns = [f"{c} {t}".strip() for c, t in conn.execute(
            "SELECT name, type FROM pragma_table_info(?)", (name,)
        )]
        # name comes from sqlite_master, not from the caller.
        rows = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        tables.append(TableInfo(
            name=name, kind=kind, rows=rows, description=TABLE_DESCRIPTIONS.get(name, ""), columns=columns,
        ))
    first, last = conn.execute("SELECT MIN(sale_year), MAX(sale_year) FROM transactions").fetchone()
    return DataDescription(
        tables=tables,
        years_covered=f"{first}-{last}",
        reliable_period=f"{FIRST_RELIABLE_YEAR}-{LAST_YEAR}",
        units={
            "price_per_m2": "EUR per square metre",
            "area_m2": "square metres",
            "salaries": "EUR per month",
            "median_*_m": "metres",
            "share_*": "fraction 0-1 in tables, percent in tool results",
        },
        limitations=LIMITATIONS,
    )


# --------------------------------------------------------------------------
# Free SQL: one read-only SELECT
# --------------------------------------------------------------------------

SAFE_FUNCTIONS = frozenset({
    # aggregate
    "avg", "count", "group_concat", "string_agg", "max", "min", "sum", "total",
    # window
    "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile",
    "lag", "lead", "first_value", "last_value", "nth_value",
    # scalar
    "abs", "coalesce", "ifnull", "iif", "if", "nullif", "instr", "length", "lower", "upper",
    "ltrim", "rtrim", "trim", "replace", "round", "substr", "substring", "printf", "format",
    "typeof", "like", "glob", "concat", "concat_ws", "sign",
    # math
    "ceil", "ceiling", "floor", "trunc", "ln", "log", "log10", "log2", "exp", "pow", "power",
    "sqrt", "mod", "pi",
    # date
    "date", "time", "datetime", "julianday", "strftime", "unixepoch",
})

ACTION_NAMES = {
    getattr(sqlite3, name): name.removeprefix("SQLITE_")
    for name in (
        "SQLITE_INSERT", "SQLITE_UPDATE", "SQLITE_DELETE", "SQLITE_PRAGMA", "SQLITE_ATTACH",
        "SQLITE_DETACH", "SQLITE_TRANSACTION", "SQLITE_SAVEPOINT", "SQLITE_ALTER_TABLE",
        "SQLITE_ANALYZE", "SQLITE_REINDEX", "SQLITE_CREATE_TABLE", "SQLITE_CREATE_INDEX",
        "SQLITE_CREATE_VIEW", "SQLITE_CREATE_TRIGGER", "SQLITE_CREATE_TEMP_TABLE",
        "SQLITE_CREATE_TEMP_VIEW", "SQLITE_CREATE_VTABLE", "SQLITE_DROP_TABLE",
        "SQLITE_DROP_INDEX", "SQLITE_DROP_VIEW", "SQLITE_DROP_TRIGGER", "SQLITE_DROP_VTABLE",
    )
}

MAX_SQL_LENGTH = 5000
MAX_ROWS = 200
TIMEOUT_S = 2.0

Cell = str | int | float | None


class SelectResult(BaseModel):
    columns: list[str]
    rows: list[list[Cell]]
    row_count: int
    truncated: bool = Field(description="True if the query returned more rows than max_rows")


def _cell(value: object) -> Cell:
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    return value  # type: ignore[return-value]


def run_select(
    conn: sqlite3.Connection, sql: str, max_rows: int = 50, timeout_s: float = TIMEOUT_S
) -> SelectResult:
    """Run one SELECT. Layers: read-only connection (connect), a text check, an
    authorizer that allows only reading, one statement per execute(), a row cap
    and a time limit."""
    text = sql.strip()
    if len(text) > MAX_SQL_LENGTH:
        raise QueryError(f"The query is longer than {MAX_SQL_LENGTH} characters.")
    if not re.match(r"(?is)^(select|with)\b", text):
        raise QueryError("Only a single SELECT query (optionally starting with WITH) is allowed.")
    if not 1 <= max_rows <= MAX_ROWS:
        raise QueryError(f"max_rows must be between 1 and {MAX_ROWS}.")

    blocked: list[str] = []

    def authorizer(action: int, arg1: str | None, arg2: str | None, db: str | None, src: str | None) -> int:
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in SAFE_FUNCTIONS:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            blocked.append(f"function {arg2}()")
        else:
            blocked.append(ACTION_NAMES.get(action, f"action {action}"))
        return sqlite3.SQLITE_DENY

    deadline = time.monotonic() + timeout_s

    def over_time() -> int:
        return 1 if time.monotonic() > deadline else 0  # non-zero interrupts the query

    conn.set_authorizer(authorizer)
    conn.set_progress_handler(over_time, 10_000)
    try:
        cursor = conn.execute(text)
        rows = cursor.fetchmany(max_rows + 1)
    except sqlite3.Error as exc:
        if blocked:
            raise QueryError(f"Only reading is allowed. Blocked: {blocked[0]}.") from None
        if "interrupted" in str(exc):
            raise QueryError(
                f"The query ran longer than {timeout_s:g} s and was stopped. Filter or aggregate more."
            ) from None
        raise QueryError(f"SQL error: {exc}") from None
    finally:
        conn.set_authorizer(None)
        conn.set_progress_handler(None, 0)
    return SelectResult(
        columns=[d[0] for d in cursor.description or []],
        rows=[[_cell(v) for v in row] for row in rows[:max_rows]],
        row_count=min(len(rows), max_rows),
        truncated=len(rows) > max_rows,
    )
