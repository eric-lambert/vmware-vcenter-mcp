"""HTTP transport with bearer-token auth, served by a real uvicorn on a free port."""

import socket
import threading
import time

import httpx
import httpx2
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from vmware_vcenter_mcp.http import build_http_app
from vmware_vcenter_mcp.server import build_server

from .conftest import make_settings

pytestmark = pytest.mark.anyio

TOKEN = "s3cret-token"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def http_server():
    server, _, _ = build_server(make_settings())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = uvicorn.Config(
        build_http_app(server, "127.0.0.1", TOKEN), host="127.0.0.1", port=port, log_level="warning"
    )
    uv = uvicorn.Server(config)
    thread = threading.Thread(target=uv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not uv.started and time.monotonic() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    uv.should_exit = True
    thread.join(timeout=10)


def test_health_needs_no_token(http_server):
    r = httpx.get(f"{http_server}/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}])
def test_mcp_rejects_missing_or_wrong_token(http_server, headers):
    r = httpx.post(f"{http_server}/mcp", json={}, headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")


async def test_mcp_works_with_token(http_server):
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}) as client,
        streamable_http_client(f"{http_server}/mcp", http_client=client) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        await session.initialize()
        names = {t.name for t in (await session.list_tools()).tools}
    assert "get_vcenter_info" in names and "delete_vm" not in names
