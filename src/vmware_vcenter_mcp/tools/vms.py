"""Details of a single VM and its snapshots."""

from __future__ import annotations

from typing import Any

from pyVmomi import vim

from ..connection import VCenter
from ..inventory import bytes_to_gb, fetch, find, iso, mb_to_gb, path_of
from ..safety import Access, ToolRegistrar


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.READ, title="Get VM details")
    def get_vm(vm: str) -> dict[str, Any]:
        """Full details of one VM: hardware, disks, network adapters, guest OS and IPs, VMware
        Tools, host, datastores, snapshots count, current CPU/memory use, and notes.

        Args:
            vm: VM name or ID (e.g. vm-42).
        """
        obj = find(vc, "vm", vm)
        return vm_details(vc, obj)

    @tool(Access.READ, title="List VM snapshots")
    def list_vm_snapshots(vm: str) -> dict[str, Any]:
        """List a VM's snapshots as a flat list, oldest first, with their parent, creation time,
        whether memory was included, and which one is current.

        Args:
            vm: VM name or ID.
        """
        obj = find(vc, "vm", vm)
        return {"vm": obj.name, "id": obj._moId, "snapshots": snapshot_list(vc, obj)}


_VM_DETAIL_PROPS = [
    "name",
    "overallStatus",
    "resourcePool",
    "datastore",
    "network",
    "snapshot",
    "config.template",
    "config.guestFullName",
    "config.version",
    "config.hardware.numCPU",
    "config.hardware.numCoresPerSocket",
    "config.hardware.memoryMB",
    "config.hardware.device",
    "config.cpuHotAddEnabled",
    "config.memoryHotAddEnabled",
    "config.firmware",
    "config.uuid",
    "config.instanceUuid",
    "config.annotation",
    "runtime.powerState",
    "runtime.connectionState",
    "runtime.bootTime",
    "runtime.host",
    "summary.quickStats.uptimeSeconds",
    "summary.quickStats.overallCpuUsage",
    "summary.quickStats.guestMemoryUsage",
    "summary.storage.committed",
    "summary.storage.uncommitted",
    "guest.guestFullName",
    "guest.hostName",
    "guest.ipAddress",
    "guest.net",
    "guest.toolsRunningStatus",
    "guest.toolsVersionStatus2",
]


def vm_details(vc: VCenter, obj: vim.VirtualMachine) -> dict[str, Any]:
    p = fetch(vc, obj, _VM_DETAIL_PROPS)
    host = p.get("runtime.host")
    cluster = host.parent if host is not None else None
    networks = {
        n.key: n.name for n in p.get("network") or [] if isinstance(n, vim.dvs.DistributedVirtualPortgroup)
    }

    disks = []
    nics = []
    for d in p.get("config.hardware.device") or []:
        if isinstance(d, vim.vm.device.VirtualDisk):
            backing = d.backing
            disks.append(
                {
                    "label": d.deviceInfo.label if d.deviceInfo else None,
                    "capacity_gb": bytes_to_gb(d.capacityInBytes),
                    "file": getattr(backing, "fileName", None),
                    "thin": getattr(backing, "thinProvisioned", None),
                    "mode": getattr(backing, "diskMode", None),
                }
            )
        elif isinstance(d, vim.vm.device.VirtualEthernetCard):
            backing = d.backing
            if isinstance(backing, vim.vm.device.VirtualEthernetCard.DistributedVirtualPortBackingInfo):
                key = backing.port.portgroupKey
                network = networks.get(key, key)
            else:
                network = getattr(backing, "deviceName", None)
            nics.append(
                {
                    "label": d.deviceInfo.label if d.deviceInfo else None,
                    "type": type(d).__name__.rsplit(".", 1)[-1],
                    "network": network,
                    "mac": d.macAddress,
                    "connected": d.connectable.connected if d.connectable else None,
                    "start_connected": d.connectable.startConnected if d.connectable else None,
                }
            )

    ips = [ip for n in p.get("guest.net") or [] for ip in n.ipAddress or []]
    committed = p.get("summary.storage.committed")
    uncommitted = p.get("summary.storage.uncommitted")
    snapshots = _flatten_snapshots(p.get("snapshot"))
    pool = p.get("resourcePool")

    return {
        "name": p.get("name"),
        "id": obj._moId,
        "path": path_of(vc, obj),
        "template": p.get("config.template"),
        "power_state": p.get("runtime.powerState"),
        "connection_state": p.get("runtime.connectionState"),
        "boot_time": iso(p.get("runtime.bootTime")),
        "uptime_seconds": p.get("summary.quickStats.uptimeSeconds"),
        "host": host.name if host is not None else None,
        "cluster": cluster.name if isinstance(cluster, vim.ClusterComputeResource) else None,
        "resource_pool": pool.name if pool is not None else None,
        "guest_os_configured": p.get("config.guestFullName"),
        "guest_os_running": p.get("guest.guestFullName"),
        "hostname": p.get("guest.hostName"),
        "ip_address": p.get("guest.ipAddress"),
        "ip_addresses": ips,
        "tools_status": p.get("guest.toolsRunningStatus"),
        "tools_version_status": p.get("guest.toolsVersionStatus2"),
        "hardware_version": p.get("config.version"),
        "cpus": p.get("config.hardware.numCPU"),
        "cores_per_socket": p.get("config.hardware.numCoresPerSocket"),
        "memory_gb": mb_to_gb(p.get("config.hardware.memoryMB")),
        "cpu_hot_add": p.get("config.cpuHotAddEnabled"),
        "memory_hot_add": p.get("config.memoryHotAddEnabled"),
        "firmware": p.get("config.firmware"),
        "cpu_used_mhz": p.get("summary.quickStats.overallCpuUsage"),
        "memory_active_gb": mb_to_gb(p.get("summary.quickStats.guestMemoryUsage")),
        "storage_used_gb": bytes_to_gb(committed),
        "storage_provisioned_gb": bytes_to_gb((committed or 0) + (uncommitted or 0))
        if committed is not None
        else None,
        "disks": disks,
        "nics": nics,
        "datastores": [ds.name for ds in p.get("datastore") or []],
        "snapshot_count": len(snapshots),
        "uuid": p.get("config.uuid"),
        "instance_uuid": p.get("config.instanceUuid"),
        "notes": p.get("config.annotation") or None,
        "overall_status": p.get("overallStatus"),
    }


def snapshot_list(vc: VCenter, obj: vim.VirtualMachine) -> list[dict[str, Any]]:
    return _flatten_snapshots(fetch(vc, obj, ["snapshot"]).get("snapshot"))


def _flatten_snapshots(snap: Any) -> list[dict[str, Any]]:
    if snap is None:
        return []
    current = snap.currentSnapshot._moId if snap.currentSnapshot is not None else None
    out: list[dict[str, Any]] = []

    def walk(trees: list[Any], parent: str | None) -> None:
        for t in trees or []:
            out.append(
                {
                    "name": t.name,
                    "id": t.snapshot._moId,
                    "description": t.description or None,
                    "created": iso(t.createTime),
                    "power_state": t.state,
                    "includes_memory": t.state == "poweredOn",
                    "quiesced": t.quiesced,
                    "parent": parent,
                    "current": t.snapshot._moId == current,
                }
            )
            walk(t.childSnapshotList, t.name)

    walk(snap.rootSnapshotList, None)
    out.sort(key=lambda s: s["created"] or "")
    return out
