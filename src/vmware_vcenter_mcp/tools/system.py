"""Tools about the vCenter itself and this MCP server."""

from __future__ import annotations

from typing import Any

from ..connection import VCenter
from ..safety import Access, ToolRegistrar


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.READ, title="Get vCenter info")
    def get_vcenter_info() -> dict[str, Any]:
        """Show which vCenter this server is connected to, its version and build, the
        logged-in user, and whether this server is in read-only or read-write mode.
        Call this first to check the connection."""
        content = vc.content
        about = content.about
        session = content.sessionManager.currentSession
        return {
            "host": vc.settings.host,
            "name": about.fullName,
            "product": about.name,
            "version": about.version,
            "build": about.build,
            "api_version": about.apiVersion,
            "instance_uuid": about.instanceUuid,
            "server_time": vc.si.CurrentTime().isoformat(),
            "connected_as": session.userName if session else None,
            "mcp_mode": vc.settings.mode.value,
            "write_tools_hidden": sorted(tool.hidden),
        }
