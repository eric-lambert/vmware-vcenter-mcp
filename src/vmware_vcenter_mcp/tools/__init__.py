"""MCP tools, grouped by vSphere area. Each module exposes ``register(tool, vc)``."""

from __future__ import annotations

from ..connection import VCenter
from ..safety import ToolRegistrar
from . import (
    activity,
    host_ops,
    hosts,
    inventory,
    snapshots,
    system,
    tags,
    vm_hardware,
    vm_lifecycle,
    vm_power,
    vms,
)

MODULES = (
    system,
    inventory,
    vms,
    hosts,
    activity,
    tags,
    vm_power,
    snapshots,
    vm_lifecycle,
    vm_hardware,
    host_ops,
)


def register_all(tool: ToolRegistrar, vc: VCenter) -> None:
    for module in MODULES:
        module.register(tool, vc)
