"""Checks that the skill follows the Agent Skills format and still matches the
MCP server: every tool it names exists, and every placeholder in its report
template is a field that some tool actually returns."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from obcina_agent.mcp_server import mcp

SKILL_DIR = Path(__file__).resolve().parent.parent / "skills" / "obcina-market-report"
SKILL_FILE = SKILL_DIR / "SKILL.md"
NAME_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
CLAUDE_AI_DESCRIPTION_LIMIT = 200  # stricter than the spec's 1024 for uploads to claude.ai


def split_skill() -> tuple[dict[str, str], str]:
    """Frontmatter as a flat dict of 'key: value' lines, and the Markdown body."""
    text = SKILL_FILE.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", text, flags=re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter between --- lines"
    fields = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields, match.group(2)


def test_frontmatter_follows_the_spec() -> None:
    fields, _ = split_skill()
    assert set(fields) <= {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
    assert fields["name"] == SKILL_DIR.name
    assert NAME_PATTERN.match(fields["name"]) and len(fields["name"]) <= 64
    assert 0 < len(fields["description"]) <= CLAUDE_AI_DESCRIPTION_LIMIT
    assert len(fields.get("compatibility", "")) <= 500


def test_body_is_short() -> None:
    _, body = split_skill()
    assert len(body.splitlines()) < 500


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"


def field_names(schema: Any) -> set[str]:
    """Every property name anywhere in a JSON Schema, including nested $defs."""
    names: set[str] = set()
    if isinstance(schema, dict):
        names |= set(schema.get("properties", {}))
        for value in schema.values():
            names |= field_names(value)
    elif isinstance(schema, list):
        for item in schema:
            names |= field_names(item)
    return names


@pytest.mark.anyio
async def test_skill_matches_the_server() -> None:
    async with Client(mcp) as client:
        tools = (await client.list_tools()).tools
    tool_names = {t.name for t in tools}
    fields = set().union(*(field_names(t.output_schema) | field_names(t.input_schema) for t in tools))
    _, body = split_skill()

    missing_tools = {name for name in tool_names if f"`{name}`" not in body}
    assert not missing_tools, f"SKILL.md does not mention {missing_tools}"

    named_tools = set(re.findall(r"`((?:find|get|compare|rank|describe|run)_[a-z_]+)`", body))
    assert named_tools <= tool_names, f"SKILL.md names unknown tools {named_tools - tool_names}"

    placeholders = set(re.findall(r"<([a-z][a-z0-9_]*)>", body))
    assert placeholders, "the report template has no placeholders"
    assert placeholders <= fields, f"template fields no tool returns: {placeholders - fields}"

    backticked_fields = set(re.findall(r"`([a-z]+_[a-z0-9_]+)`", body)) - tool_names
    assert backticked_fields <= fields, f"unknown fields: {backticked_fields - fields}"
