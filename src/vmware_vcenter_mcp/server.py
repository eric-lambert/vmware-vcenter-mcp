"""Builds the MCP server: settings, vCenter connection, and tools."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from mcp.server.mcpserver import MCPServer

from . import __version__
from .config import Mode, Settings
from .connection import VCenter
from .safety import ToolRegistrar
from .tools import register_all

_INSTRUCTIONS = """\
Tools for a VMware vCenter (vSphere 8). Start with get_vcenter_info to confirm the connection and mode.
{mode_note}
Objects are identified by name or by managed object ID (moid, e.g. vm-42); a moid is never ambiguous.
"""

_MODE_NOTES = {
    Mode.READ_ONLY: (
        "This server is in READ-ONLY mode: it can't change anything. If the user wants changes, tell them "
        "to restart the server with VCENTER_MCP_MODE=read-write."
    ),
    Mode.READ_WRITE: (
        "This server is in READ-WRITE mode. Destructive tools (marked destructive) refuse to run unless "
        "called with confirm=true. Only pass confirm=true after the user has agreed to that specific action."
    ),
}


def build_server(settings: Settings, vc: VCenter | None = None) -> tuple[MCPServer, ToolRegistrar, VCenter]:
    vc = vc or VCenter(settings)

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[None]:
        try:
            yield
        finally:
            vc.close()

    server = MCPServer(
        "vmware-vcenter-mcp",
        title="VMware vCenter",
        version=__version__,
        instructions=_INSTRUCTIONS.format(mode_note=_MODE_NOTES[settings.mode]),
        lifespan=lifespan,
    )
    registrar = ToolRegistrar(server, settings)
    register_all(registrar, vc)
    return server, registrar, vc
