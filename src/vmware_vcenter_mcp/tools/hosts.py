"""Details of a host, its networking, and a cluster."""

from __future__ import annotations

from typing import Any

from pyVmomi import vim

from ..connection import VCenter
from ..inventory import bytes_to_gb, find, iso, mb_to_gb
from ..safety import Access, ToolRegistrar


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.READ, title="Get host details")
    def get_host(host: str) -> dict[str, Any]:
        """Full details of one ESXi host: state, maintenance mode, version, hardware, current
        CPU/memory use, datastores, networks, and the VMs running on it.

        Args:
            host: host name or ID (e.g. host-12).
        """
        obj = find(vc, "host", host)
        s = obj.summary
        hw = s.hardware
        qs = s.quickStats
        rt = obj.runtime
        parent = obj.parent
        return {
            "name": obj.name,
            "id": obj._moId,
            "cluster": parent.name if isinstance(parent, vim.ClusterComputeResource) else None,
            "status": obj.overallStatus,
            "connection_state": rt.connectionState,
            "power_state": rt.powerState,
            "maintenance_mode": rt.inMaintenanceMode,
            "boot_time": iso(rt.bootTime),
            "uptime_seconds": qs.uptime,
            "version": s.config.product.fullName if s.config else None,
            "vendor": hw.vendor if hw else None,
            "model": hw.model if hw else None,
            "cpu_model": hw.cpuModel if hw else None,
            "cpu_sockets": hw.numCpuPkgs if hw else None,
            "cpu_cores": hw.numCpuCores if hw else None,
            "cpu_threads": hw.numCpuThreads if hw else None,
            "cpu_total_mhz": hw.numCpuCores * hw.cpuMhz if hw else None,
            "cpu_used_mhz": qs.overallCpuUsage,
            "memory_total_gb": bytes_to_gb(hw.memorySize) if hw else None,
            "memory_used_gb": mb_to_gb(qs.overallMemoryUsage),
            "datastores": [ds.name for ds in obj.datastore],
            "networks": [n.name for n in obj.network],
            "vms": sorted(vm.name for vm in obj.vm),
        }

    @tool(Access.READ, title="Get host networking")
    def get_host_networking(host: str) -> dict[str, Any]:
        """A host's standard vSwitches (uplinks, MTU), port groups (VLAN, vSwitch), physical NICs
        (link speed) and VMkernel adapters (IP, port group, MTU).

        Args:
            host: host name or ID.
        """
        obj = find(vc, "host", host)
        # The network system's live view; host.config.network can lag behind recent changes.
        net = obj.configManager.networkSystem.networkInfo
        if net is None:
            return {"host": obj.name, "vswitches": [], "portgroups": [], "physical_nics": [], "vmkernel": []}
        pnic_names = {p.key: p.device for p in net.pnic or []}
        return {
            "host": obj.name,
            "id": obj._moId,
            "vswitches": [
                {
                    "name": v.name,
                    "mtu": v.mtu,
                    "ports": v.numPorts,
                    "uplinks": [pnic_names.get(k, k) for k in v.pnic or []],
                    "portgroups": [pg.split("-", 2)[-1] for pg in v.portgroup or []],
                }
                for v in net.vswitch or []
            ],
            "portgroups": [
                {
                    "name": pg.spec.name,
                    "vswitch": pg.spec.vswitchName,
                    "vlan_id": pg.spec.vlanId,
                    "active_ports": len(pg.port or []),
                }
                for pg in net.portgroup or []
            ],
            "physical_nics": [
                {
                    "device": p.device,
                    "mac": p.mac,
                    "driver": p.driver,
                    "link_speed_mbps": p.linkSpeed.speedMb if p.linkSpeed else None,
                    "link_up": p.linkSpeed is not None,
                }
                for p in net.pnic or []
            ],
            "vmkernel": [
                {
                    "device": v.device,
                    "portgroup": v.portgroup or None,
                    "ip": v.spec.ip.ipAddress if v.spec.ip else None,
                    "netmask": v.spec.ip.subnetMask if v.spec.ip else None,
                    "dhcp": v.spec.ip.dhcp if v.spec.ip else None,
                    "mtu": v.spec.mtu,
                    "mac": v.spec.mac,
                }
                for v in net.vnic or []
            ],
        }

    @tool(Access.READ, title="Get cluster details")
    def get_cluster(cluster: str) -> dict[str, Any]:
        """Details of one cluster: hosts, capacity and use, HA settings (admission control, host
        monitoring) and DRS settings (automation level, migration threshold).

        Args:
            cluster: cluster name or ID (e.g. domain-c8).
        """
        obj = find(vc, "cluster", cluster)
        s = obj.summary
        cfg = obj.configurationEx
        das = cfg.dasConfig if cfg else None
        drs = cfg.drsConfig if cfg else None
        usage = getattr(s, "usageSummary", None)
        return {
            "name": obj.name,
            "id": obj._moId,
            "status": obj.overallStatus,
            "hosts": [
                {"name": h.name, "id": h._moId, "maintenance_mode": h.runtime.inMaintenanceMode}
                for h in obj.host
            ],
            "cpu_total_mhz": s.totalCpu,
            "cpu_used_mhz": usage.cpuDemandMhz if usage else None,
            "memory_total_gb": bytes_to_gb(s.totalMemory),
            "memory_used_gb": mb_to_gb(usage.memDemandMB) if usage else None,
            "vm_count": len(obj.resourcePool.vm) if obj.resourcePool else None,
            "datastores": [ds.name for ds in obj.datastore],
            "ha": {
                "enabled": das.enabled if das else None,
                "host_monitoring": das.hostMonitoring if das else None,
                "admission_control": das.admissionControlEnabled if das else None,
                "vm_monitoring": das.vmMonitoring if das else None,
            },
            "drs": {
                "enabled": drs.enabled if drs else None,
                "automation": drs.defaultVmBehavior if drs else None,
                "migration_threshold": drs.vmotionRate if drs else None,
            },
            "evc_mode": getattr(s, "currentEVCModeKey", None),
        }
