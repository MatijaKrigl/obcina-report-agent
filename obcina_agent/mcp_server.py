"""MCP server "obcina-data": read-only tools over data/obcine.db.

Run it the way Claude Desktop does (stdio):
    uv run python -m obcina_agent.mcp_server
Open it in the MCP Inspector:
    uv run mcp dev obcina_agent/mcp_server.py

The server needs no API key. It reads only the database path from
OBCINA_DB_PATH (default data/obcine.db). Nothing may print to stdout,
because stdout carries the protocol messages.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from obcina_agent import db

INSTRUCTIONS = """\
Data on recorded real-estate sales in 196 Slovenian municipalities (občine),
mostly apartments sold 2021-2025, with average salaries, statistical regions and
distances to services. All tools only read. Resolve a municipality name with
find_municipality when it may be ambiguous. When several municipalities match,
ask the user which one they mean and wait for the answer before calling any other
tool; do not fetch data for every candidate. Take every number in an answer from
a tool result."""

mcp = MCPServer("obcina-data", instructions=INSTRUCTIONS)

# Hints for the client: these tools change nothing and touch nothing outside the database.
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

MunicipalityName = Annotated[
    str,
    Field(
        min_length=1,
        max_length=100,
        description="Municipality name, e.g. 'Kamnik' or 'Novo mesto'. Case and accents do not "
        "matter. If it matches several municipalities, the tool fails with the candidates.",
    ),
]
FromYear = Annotated[int, Field(ge=2000, le=2030, description="First sale year, inclusive")]
ToYear = Annotated[int, Field(ge=2000, le=2030, description="Last sale year, inclusive")]


@contextmanager
def tool_errors() -> Iterator[None]:
    """Turn an anticipated QueryError into a ToolError the model can read and act on."""
    try:
        yield
    except db.QueryError as exc:
        raise ToolError(str(exc)) from None


@mcp.tool(annotations=READ_ONLY)
def find_municipality(
    query: Annotated[str, Field(min_length=1, max_length=100, description="Full or partial name")],
) -> db.FindResult:
    """Find municipalities by name.

    Tries an exact name, then a known abbreviation, then every name containing the
    query. Returns a status and up to 10 matches with region and match type. Use it
    before other tools when a name may be partial or ambiguous (e.g. 'Sveti Jurij'
    matches two).

    If status is 'ambiguous', ask the user which municipality they mean and wait for
    the answer before calling any other tool. Do not fetch data for every candidate.
    """
    with tool_errors(), db.connect() as conn:
        return db.find_municipalities(conn, query)


@mcp.tool(annotations=READ_ONLY)
def get_municipality_profile(
    municipality: MunicipalityName,
    from_year: FromYear = db.FIRST_RELIABLE_YEAR,
    to_year: ToYear = db.LAST_YEAR,
) -> db.MunicipalityProfile:
    """Key figures for one municipality: apartment sales, average price per m2,
    average area, gross and net salary, affordability ratio, reliability, distances
    to services, and how it compares with its region (regional average price,
    difference in percent and price rank in the region).

    Defaults to 2021-2025, the period with enough data. If the name matches more
    than one municipality, it fails with the candidates: then ask the user which one
    they mean instead of calling it for each candidate.
    """
    with tool_errors(), db.connect() as conn:
        return db.municipality_profile(conn, municipality, from_year, to_year)


@mcp.tool(annotations=READ_ONLY)
def get_price_trend(
    municipality: MunicipalityName,
    from_year: FromYear = db.FIRST_RELIABLE_YEAR,
    to_year: ToYear = db.LAST_YEAR,
) -> db.PriceTrend:
    """Apartment prices per year for one municipality: sales count, average price
    per m2 and average area, plus the percentage change from the first to the last year.
    """
    with tool_errors(), db.connect() as conn:
        return db.price_trend(conn, municipality, from_year, to_year)


@mcp.tool(annotations=READ_ONLY)
def compare_municipalities(
    municipalities: Annotated[
        list[MunicipalityName], Field(min_length=2, max_length=5, description="2 to 5 names")
    ],
    from_year: FromYear = db.FIRST_RELIABLE_YEAR,
    to_year: ToYear = db.LAST_YEAR,
) -> db.Comparison:
    """Compare 2 to 5 municipalities side by side: apartment sales, average price
    per m2, net salary, affordability ratio and reliability, plus the price difference
    in percent for every pair (how much more expensive A is than B).
    """
    with tool_errors(), db.connect() as conn:
        return db.compare_municipalities(conn, municipalities, from_year, to_year)


@mcp.tool(annotations=READ_ONLY)
def rank_municipalities(
    metric: db.RankMetric = "avg_price_per_m2",
    order: Annotated[Literal["desc", "asc"], Field(description="desc: highest first")] = "desc",
    limit: Annotated[int, Field(ge=1, le=20)] = 10,
    min_apartment_sales: Annotated[
        int,
        Field(ge=0, description="Skip municipalities with fewer apartment sales in 2021-2025. "
              "Use 0 for salary or distance rankings that should include every municipality."),
    ] = db.HIGH_RELIABILITY,
    region: Annotated[str | None, Field(description="Limit to one statistical region")] = None,
) -> db.Ranking:
    """Rank municipalities by one metric over apartment sales in 2021-2025.

    By default only municipalities with at least 15 sales are ranked, so that a
    single expensive flat does not top the list. Returns rank, value, sales count
    and reliability, and how many municipalities were eligible.
    """
    with tool_errors(), db.connect() as conn:
        return db.rank_municipalities(conn, metric, order, limit, min_apartment_sales, region)


@mcp.tool(annotations=READ_ONLY)
def describe_data() -> db.DataDescription:
    """Tables, views, columns, row counts, units and known limitations of the data.

    Call it before run_select, or when the user asks what the data covers or
    asks for something the data may not contain (rents, for example).
    """
    with tool_errors(), db.connect() as conn:
        return db.describe_data(conn)


@mcp.tool(annotations=READ_ONLY)
def run_select(
    sql: Annotated[str, Field(min_length=1, max_length=db.MAX_SQL_LENGTH,
                              description="One SQLite SELECT statement (may start with WITH)")],
    max_rows: Annotated[int, Field(ge=1, le=db.MAX_ROWS)] = 50,
) -> db.SelectResult:
    """Run one read-only SQL SELECT on the database, for questions the other tools
    cannot answer. Call describe_data first to see the tables.

    Writes, PRAGMA, ATTACH and several statements are refused. Queries stop after
    2 seconds. At most max_rows rows are returned; truncated tells you if there were more.
    """
    with tool_errors(), db.connect() as conn:
        return db.run_select(conn, sql, max_rows)


def main() -> None:
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
