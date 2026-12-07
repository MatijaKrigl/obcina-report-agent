"""Smoke tests: the virtual environment has the package and the expected SDK versions."""

import importlib.metadata as metadata
import sys

import obcina_agent


def test_python_version() -> None:
    assert sys.version_info >= (3, 11)


def test_package_is_importable() -> None:
    assert obcina_agent.__doc__


def test_mcp_is_v2() -> None:
    assert metadata.version("mcp").split(".")[0] == "2"
    # v2 renamed FastMCP to MCPServer; this import fails on v1.
    from mcp.server import MCPServer  # noqa: F401


def test_anthropic_sdk_is_installed() -> None:
    assert metadata.version("anthropic").split(".")[0] == "2"
