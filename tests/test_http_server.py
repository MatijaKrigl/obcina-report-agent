"""The HTTP server: the same tools over MCP streamable HTTP, a health check, the
Host check and the rate limit. The integration tests start uvicorn on a free local
port, so they use the network stack but nothing outside this machine."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from mcp import Client

from obcina_agent import db, http_server
from obcina_agent.http_server import RateLimit, client_address, public_hosts

PUBLIC_HOST = "obcina.example.com"
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
               "clientInfo": {"name": "test", "version": "1"}},
}


# --------------------------------------------------------------------------
# Units
# --------------------------------------------------------------------------

class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_rate_limit_per_client_and_window() -> None:
    clock = FakeClock()
    limit = RateLimit(per_client=2, total=100, clock=clock)
    assert limit.check("a") is None
    assert limit.check("a") is None
    clock.now += 10
    assert limit.check("a") == pytest.approx(50)  # the first request leaves the window in 50 s
    assert limit.check("b") is None  # another client has its own window
    clock.now += 50
    assert limit.check("a") is None


def test_rate_limit_total_caps_all_clients() -> None:
    limit = RateLimit(per_client=100, total=3, clock=FakeClock())
    assert [limit.check(f"client-{i}") for i in range(3)] == [None, None, None]
    assert limit.check("client-new") is not None


def test_rejected_requests_do_not_count() -> None:
    clock = FakeClock()
    limit = RateLimit(per_client=1, total=100, clock=clock)
    assert limit.check("a") is None
    for _ in range(5):
        assert limit.check("a") is not None
    clock.now += 60.5
    assert limit.check("a") is None


def test_client_address_prefers_the_forwarded_header() -> None:
    scope = {"type": "http", "client": ("10.0.0.1", 1234),
             "headers": [(b"x-forwarded-for", b"203.0.113.7, 10.1.1.1")]}
    assert client_address(scope) == "203.0.113.7"
    assert client_address({"type": "http", "client": ("10.0.0.1", 1), "headers": []}) == "10.0.0.1"


def test_public_hosts_adds_render_hostname_once() -> None:
    env = {"PUBLIC_HOSTS": "a.example.com, b.example.com", "RENDER_EXTERNAL_HOSTNAME": "a.example.com"}
    assert public_hosts(env) == ["a.example.com", "b.example.com"]
    assert public_hosts({"RENDER_EXTERNAL_HOSTNAME": "x.onrender.com"}) == ["x.onrender.com"]
    assert public_hosts({}) == []


# --------------------------------------------------------------------------
# A running server
# --------------------------------------------------------------------------

def serve(app: object) -> Iterator[str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))  # type: ignore[arg-type]
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


@pytest.fixture()
def use_test_database(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(db.DB_PATH_ENV, str(db_path))


@pytest.fixture()
def base_url(use_test_database: None) -> Iterator[str]:
    yield from serve(http_server.create_app([PUBLIC_HOST], per_client=100, total=1000))


def request(url: str, *, method: str = "GET", body: dict | None = None,
            headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
    data = json.dumps(body).encode() if body is not None else None
    all_headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    req = urllib.request.Request(url, data=data, method=method, headers={**all_headers, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, lower_keys(response.headers), response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, lower_keys(exc.headers), exc.read().decode()


def lower_keys(headers: Any) -> dict[str, str]:
    return {key.lower(): value for key, value in headers.items()}


@pytest.mark.anyio
async def test_tools_work_over_http(base_url: str) -> None:
    async with Client(f"{base_url}/mcp") as client:
        tools = (await client.list_tools()).tools
        assert len(tools) == 7
        found = await client.call_tool("find_municipality", {"query": "Kamnik"})
        assert found.structured_content["status"] == "unique"
        write = await client.call_tool("run_select", {"sql": "DELETE FROM transactions"})
        assert write.is_error


def test_health_and_index(base_url: str) -> None:
    status, _, body = request(f"{base_url}/health")
    assert (status, json.loads(body)) == (200, {"status": "ok"})
    status, _, body = request(f"{base_url}/")
    assert status == 200 and json.loads(body)["mcp_endpoint"] == "/mcp"


def test_health_fails_without_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(db.DB_PATH_ENV, str(tmp_path / "missing.db"))
    for url in serve(http_server.create_app([])):
        assert request(f"{url}/health")[0] == 503


def test_host_header_must_name_this_server(base_url: str) -> None:
    status, _, _ = request(f"{base_url}/mcp", method="POST", body=INITIALIZE, headers={"Host": "evil.example"})
    assert status == 421
    status, _, body = request(f"{base_url}/mcp", method="POST", body=INITIALIZE, headers={"Host": PUBLIC_HOST})
    assert status == 200 and json.loads(body)["result"]["serverInfo"]["name"] == "obcina-data"


def test_browser_origin_must_be_allowed(base_url: str) -> None:
    evil = request(f"{base_url}/mcp", method="POST", body=INITIALIZE, headers={"Origin": "https://evil.example"})
    assert evil[0] == 403
    inspector = request(f"{base_url}/mcp", method="POST", body=INITIALIZE,
                        headers={"Origin": "http://localhost:6274"})
    assert inspector[0] == 200


def test_rate_limit_answers_429(use_test_database: None) -> None:
    for url in serve(http_server.create_app([], per_client=3, total=1000)):
        statuses = [request(f"{url}/mcp", method="POST", body=INITIALIZE)[0] for _ in range(3)]
        assert statuses == [200, 200, 200]
        status, headers, _ = request(f"{url}/mcp", method="POST", body=INITIALIZE)
        assert status == 429 and int(headers["retry-after"]) >= 1
        other = request(f"{url}/mcp", method="POST", body=INITIALIZE, headers={"X-Forwarded-For": "198.51.100.9"})
        assert other[0] == 200
        assert request(f"{url}/health")[0] == 200  # the health check is never limited
