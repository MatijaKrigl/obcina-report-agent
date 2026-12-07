"""Build data/obcine.db from the dashboard's static data files.

Usage:
    uv run python -m obcina_agent.build_db
    uv run python -m obcina_agent.build_db --db /tmp/test.db

Steps: read every source, normalise municipality names, resolve aliases,
assign each municipality to a statistical region (point in polygon), then
write everything in one transaction to a temporary file that replaces the
database only when the whole build succeeded.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = REPO_ROOT / "data" / "obcine.db"
SCHEMA_FILE = Path(__file__).with_name("schema.sql")

SOURCES: dict[str, Path] = {
    "transactions": REPO_ROOT / "public" / "data" / "transactions.json",
    "salaries": REPO_ROOT / "src" / "data" / "realEstateData.ts",
    "accessibility": REPO_ROOT / "src" / "data" / "municipalityAccessibilityLatest.ts",
    "coordinates": REPO_ROOT / "src" / "data" / "municipalityCoordinates.ts",
    "regions": REPO_ROOT / "public" / "data" / "SR.geojson",
}

# Abbreviated spellings in the sources -> official full name (both as name keys).
ALIASES: dict[str, str] = {
    "SV. TROJICA V SLOV. GORICAH": "SVETA TROJICA V SLOVENSKIH GORICAH",
    "SVETI JURIJ V SLOV. GORICAH": "SVETI JURIJ V SLOVENSKIH GORICAH",
    "SVETI ANDRAŽ V SLOV. GORICAH": "SVETI ANDRAŽ V SLOVENSKIH GORICAH",
}

# Short words written in lower case inside Slovenian municipality names.
SMALL_WORDS = {"Na", "Ob", "Pri", "V"}

SALARY_NOTE = "SURS average monthly salary via the original dashboard; year not documented"


class BuildError(Exception):
    """The sources cannot be turned into a consistent database."""


# --------------------------------------------------------------------------
# Names
# --------------------------------------------------------------------------

def normalize_name(name: str) -> str:
    """Lookup key: upper case, single spaces. 'Cerklje  Na gorenjskem' -> 'CERKLJE NA GORENJSKEM'."""
    return " ".join(name.upper().split())


def display_name(name_key: str) -> str:
    """Readable name from a key: 'CERKLJE NA GORENJSKEM' -> 'Cerklje na Gorenjskem'."""
    words = name_key.title().split(" ")
    return " ".join(
        word.lower() if i > 0 and word in SMALL_WORDS else word
        for i, word in enumerate(words)
    )


def canonical_key(name_key: str) -> str:
    """Map an abbreviated spelling to the full name; other keys are returned unchanged."""
    return ALIASES.get(name_key, name_key)


# --------------------------------------------------------------------------
# Reading the sources
# --------------------------------------------------------------------------

def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_transactions(path: Path) -> list[dict]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise BuildError(f"{path.name}: expected a JSON list")
    return rows


SALARY_ROW = re.compile(
    r'\{ municipality: "(?P<name>[^"]+)", avgPricePerM2: (?P<price>[\d.]+), '
    r"avgGrossSalary: (?P<gross>[\d.]+), avgNetSalary: (?P<net>[\d.]+), "
    r"sampleCount: (?P<count>\d+), affordabilityRatio: (?P<ratio>[\d.]+) \}"
)


def read_salaries(path: Path) -> list[dict]:
    """Rows of realEstateData.ts. Fails if any row in the file was not parsed."""
    text = path.read_text(encoding="utf-8")
    rows = [
        {
            "municipality": m["name"],
            "avg_price_per_m2": float(m["price"]),
            "avg_gross_eur": float(m["gross"]),
            "avg_net_eur": float(m["net"]),
            "sample_count": int(m["count"]),
            "affordability_ratio": float(m["ratio"]),
        }
        for m in SALARY_ROW.finditer(text)
    ]
    expected = len(re.findall(r"\{ municipality:", text))
    if len(rows) != expected:
        raise BuildError(f"{path.name}: parsed {len(rows)} of {expected} rows")
    return rows


def _json_array_after(text: str, marker: str, path: Path) -> list[dict]:
    """Cut the JSON array literal that follows `marker = ` out of a .ts file."""
    start = text.index("= [", text.index(marker)) + 2
    end = text.rindex("]") + 1
    try:
        return json.loads(text[start:end])
    except json.JSONDecodeError as exc:
        raise BuildError(f"{path.name}: array is not valid JSON ({exc})") from exc


def read_accessibility(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    return _json_array_after(text, "export const municipalityData", path)


COORDINATE_ROW = re.compile(r'"(?P<name>[^"]+)": \[(?P<lat>-?[\d.]+), (?P<lon>-?[\d.]+)\]')


def read_coordinates(path: Path) -> dict[str, tuple[float, float]]:
    """Name -> (lat, lon) from municipalityCoordinates.ts."""
    text = path.read_text(encoding="utf-8")
    coords = {m["name"]: (float(m["lat"]), float(m["lon"])) for m in COORDINATE_ROW.finditer(text)}
    expected = len(re.findall(r'^\s*"[^"]+":', text, flags=re.MULTILINE))
    if len(coords) != expected:
        raise BuildError(f"{path.name}: parsed {len(coords)} of {expected} rows")
    return coords


@dataclass
class Region:
    region_id: int
    name: str
    area_km2: float
    polygons: list[list[list[tuple[float, float]]]] = field(repr=False)  # polygon -> rings -> (lon, lat)


def read_regions(path: Path) -> list[Region]:
    geojson = json.loads(path.read_text(encoding="utf-8"))
    regions = []
    for feature in geojson["features"]:
        props = feature["properties"]
        if props.get("ENOTA") != "SR":
            continue
        geometry = feature["geometry"]
        if geometry["type"] == "Polygon":
            polygons = [geometry["coordinates"]]
        elif geometry["type"] == "MultiPolygon":
            polygons = geometry["coordinates"]
        else:
            raise BuildError(f"{path.name}: unsupported geometry {geometry['type']}")
        regions.append(
            Region(
                region_id=int(props["SR_ID"]),
                name=props["SR_UIME"],
                area_km2=float(props["POV_KM2"]),
                polygons=[[[(x, y) for x, y, *_ in ring] for ring in polygon] for polygon in polygons],
            )
        )
    return regions


# --------------------------------------------------------------------------
# Point in polygon (ray casting)
# --------------------------------------------------------------------------

def point_in_ring(x: float, y: float, ring: list[tuple[float, float]]) -> bool:
    """Cast a ray from (x, y) to the right and count edge crossings: odd means inside."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def point_in_polygon(x: float, y: float, polygon: list[list[tuple[float, float]]]) -> bool:
    """Inside the outer ring (first) and not inside any hole (the rest)."""
    outer, *holes = polygon
    return point_in_ring(x, y, outer) and not any(point_in_ring(x, y, hole) for hole in holes)


def find_region(lat: float, lon: float, regions: list[Region]) -> Region:
    hits = [r for r in regions if any(point_in_polygon(lon, lat, p) for p in r.polygons)]
    if len(hits) != 1:
        names = [r.name for r in hits] or "none"
        raise BuildError(f"point ({lat}, {lon}) lies in {names}, expected exactly one region")
    return hits[0]


# --------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------

@dataclass
class LoadStats:
    source: str
    rows_read: int
    rows_loaded: int
    sha256: str
    rejected: list[tuple[str, str]] = field(default_factory=list)  # (source id or name, reason)


def _one_row_per_municipality(rows: list[dict], stats: LoadStats) -> dict[str, dict]:
    """Canonical name key -> row. If the full name and an abbreviation both
    appear, keep the full-name row and reject the abbreviation. An abbreviation
    that is the only row for its municipality is kept."""
    chosen: dict[str, dict] = {}
    for row in rows:
        key = normalize_name(row["municipality"])
        canon = canonical_key(key)
        previous = chosen.get(canon)
        if previous is None:
            chosen[canon] = row
        elif key not in ALIASES and normalize_name(previous["municipality"]) in ALIASES:
            stats.rejected.append((previous["municipality"], "abbreviated duplicate of full name"))
            chosen[canon] = row
        elif key in ALIASES:
            stats.rejected.append((row["municipality"], "abbreviated duplicate of full name"))
        else:
            stats.rejected.append((row["municipality"], "duplicate row for the same municipality"))
    return chosen


def _rows_by_id(
    rows: list[dict], key_to_id: dict[str, int], stats: LoadStats
) -> dict[int, dict]:
    """One row per known municipality id; rows for unknown names are rejected."""
    by_id = {}
    for canon, row in _one_row_per_municipality(rows, stats).items():
        mid = key_to_id.get(canon)
        if mid is None:
            stats.rejected.append((row["municipality"], "unknown municipality"))
        else:
            by_id[mid] = row
    return by_id


def build(db_path: Path = DEFAULT_DB, sources: dict[str, Path] = SOURCES) -> list[LoadStats]:
    """Build the database at db_path. Returns per-source load statistics."""
    for name, path in sources.items():
        if not path.is_file():
            raise BuildError(f"missing source file for {name}: {path}")

    transactions = read_transactions(sources["transactions"])
    salaries = read_salaries(sources["salaries"])
    accessibility = read_accessibility(sources["accessibility"])
    coordinates = read_coordinates(sources["coordinates"])
    regions = read_regions(sources["regions"])

    def stats_for(name: str, rows_read: int) -> LoadStats:
        path = sources[name]
        try:
            label = path.resolve().relative_to(REPO_ROOT).as_posix()
        except ValueError:
            label = path.name
        return LoadStats(label, rows_read, 0, sha256_of(path))

    # Municipalities: the coordinates file is the master list.
    coord_stats = stats_for("coordinates", len(coordinates))
    coordinate_rows = [{"municipality": name, "latlon": latlon} for name, latlon in coordinates.items()]
    centre_by_key = {
        canon: row["latlon"]
        for canon, row in _one_row_per_municipality(coordinate_rows, coord_stats).items()
    }
    coord_stats.rows_loaded = len(centre_by_key)

    region_stats = stats_for("regions", len(regions))
    region_stats.rows_loaded = len(regions)

    municipality_rows = []
    key_to_id: dict[str, int] = {}
    for mid, key in enumerate(sorted(centre_by_key), start=1):
        lat, lon = centre_by_key[key]
        region = find_region(lat, lon, regions)
        municipality_rows.append((mid, display_name(key), key, region.region_id, lat, lon))
        key_to_id[key] = mid
    alias_rows = [(alias, key_to_id[full]) for alias, full in ALIASES.items() if full in key_to_id]

    # Transactions: resolve each name to a municipality id or reject the row.
    tx_stats = stats_for("transactions", len(transactions))
    transaction_rows = []
    for row in transactions:
        raw_name = (row.get("municipality") or "").strip()
        if not raw_name:
            tx_stats.rejected.append((str(row["id"]), "empty municipality name"))
            continue
        mid = key_to_id.get(canonical_key(normalize_name(raw_name)))
        if mid is None:
            tx_stats.rejected.append((str(row["id"]), f"unknown municipality {raw_name!r}"))
            continue
        transaction_rows.append(
            (
                int(row["id"]),
                mid,
                int(row["saleYear"]),
                float(row["pricePerM2"]),
                float(row["areaM2"]),
                row["propertyType"],
                row.get("lat"),
                row.get("lon"),
            )
        )
    tx_stats.rows_loaded = len(transaction_rows)

    salary_stats = stats_for("salaries", len(salaries))
    salary_by_id = _rows_by_id(salaries, key_to_id, salary_stats)
    salary_rows = [
        (mid, row["avg_gross_eur"], row["avg_net_eur"], SALARY_NOTE)
        for mid, row in sorted(salary_by_id.items())
    ]
    salary_stats.rows_loaded = len(salary_rows)

    access_stats = stats_for("accessibility", len(accessibility))
    access_by_id = _rows_by_id(accessibility, key_to_id, access_stats)
    access_rows = [
        (
            mid,
            row["saleYear"],
            row["sampleCount"],
            row["medianSchoolM"],
            row["medianGroceryM"],
            row["medianPharmacyM"],
            row["medianHealthcareM"],
            row["medianParkM"],
            row["medianBusStopM"],
            row["medianMotorwayJunctionGeomM"],
            row["medianMotorwayJunctionDriveM"],
            row["shareSchoolWithin500m"],
            row["shareSchoolWithin1000m"],
            row["shareGroceryWithin500m"],
            row["shareGroceryWithin1000m"],
            row["sharePharmacyWithin1000m"],
            row["sharePharmacyWithin2000m"],
        )
        for mid, row in sorted(access_by_id.items())
    ]
    access_stats.rows_loaded = len(access_rows)

    all_stats = [tx_stats, salary_stats, access_stats, coord_stats, region_stats]

    # Write to a temporary file; replace the real database only on success.
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_name(db_path.name + ".tmp")
    tmp_path.unlink(missing_ok=True)
    conn = sqlite3.connect(tmp_path)
    try:
        conn.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            conn.executemany(
                "INSERT INTO regions VALUES (?, ?, ?)",
                [(r.region_id, r.name, r.area_km2) for r in regions],
            )
            conn.executemany("INSERT INTO municipalities VALUES (?, ?, ?, ?, ?, ?)", municipality_rows)
            conn.executemany("INSERT INTO municipality_aliases VALUES (?, ?)", alias_rows)
            conn.executemany("INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?)", transaction_rows)
            conn.executemany("INSERT INTO salaries VALUES (?, ?, ?, ?)", salary_rows)
            conn.executemany(
                f"INSERT INTO accessibility VALUES ({', '.join('?' * 17)})", access_rows
            )
            conn.executemany(
                "INSERT INTO load_log VALUES (?, ?, ?, ?, ?)",
                [(s.source, s.rows_read, s.rows_loaded, len(s.rejected), s.sha256) for s in all_stats],
            )
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise BuildError(f"foreign key violations: {violations[:5]}")
    except BaseException:  # also clean up after Ctrl+C
        conn.close()
        tmp_path.unlink(missing_ok=True)
        raise
    conn.close()
    os.replace(tmp_path, db_path)
    return all_stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="output database path")
    args = parser.parse_args(argv)
    try:
        stats = build(args.db)
    except BuildError as exc:
        print(f"Build failed: {exc}", file=sys.stderr)
        return 1
    print(f"Built {args.db}")
    for s in stats:
        print(f"  {s.source}: read {s.rows_read}, loaded {s.rows_loaded}, rejected {len(s.rejected)}")
        for item, reason in s.rejected:
            print(f"    rejected {item}: {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
