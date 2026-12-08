"""The obcina-data MCP server over HTTP (MCP streamable HTTP), for hosting it.

Run it locally:
    uv run python -m obcina_agent.http_server
The MCP endpoint is then http://127.0.0.1:8000/mcp and a health check is /health.

It serves the same tools as the stdio server in mcp_server.py. It is stateless:
every request stands alone, so the server keeps no sessions and can restart at
any time (Render puts a free service to sleep after 15 idle minutes). It answers
with plain JSON instead of an event stream. It needs no API key: the client's own
Claude reads the questions, and this server only reads the database.

Settings, all optional:
    HOST                     interface to listen on (default 127.0.0.1; the Docker image uses 0.0.0.0)
    PORT                     port (default 8000; Render sets 10000)
    PUBLIC_HOSTS             comma-separated public host names, besides localhost.
                             Render's RENDER_EXTERNAL_HOSTNAME is added automatically.
    RATE_LIMIT_PER_MINUTE    MCP requests per client per minute (default 60)
    GLOBAL_LIMIT_PER_MINUTE  MCP requests per minute from all clients together (default 600)
    OBCINA_DB_PATH           the database, as for the stdio server
"""

from __future__ import annotations

import math
import os
import sqlite3
import sys
import time
from collections import deque
from collections.abc import Callable, Mapping

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from obcina_agent import db
from obcina_agent.mcp_server import mcp

MCP_PATH = "/mcp"
SOURCE_URL = "https://github.com/MatijaKrigl/obcina-report-agent"
MAX_REQUEST_BODY = 64 * 1024  # the longest valid request is a 5000-character SQL query
DEFAULT_PER_CLIENT = 60
DEFAULT_TOTAL = 600

# The Host header must name this server (protection against DNS rebinding). Browsers
# send an Origin header; MCP Inspector runs on localhost. Claude connects from
# Anthropic's servers, which send no Origin.
LOCAL_HOSTS = ["127.0.0.1", "localhost", "127.0.0.1:*", "localhost:*", "[::1]:*"]
LOCAL_ORIGINS = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
CLAUDE_ORIGINS = ["https://claude.ai", "https://claude.com"]


# --------------------------------------------------------------------------
# Rate limit
# --------------------------------------------------------------------------

class RateLimit:
    """Sliding one-minute windows: one per client and one for all clients together.

    The client is the first address in X-Forwarded-For (set by Render's proxy). A
    client can fake that header to look like many clients, which is why the total
    limit exists: it caps the load whatever the header says. Claude.ai connects
    from Anthropic's addresses, so all of its users share one client limit.
    """

    def __init__(self, per_client: int, total: int, window: float = 60.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.per_client = per_client
        self.total = total
        self.window = window
        self.clock = clock
        self.clients: dict[str, deque[float]] = {}
        self.everyone: deque[float] = deque()

    def check(self, client: str) -> float | None:
        """Record a request and return None, or return the seconds to wait if it is over a limit."""
        now = self.clock()
        cutoff = now - self.window
        if len(self.clients) > 10_000:  # forget clients that went quiet
            self.clients = {k: q for k, q in self.clients.items() if q and q[-1] > cutoff}
        hits = self.clients.setdefault(client, deque())
        for queue, limit in ((hits, self.per_client), (self.everyone, self.total)):
            while queue and queue[0] <= cutoff:
                queue.popleft()
            if len(queue) >= limit:
                return queue[0] + self.window - now
        hits.append(now)
        self.everyone.append(now)
        return None


def client_address(scope: Scope) -> str:
    forwarded = Headers(scope=scope).get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    client = scope.get("client")
    return client[0] if client else "unknown"


class RateLimitMiddleware:
    """Answers 429 with Retry-After when a request to the MCP endpoint is over a limit."""

    def __init__(self, app: ASGIApp, limit: RateLimit) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith(MCP_PATH):
            wait = self.limit.check(client_address(scope))
            if wait is not None:
                response = JSONResponse(
                    {"error": "Too many requests. Try again in a minute."},
                    status_code=429,
                    headers={"Retry-After": str(max(1, math.ceil(wait)))},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


# --------------------------------------------------------------------------
# Routes besides /mcp
# --------------------------------------------------------------------------

@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> Response:
    """For Render's health check: the database opens and has municipalities."""
    try:
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM municipalities LIMIT 1").fetchone()
    except (db.QueryError, sqlite3.Error):
        return JSONResponse({"status": "error"}, status_code=503)
    return JSONResponse({"status": "ok"})


@mcp.custom_route("/", methods=["GET"])
async def index(request: Request) -> Response:
    """What a person sees who opens the URL in a browser."""
    return JSONResponse({
        "name": "obcina-data",
        "description": "Read-only MCP server with housing-market data for Slovenian municipalities.",
        "mcp_endpoint": MCP_PATH,
        "source": SOURCE_URL,
    })


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------

def public_hosts(env: Mapping[str, str]) -> list[str]:
    hosts = [h.strip() for h in env.get("PUBLIC_HOSTS", "").split(",") if h.strip()]
    render_host = env.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
    if render_host and render_host not in hosts:
        hosts.append(render_host)
    return hosts


def create_app(hosts: list[str], per_client: int = DEFAULT_PER_CLIENT,
               total: int = DEFAULT_TOTAL) -> ASGIApp:
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[*LOCAL_HOSTS, *hosts],
        allowed_origins=[*LOCAL_ORIGINS, *CLAUDE_ORIGINS, *(f"https://{h}" for h in hosts)],
    )
    app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        max_request_body_size=MAX_REQUEST_BODY,
        transport_security=security,
    )
    return RateLimitMiddleware(app, RateLimit(per_client, total))


def main() -> int:
    env = os.environ
    if not db.db_path().is_file():
        print("The database has not been built yet. Run: uv run python -m obcina_agent.build_db",
              file=sys.stderr)
        return 2
    app = create_app(
        public_hosts(env),
        per_client=int(env.get("RATE_LIMIT_PER_MINUTE", DEFAULT_PER_CLIENT)),
        total=int(env.get("GLOBAL_LIMIT_PER_MINUTE", DEFAULT_TOTAL)),
    )
    uvicorn.run(app, host=env.get("HOST", "127.0.0.1"), port=int(env.get("PORT", "8000")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
