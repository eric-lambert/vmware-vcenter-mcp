"""End-to-end tests against the vcsim simulator.

vcsim only simulates the legacy /rest API, not /api, so REST calls are covered by
test_rest.py with a mocked transport instead.
"""

import pytest
from mcp import Client

from vmware_vcenter_mcp.config import Settings
from vmware_vcenter_mcp.server import build_server

pytestmark = [pytest.mark.anyio, pytest.mark.vcsim]


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def test_get_vcenter_info(vcsim):
    server, _, vc = build_server(Settings.from_env(vcsim))
    async with Client(server) as c:
        r = await c.call_tool("get_vcenter_info", {})
    assert not r.is_error, r.content
    data = r.structured_content or {}
    text = r.content[0].text
    assert "VirtualCenter" in (data.get("product") or text) or "vCenter" in text
    assert "read-only" in text


async def test_bad_password_is_clear(vcsim):
    server, _, _ = build_server(
        Settings.from_env({**vcsim, "VCENTER_PASSWORD": "wrong", "VCENTER_USER": "nobody"})
    )
    async with Client(server) as c:
        r = await c.call_tool("get_vcenter_info", {})
    assert r.is_error
    assert "rejected the login" in r.content[0].text


async def test_self_test_runs_every_read_tool(vcsim, capsys):
    from vmware_vcenter_mcp.selftest import run_self_test

    code = await run_self_test(Settings.from_env({**vcsim, "VCENTER_MCP_MODE": "read-write"}))
    out = capsys.readouterr().out
    failed = [line for line in out.splitlines() if line.startswith("FAIL")]
    # vcsim has no /api REST, so only the tag tools may fail here.
    assert all("tag" in line for line in failed), failed
    assert code == (1 if failed else 0)
    assert "PASS  get_vm(" in out and "PASS  get_host_networking(" in out
