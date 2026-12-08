"""Tests for the MCP server through a real MCP client, in memory.

Client(mcp) speaks the same protocol as Claude Desktop, so these tests cover
the tool list, the input schemas, the structured results and how errors
reach the model.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp import Client

from obcina_agent import db
from obcina_agent.mcp_server import mcp

pytestmark = pytest.mark.anyio

EXPECTED_TOOLS = {
    "find_municipality",
    "get_municipality_profile",
    "get_price_trend",
    "compare_municipalities",
    "rank_municipalities",
    "describe_data",
    "run_select",
}


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def use_test_database(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(db.DB_PATH_ENV, str(db_path))


async def test_lists_seven_read_only_tools() -> None:
    async with Client(mcp) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is False
        assert tool.description and len(tool.description) > 40
        assert tool.output_schema is not None


async def test_input_schema_limits_max_rows() -> None:
    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    max_rows = tools["run_select"].input_schema["properties"]["max_rows"]
    assert max_rows["maximum"] == db.MAX_ROWS


async def test_profile_returns_structured_content() -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("get_municipality_profile", {"municipality": "kamnik"})
    assert not result.is_error
    assert result.structured_content is not None
    assert result.structured_content["municipality"] == "Kamnik"
    assert result.structured_content["reliability"] == "high"


async def test_ambiguous_name_is_a_tool_error_with_candidates() -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("get_price_trend", {"municipality": "Sveti Jurij"})
    assert result.is_error
    text = result.content[0].text
    assert "Sveti Jurij ob Ščavnici" in text and "Sveti Jurij v Slovenskih Goricah" in text
    assert "Ask the user" in text and "Do not fetch" in text


async def test_find_reports_ambiguous_status() -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("find_municipality", {"query": "sveti jurij"})
    assert result.structured_content is not None
    assert result.structured_content["status"] == "ambiguous"
    assert result.structured_content["total_matches"] == 2


async def test_write_attempt_is_refused() -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("run_select", {"sql": "DROP TABLE transactions"})
    assert result.is_error
    assert "Only a single SELECT" in result.content[0].text


async def test_out_of_range_argument_is_rejected_by_schema() -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("run_select", {"sql": "SELECT 1", "max_rows": 1000})
    assert result.is_error


async def test_compare_needs_at_least_two_names() -> None:
    async with Client(mcp) as client:
        result = await client.call_tool("compare_municipalities", {"municipalities": ["Kamnik"]})
    assert result.is_error


async def test_missing_database_hint_has_no_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(db.DB_PATH_ENV, str(tmp_path / "missing.db"))
    async with Client(mcp) as client:
        result = await client.call_tool("describe_data", {})
    assert result.is_error
    text = result.content[0].text
    assert "build_db" in text and str(tmp_path) not in text
