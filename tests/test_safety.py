import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from pyVmomi import vim

from vmware_vcenter_mcp.config import Mode
from vmware_vcenter_mcp.connection import VCenterError
from vmware_vcenter_mcp.safety import Access, ToolRegistrar, require_confirmation

from .conftest import make_settings

pytestmark = pytest.mark.anyio


def build(mode: Mode):
    server = MCPServer("test")
    tool = ToolRegistrar(server, make_settings(mode))
    calls = []

    @tool(Access.READ)
    def look() -> str:
        """read"""
        return "looked"

    @tool(Access.WRITE)
    def power_on(vm: str) -> str:
        """write"""
        calls.append(vm)
        return f"on {vm}"

    @tool(Access.DESTRUCTIVE)
    def delete_vm(vm: str, confirm: bool = False) -> str:
        """destructive"""
        require_confirmation(confirm, f"permanently delete VM {vm}")
        calls.append(("deleted", vm))
        return f"deleted {vm}"

    @tool(Access.READ)
    def fails_vc() -> str:
        """raises"""
        raise VCenterError("vCenter said no")

    @tool(Access.READ)
    def fails_fault() -> str:
        """raises"""
        raise vim.fault.NotFound(msg="no such thing")

    return server, tool, calls


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def test_read_only_hides_write_tools():
    server, tool, _ = build(Mode.READ_ONLY)
    async with Client(server) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert names == {"look", "fails_vc", "fails_fault"}
    assert tool.hidden == {"power_on": Access.WRITE, "delete_vm": Access.DESTRUCTIVE}


async def test_read_write_exposes_all_with_annotations():
    server, _, _ = build(Mode.READ_WRITE)
    async with Client(server) as c:
        tools = {t.name: t.annotations for t in (await c.list_tools()).tools}
    assert tools["look"].read_only_hint is True
    assert tools["power_on"].read_only_hint is False and tools["power_on"].destructive_hint is False
    assert tools["delete_vm"].destructive_hint is True


async def test_destructive_needs_confirm():
    server, _, calls = build(Mode.READ_WRITE)
    async with Client(server) as c:
        r = await c.call_tool("delete_vm", {"vm": "web01"})
        assert r.is_error
        assert "Confirmation required" in r.content[0].text
        assert "permanently delete VM web01" in r.content[0].text
        assert calls == []
        r = await c.call_tool("delete_vm", {"vm": "web01", "confirm": True})
        assert not r.is_error
    assert calls == [("deleted", "web01")]


async def test_vcenter_errors_reach_the_agent():
    server, _, _ = build(Mode.READ_ONLY)
    async with Client(server) as c:
        r = await c.call_tool("fails_vc", {})
        assert r.is_error and "vCenter said no" in r.content[0].text
        r = await c.call_tool("fails_fault", {})
        assert r.is_error and "NotFound" in r.content[0].text and "no such thing" in r.content[0].text


def test_destructive_without_confirm_param_is_rejected():
    tool = ToolRegistrar(MCPServer("t"), make_settings(Mode.READ_WRITE))
    with pytest.raises(TypeError, match="confirm"):

        @tool(Access.DESTRUCTIVE)
        def nuke(vm: str) -> str:
            return vm
