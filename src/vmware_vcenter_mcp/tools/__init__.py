"""MCP tools, grouped by vSphere area. Each module exposes ``register(tool, vc)``."""

from __future__ import annotations

from ..connection import VCenter
from ..safety import ToolRegistrar
from . import activity, hosts, inventory, system, tags, vms

MODULES = (system, inventory, vms, hosts, activity, tags)


def register_all(tool: ToolRegistrar, vc: VCenter) -> None:
    for module in MODULES:
        module.register(tool, vc)
