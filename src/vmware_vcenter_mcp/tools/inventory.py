"""Inventory listings: datacenters, clusters, hosts, VMs, templates, datastores, networks, pools."""

from __future__ import annotations

from typing import Any, Literal

from pyVmomi import vim

from ..connection import VCenter
from ..inventory import bytes_to_gb, collect, find, mb_to_gb, names_by_moid
from ..safety import Access, ToolRegistrar

PowerState = Literal["poweredOn", "poweredOff", "suspended"]

_VM_PROPS = [
    "name",
    "config.template",
    "runtime.powerState",
    "runtime.host",
    "summary.config.numCpu",
    "summary.config.memorySizeMB",
    "summary.config.guestFullName",
    "guest.ipAddress",
    "guest.toolsRunningStatus",
    "summary.storage.committed",
]


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.READ, title="List datacenters")
    def list_datacenters() -> dict[str, Any]:
        """List the datacenters in this vCenter."""
        return {
            "datacenters": [
                {"name": r.get("name"), "id": r["moid"], "status": r.get("overallStatus")}
                for r in collect(vc, vim.Datacenter, ["name", "overallStatus"])
            ]
        }

    @tool(Access.READ, title="List clusters")
    def list_clusters(datacenter: str | None = None) -> dict[str, Any]:
        """List clusters with host counts, total and used CPU/memory, and whether HA and DRS are on.

        Args:
            datacenter: only clusters in this datacenter (name or ID).
        """
        container = find(vc, "datacenter", datacenter) if datacenter else None
        rows = collect(
            vc,
            vim.ClusterComputeResource,
            [
                "name",
                "summary",
                "configuration.dasConfig.enabled",
                "configuration.drsConfig",
                "overallStatus",
            ],
            container,
        )
        out = []
        for r in rows:
            s = r.get("summary")
            drs = r.get("configuration.drsConfig")
            out.append(
                {
                    "name": r.get("name"),
                    "id": r["moid"],
                    "status": r.get("overallStatus"),
                    "hosts": s.numHosts if s else None,
                    "hosts_available": s.numEffectiveHosts if s else None,
                    "cpu_total_mhz": s.totalCpu if s else None,
                    "memory_total_gb": bytes_to_gb(s.totalMemory) if s else None,
                    "ha_enabled": r.get("configuration.dasConfig.enabled"),
                    "drs_enabled": drs.enabled if drs else None,
                    "drs_automation": drs.defaultVmBehavior if drs else None,
                }
            )
        return {"clusters": out}

    @tool(Access.READ, title="List hosts")
    def list_hosts(cluster: str | None = None) -> dict[str, Any]:
        """List ESXi hosts with state, maintenance mode, version, hardware, current CPU/memory use
        and VM count.

        Args:
            cluster: only hosts in this cluster (name or ID).
        """
        container = find(vc, "cluster", cluster) if cluster else None
        parents = names_by_moid(vc, vim.ComputeResource)
        rows = collect(
            vc,
            vim.HostSystem,
            [
                "name",
                "parent",
                "overallStatus",
                "runtime.connectionState",
                "runtime.powerState",
                "runtime.inMaintenanceMode",
                "summary.config.product.fullName",
                "summary.hardware",
                "summary.quickStats.overallCpuUsage",
                "summary.quickStats.overallMemoryUsage",
                "vm",
            ],
            container,
        )
        out = []
        for r in rows:
            hw = r.get("summary.hardware")
            parent = r.get("parent")
            is_cluster = isinstance(parent, vim.ClusterComputeResource)
            out.append(
                {
                    "name": r.get("name"),
                    "id": r["moid"],
                    "cluster": parents.get(parent._moId) if parent is not None and is_cluster else None,
                    "status": r.get("overallStatus"),
                    "connection_state": r.get("runtime.connectionState"),
                    "power_state": r.get("runtime.powerState"),
                    "maintenance_mode": r.get("runtime.inMaintenanceMode"),
                    "version": r.get("summary.config.product.fullName"),
                    "cpu_model": hw.cpuModel if hw else None,
                    "cpu_cores": hw.numCpuCores if hw else None,
                    "cpu_total_mhz": hw.numCpuCores * hw.cpuMhz if hw else None,
                    "cpu_used_mhz": r.get("summary.quickStats.overallCpuUsage"),
                    "memory_total_gb": bytes_to_gb(hw.memorySize) if hw else None,
                    "memory_used_gb": mb_to_gb(r.get("summary.quickStats.overallMemoryUsage")),
                    "vm_count": len(r.get("vm") or []),
                }
            )
        return {"hosts": out}

    @tool(Access.READ, title="List VMs")
    def list_vms(
        name_contains: str | None = None,
        cluster: str | None = None,
        host: str | None = None,
        power_state: PowerState | None = None,
        include_templates: bool = False,
        limit: int = 200,
    ) -> dict[str, Any]:
        """List virtual machines with power state, CPU, memory, guest OS, IP address and host.
        Use get_vm for full details of one VM.

        Args:
            name_contains: case-insensitive filter on the VM name.
            cluster: only VMs in this cluster (name or ID).
            host: only VMs on this host (name or ID).
            power_state: poweredOn, poweredOff or suspended.
            include_templates: also list templates (default false; see list_templates).
            limit: maximum number of VMs returned (default 200).
        """
        return _list_vms(
            vc, name_contains, cluster, host, power_state, templates=include_templates, limit=limit
        )

    @tool(Access.READ, title="List templates")
    def list_templates(name_contains: str | None = None) -> dict[str, Any]:
        """List VM templates, which can be cloned into new VMs.

        Args:
            name_contains: case-insensitive filter on the template name.
        """
        return _list_vms(vc, name_contains, None, None, None, templates="only", limit=500)

    @tool(Access.READ, title="List datastores")
    def list_datastores(datacenter: str | None = None) -> dict[str, Any]:
        """List datastores with type (NFS, VMFS...), capacity, free space, and how many hosts and
        VMs use each.

        Args:
            datacenter: only datastores in this datacenter (name or ID).
        """
        container = find(vc, "datacenter", datacenter) if datacenter else None
        rows = collect(vc, vim.Datastore, ["name", "summary", "host", "vm", "overallStatus"], container)
        out = []
        for r in rows:
            s = r.get("summary")
            cap, free = (s.capacity, s.freeSpace) if s else (None, None)
            out.append(
                {
                    "name": r.get("name"),
                    "id": r["moid"],
                    "type": s.type if s else None,
                    "status": r.get("overallStatus"),
                    "accessible": s.accessible if s else None,
                    "maintenance_mode": s.maintenanceMode if s else None,
                    "capacity_gb": bytes_to_gb(cap),
                    "free_gb": bytes_to_gb(free),
                    "free_percent": round(100 * free / cap, 1) if cap else None,
                    "provisioned_gb": bytes_to_gb(cap - free + (s.uncommitted or 0)) if s and cap else None,
                    "url": s.url if s else None,
                    "host_count": len(r.get("host") or []),
                    "vm_count": len(r.get("vm") or []),
                }
            )
        return {"datastores": out}

    @tool(Access.READ, title="List networks")
    def list_networks(datacenter: str | None = None) -> dict[str, Any]:
        """List VM networks: standard-switch port groups and distributed port groups, with how many
        hosts and VMs use each. For VLANs and vSwitches of a host, use get_host_networking.

        Args:
            datacenter: only networks in this datacenter (name or ID).
        """
        container = find(vc, "datacenter", datacenter) if datacenter else None
        rows = collect(vc, vim.Network, ["name", "host", "vm", "summary.accessible"], container)
        return {
            "networks": [
                {
                    "name": r.get("name"),
                    "id": r["moid"],
                    "type": "distributed_portgroup"
                    if isinstance(r["_obj"], vim.dvs.DistributedVirtualPortgroup)
                    else "standard_portgroup",
                    "accessible": r.get("summary.accessible"),
                    "host_count": len(r.get("host") or []),
                    "vm_count": len(r.get("vm") or []),
                }
                for r in rows
            ]
        }

    @tool(Access.READ, title="List resource pools")
    def list_resource_pools(cluster: str | None = None) -> dict[str, Any]:
        """List resource pools with their CPU and memory reservations, limits and shares.

        Args:
            cluster: only pools in this cluster (name or ID).
        """
        container = find(vc, "cluster", cluster) if cluster else None
        owners = names_by_moid(vc, vim.ComputeResource)
        rows = collect(vc, vim.ResourcePool, ["name", "owner", "parent", "config", "vm"], container)
        out = []
        for r in rows:
            if isinstance(r["_obj"], vim.VirtualApp):
                continue
            cfg = r.get("config")
            parent = r.get("parent")
            out.append(
                {
                    "name": r.get("name"),
                    "id": r["moid"],
                    "owner": owners.get(r["owner"]._moId) if r.get("owner") is not None else None,
                    "is_root": isinstance(parent, vim.ComputeResource),
                    "cpu": _alloc(cfg.cpuAllocation, "mhz") if cfg else None,
                    "memory": _alloc(cfg.memoryAllocation, "mb") if cfg else None,
                    "vm_count": len(r.get("vm") or []),
                }
            )
        return {"resource_pools": out}


def _alloc(a: Any, unit: str) -> dict[str, Any]:
    return {
        f"reservation_{unit}": a.reservation,
        f"limit_{unit}": None if a.limit in (None, -1) else a.limit,
        "expandable_reservation": a.expandableReservation,
        "shares": a.shares.level if a.shares else None,
    }


def _list_vms(
    vc: VCenter,
    name_contains: str | None,
    cluster: str | None,
    host: str | None,
    power_state: str | None,
    *,
    templates: bool | Literal["only"],
    limit: int,
) -> dict[str, Any]:
    container = None
    if host:
        container = find(vc, "host", host)
    elif cluster:
        container = find(vc, "cluster", cluster)
    hosts = names_by_moid(vc, vim.HostSystem)
    rows = collect(vc, vim.VirtualMachine, _VM_PROPS, container)
    needle = name_contains.lower() if name_contains else None
    vms = []
    for r in rows:
        is_template = bool(r.get("config.template"))
        if templates == "only" and not is_template:
            continue
        if not templates and is_template:
            continue
        if needle and needle not in (r.get("name") or "").lower():
            continue
        if power_state and r.get("runtime.powerState") != power_state:
            continue
        h = r.get("runtime.host")
        vms.append(
            {
                "name": r.get("name"),
                "id": r["moid"],
                "power_state": r.get("runtime.powerState"),
                "template": is_template,
                "cpus": r.get("summary.config.numCpu"),
                "memory_gb": mb_to_gb(r.get("summary.config.memorySizeMB")),
                "guest_os": r.get("summary.config.guestFullName"),
                "ip_address": r.get("guest.ipAddress"),
                "tools": r.get("guest.toolsRunningStatus"),
                "host": hosts.get(h._moId) if h is not None else None,
                "used_storage_gb": bytes_to_gb(r.get("summary.storage.committed")),
            }
        )
    vms.sort(key=lambda v: (v["name"] or "").lower())
    limit = max(1, limit)
    return {"total": len(vms), "returned": min(limit, len(vms)), "vms": vms[:limit]}
