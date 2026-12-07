"""Read-only data agent for Slovenian municipal housing data.

Modules (added in later phases):
    build_db     -- load the dashboard's JSON/TS data into SQLite
    validate_db  -- data quality checks, writes reports/validation.md
    db           -- read-only connection, name resolution, safe SELECT
    mcp_server   -- MCP server exposing read-only tools
"""
