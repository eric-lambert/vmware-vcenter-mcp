"""Host operations: maintenance mode, and standard-switch port groups."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pyVmomi import vim, vmodl

from ..connection import VCenter
from ..inventory import fetch, find
from ..safety import Access, ToolRegistrar, describe_fault, require_confirmation
from ..tasks import wait_for_task


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.DESTRUCTIVE, title="Enter maintenance mode")
    def enter_maintenance_mode(
        host: str, move_powered_off_vms: bool = True, timeout_minutes: int = 30, confirm: bool = False
    ) -> dict[str, Any]:
        """Put a host into maintenance mode. In a cluster with DRS in fully automated mode, running
        VMs are vMotioned off first. Otherwise, the host waits until you move or power off its
        running VMs yourself, and this times out.

        Args:
            host: host name or ID.
            move_powered_off_vms: also move powered-off and suspended VMs off the host (DRS clusters only).
            timeout_minutes: give up waiting after this long (default 30).
            confirm: must be true to actually do it.
        """
        obj = find(vc, "host", host)
        p = fetch(vc, obj, ["runtime.inMaintenanceMode", "vm", "parent"])
        if p.get("runtime.inMaintenanceMode"):
            return {"host": obj.name, "note": "Already in maintenance mode."}
        running = [
            v.name
            for v in p.get("vm") or []
            if fetch(vc, v, ["runtime.powerState"]).get("runtime.powerState") == "poweredOn"
        ]
        what = f"put host {obj.name} into maintenance mode"
        if running:
            shown = ", ".join(running[:10]) + (f" and {len(running) - 10} more" if len(running) > 10 else "")
            what += f"; its {len(running)} running VM(s) ({shown}) must be migrated off first"
        require_confirmation(confirm, what)
        task = obj.EnterMaintenanceMode_Task(timeout=0, evacuatePoweredOffVms=move_powered_off_vms)
        result = wait_for_task(vc, task, timeout=timeout_minutes * 60)
        return {"host": obj.name, **result}

    @tool(Access.WRITE, title="Exit maintenance mode")
    def exit_maintenance_mode(host: str) -> dict[str, Any]:
        """Take a host out of maintenance mode so it can run VMs again.

        Args:
            host: host name or ID.
        """
        obj = find(vc, "host", host)
        if not fetch(vc, obj, ["runtime.inMaintenanceMode"]).get("runtime.inMaintenanceMode"):
            return {"host": obj.name, "note": "Not in maintenance mode."}
        return {"host": obj.name, **wait_for_task(vc, obj.ExitMaintenanceMode_Task(timeout=0))}

    @tool(Access.WRITE, title="Add standard port group")
    def add_port_group(
        name: str,
        vlan_id: int = 0,
        vswitch: str = "vSwitch0",
        cluster: str | None = None,
        host: str | None = None,
    ) -> dict[str, Any]:
        """Add a port group to a standard vSwitch. Give a cluster to add it on every host of that
        cluster (recommended: standard port groups must match on every host for vMotion to work),
        or a single host.

        Args:
            name: port group name.
            vlan_id: VLAN ID, 0 for none, 4095 for all VLANs (guest tagging).
            vswitch: standard vSwitch name (default vSwitch0).
            cluster: apply to every host in this cluster.
            host: apply to this one host.
        """
        _check_vlan(vlan_id)
        results = []
        for h in _hosts(vc, cluster, host):
            ns = h.configManager.networkSystem
            existing = _portgroup(ns, name)
            if existing is not None:
                results.append({"host": h.name, "result": "already exists", "vlan_id": existing.spec.vlanId})
                continue
            try:
                ns.AddPortGroup(
                    portgrp=vim.host.PortGroup.Specification(
                        name=name, vlanId=vlan_id, vswitchName=vswitch, policy=vim.host.NetworkPolicy()
                    )
                )
            except vmodl.MethodFault as exc:
                results.append({"host": h.name, "result": "failed", "error": describe_fault(exc)})
                continue
            results.append({"host": h.name, "result": "added", "vlan_id": vlan_id})
        return {"port_group": name, "vswitch": vswitch, "hosts": results, **_partial_note(results)}

    @tool(Access.DESTRUCTIVE, title="Change port group VLAN")
    def set_port_group_vlan(
        name: str, vlan_id: int, cluster: str | None = None, host: str | None = None, confirm: bool = False
    ) -> dict[str, Any]:
        """Change the VLAN of a standard port group, on every host of a cluster or on one host.
        VMs and VMkernel adapters on it move to the new VLAN at once and may lose connectivity.

        Args:
            name: port group name.
            vlan_id: new VLAN ID (0 for none, 4095 for all).
            cluster: apply on every host in this cluster.
            host: apply on this one host.
            confirm: must be true to actually do it.
        """
        _check_vlan(vlan_id)
        hosts = _hosts(vc, cluster, host)
        found = [(h, _portgroup(h.configManager.networkSystem, name)) for h in hosts]
        missing = [h.name for h, pg in found if pg is None]
        if len(missing) == len(found):
            raise ToolError(f"No port group {name!r} on {', '.join(missing)}")
        targets = ", ".join(h.name for h, pg in found if pg is not None)
        require_confirmation(
            confirm,
            f"move port group {name!r} to VLAN {vlan_id} on {targets}; anything on it may lose connectivity",
        )
        results = []
        for h, pg in found:
            if pg is None:
                results.append({"host": h.name, "result": "no such port group"})
                continue
            old = pg.spec.vlanId
            spec = pg.spec
            spec.vlanId = vlan_id
            try:
                h.configManager.networkSystem.UpdatePortGroup(pgName=name, portgrp=spec)
            except vmodl.MethodFault as exc:
                results.append({"host": h.name, "result": "failed", "error": describe_fault(exc)})
                continue
            results.append({"host": h.name, "result": "updated", "old_vlan_id": old, "vlan_id": vlan_id})
        return {"port_group": name, "hosts": results, **_partial_note(results)}

    @tool(Access.DESTRUCTIVE, title="Remove standard port group")
    def remove_port_group(
        name: str, cluster: str | None = None, host: str | None = None, confirm: bool = False
    ) -> dict[str, Any]:
        """Remove a standard port group, on every host of a cluster or on one host. vCenter refuses
        while VMs or VMkernel adapters still use it.

        Args:
            name: port group name.
            cluster: remove on every host in this cluster.
            host: remove on this one host.
            confirm: must be true to actually do it.
        """
        hosts = _hosts(vc, cluster, host)
        found = [(h, _portgroup(h.configManager.networkSystem, name)) for h in hosts]
        if all(pg is None for _, pg in found):
            raise ToolError(f"No port group {name!r} on {', '.join(h.name for h in hosts)}")
        targets = ", ".join(h.name for h, pg in found if pg is not None)
        require_confirmation(confirm, f"remove port group {name!r} from {targets}")
        results = []
        for h, pg in found:
            if pg is None:
                results.append({"host": h.name, "result": "no such port group"})
                continue
            try:
                h.configManager.networkSystem.RemovePortGroup(pgName=name)
            except vmodl.MethodFault as exc:
                results.append({"host": h.name, "result": "failed", "error": describe_fault(exc)})
                continue
            results.append({"host": h.name, "result": "removed"})
        return {"port_group": name, "hosts": results, **_partial_note(results)}


def _hosts(vc: VCenter, cluster: str | None, host: str | None) -> list[vim.HostSystem]:
    if bool(cluster) == bool(host):
        raise ToolError("Give either a cluster (every host in it) or a single host.")
    if host:
        return [find(vc, "host", host)]
    return list(find(vc, "cluster", cluster).host)


def _portgroup(ns: vim.host.NetworkSystem, name: str) -> Any:
    for pg in ns.networkInfo.portgroup or []:
        if pg.spec.name == name:
            return pg
    return None


def _partial_note(results: list[dict[str, Any]]) -> dict[str, Any]:
    failed = [r["host"] for r in results if r["result"] == "failed"]
    if not failed:
        return {}
    return {
        "note": f"Failed on {', '.join(failed)}; the other hosts were changed, "
        "so this port group now differs between hosts."
    }


def _check_vlan(vlan_id: int) -> None:
    if not 0 <= vlan_id <= 4095:
        raise ToolError("vlan_id must be between 0 and 4095.")
