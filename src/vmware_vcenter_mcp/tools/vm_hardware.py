"""VM hardware: CPU, memory, notes, disks and network adapters."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pyVmomi import vim

from ..connection import VCenter
from ..inventory import fetch, find
from ..safety import Access, ToolRegistrar, require_confirmation
from ..tasks import wait_for_task

AdapterType = Literal["vmxnet3", "e1000e", "e1000"]

_ADAPTERS = {
    "vmxnet3": vim.vm.device.VirtualVmxnet3,
    "e1000e": vim.vm.device.VirtualE1000e,
    "e1000": vim.vm.device.VirtualE1000,
}

Dev = vim.vm.device.VirtualDeviceSpec


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.WRITE, title="Change VM CPU, memory or notes")
    def reconfigure_vm(
        vm: str,
        cpus: int | None = None,
        cores_per_socket: int | None = None,
        memory_gb: float | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Change a VM's CPU count, memory or notes. Adding CPU or memory to a running VM works only
        if hot-add is enabled on it; removing either needs the VM powered off.

        Args:
            vm: VM name or ID.
            cpus: new total vCPU count.
            cores_per_socket: cores per virtual socket (cpus must be a multiple of it).
            memory_gb: new memory size in GB (rounded to a multiple of 4 MB).
            notes: replace the VM's notes (annotation).
        """
        if all(v is None for v in (cpus, cores_per_socket, memory_gb, notes)):
            raise ToolError("Nothing to change: give cpus, cores_per_socket, memory_gb and/or notes.")
        obj = find(vc, "vm", vm)
        spec = vim.vm.ConfigSpec()
        changes: dict[str, Any] = {}
        if cpus is not None:
            spec.numCPUs = changes["cpus"] = cpus
        if cores_per_socket is not None:
            spec.numCoresPerSocket = changes["cores_per_socket"] = cores_per_socket
        if memory_gb is not None:
            mb = int(round(memory_gb * 1024 / 4)) * 4
            spec.memoryMB = mb
            changes["memory_mb"] = mb
        if notes is not None:
            spec.annotation = changes["notes"] = notes
        return {"vm": obj.name, "changes": changes, **wait_for_task(vc, obj.ReconfigVM_Task(spec=spec))}

    @tool(Access.WRITE, title="Add disk to VM")
    def add_vm_disk(
        vm: str, size_gb: float, thin: bool = True, datastore: str | None = None
    ) -> dict[str, Any]:
        """Add a new virtual disk to a VM, on its first SCSI controller with a free slot.

        Args:
            vm: VM name or ID.
            size_gb: disk size in GB.
            thin: thin provisioning (default true); false for thick (lazy zeroed).
            datastore: put the disk on this datastore (default: with the VM's other files).
        """
        obj = find(vc, "vm", vm)
        devices = fetch(vc, obj, ["config.hardware.device"]).get("config.hardware.device") or []
        controller, unit = _free_scsi_slot(devices)
        backing = vim.vm.device.VirtualDisk.FlatVer2BackingInfo(diskMode="persistent", thinProvisioned=thin)
        if datastore:
            ds = find(vc, "datastore", datastore)
            backing.fileName = f"[{ds.name}]"
            backing.datastore = ds
        disk = vim.vm.device.VirtualDisk(
            key=-101,
            controllerKey=controller.key,
            unitNumber=unit,
            capacityInKB=int(size_gb * 1024 * 1024),
            backing=backing,
        )
        change = Dev(operation=Dev.Operation.add, fileOperation=Dev.FileOperation.create, device=disk)
        result = wait_for_task(vc, obj.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change])))
        return {
            "vm": obj.name,
            "size_gb": size_gb,
            "controller": controller.deviceInfo.label,
            "unit": unit,
            **result,
        }

    @tool(Access.WRITE, title="Grow VM disk")
    def extend_vm_disk(vm: str, disk: str, new_size_gb: float) -> dict[str, Any]:
        """Make a VM's disk bigger. Disks can't be shrunk. You still need to grow the partition and
        file system inside the guest afterwards. Not possible while the VM has snapshots.

        Args:
            vm: VM name or ID.
            disk: disk label, e.g. "Hard disk 1" (see get_vm).
            new_size_gb: new size in GB; must be larger than the current size.
        """
        obj = find(vc, "vm", vm)
        dev = _find_device(vc, obj, disk, vim.vm.device.VirtualDisk)
        current_gb = dev.capacityInKB / 1024 / 1024
        if new_size_gb <= current_gb:
            raise ToolError(f"{disk} is already {current_gb:.1f} GB; disks can only grow.")
        dev.capacityInKB = int(new_size_gb * 1024 * 1024)
        dev.capacityInBytes = dev.capacityInKB * 1024
        change = Dev(operation=Dev.Operation.edit, device=dev)
        result = wait_for_task(vc, obj.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change])))
        return {
            "vm": obj.name,
            "disk": disk,
            "old_size_gb": round(current_gb, 1),
            "new_size_gb": new_size_gb,
            **result,
        }

    @tool(Access.DESTRUCTIVE, title="Remove disk from VM")
    def remove_vm_disk(
        vm: str, disk: str, delete_file: bool = False, confirm: bool = False
    ) -> dict[str, Any]:
        """Detach a disk from a VM. With delete_file=true its .vmdk file is also deleted and the data is gone.

        Args:
            vm: VM name or ID.
            disk: disk label, e.g. "Hard disk 2".
            delete_file: also delete the disk file from the datastore.
            confirm: must be true to actually do it.
        """
        obj = find(vc, "vm", vm)
        dev = _find_device(vc, obj, disk, vim.vm.device.VirtualDisk)
        size = dev.capacityInKB / 1024 / 1024
        what = f"detach {disk} ({size:.1f} GB) from VM {obj.name}"
        if delete_file:
            what += f" and permanently delete its file {getattr(dev.backing, 'fileName', '')}"
        require_confirmation(confirm, what)
        change = Dev(operation=Dev.Operation.remove, device=dev)
        if delete_file:
            change.fileOperation = Dev.FileOperation.destroy
        result = wait_for_task(vc, obj.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change])))
        return {"vm": obj.name, "removed": disk, "file_deleted": delete_file, **result}

    @tool(Access.WRITE, title="Add network adapter to VM")
    def add_vm_nic(
        vm: str, network: str, adapter_type: AdapterType = "vmxnet3", connected: bool = True
    ) -> dict[str, Any]:
        """Add a network adapter to a VM, attached to a port group.

        Args:
            vm: VM name or ID.
            network: port group name or ID (standard or distributed).
            adapter_type: vmxnet3 (default, best performance; needs VMware Tools drivers), e1000e or e1000.
            connected: connect it now (and at power on).
        """
        obj = find(vc, "vm", vm)
        net = find(vc, "network", network)
        nic = _ADAPTERS[adapter_type](
            key=-102,
            backing=_nic_backing(net),
            connectable=vim.vm.device.VirtualDevice.ConnectInfo(
                startConnected=connected, connected=connected, allowGuestControl=True
            ),
        )
        change = Dev(operation=Dev.Operation.add, device=nic)
        result = wait_for_task(vc, obj.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change])))
        return {"vm": obj.name, "network": net.name, "adapter_type": adapter_type, **result}

    @tool(Access.DESTRUCTIVE, title="Move VM network adapter to another network")
    def set_vm_nic_network(
        vm: str, nic: str, network: str, connected: bool | None = None, confirm: bool = False
    ) -> dict[str, Any]:
        """Move a VM's network adapter to another port group, and/or connect or disconnect it.
        The VM loses connectivity on its old network.

        Args:
            vm: VM name or ID.
            nic: adapter label, e.g. "Network adapter 1" (see get_vm).
            network: port group name or ID to move it to.
            connected: true to connect, false to disconnect; default leaves it as it is.
            confirm: must be true to actually do it.
        """
        obj = find(vc, "vm", vm)
        dev = _find_device(vc, obj, nic, vim.vm.device.VirtualEthernetCard)
        net = find(vc, "network", network)
        what = f"move {nic} of VM {obj.name} to network {net.name}"
        if connected is not None:
            what += " and connect it" if connected else " and disconnect it"
        require_confirmation(confirm, what + "; the VM loses its current network connection on that adapter")
        dev.backing = _nic_backing(net)
        if connected is not None:
            dev.connectable.connected = connected
            dev.connectable.startConnected = connected
        change = Dev(operation=Dev.Operation.edit, device=dev)
        result = wait_for_task(vc, obj.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change])))
        return {"vm": obj.name, "nic": nic, "network": net.name, **result}

    @tool(Access.DESTRUCTIVE, title="Remove network adapter from VM")
    def remove_vm_nic(vm: str, nic: str, confirm: bool = False) -> dict[str, Any]:
        """Remove a network adapter from a VM.

        Args:
            vm: VM name or ID.
            nic: adapter label, e.g. "Network adapter 2".
            confirm: must be true to actually do it.
        """
        obj = find(vc, "vm", vm)
        dev = _find_device(vc, obj, nic, vim.vm.device.VirtualEthernetCard)
        require_confirmation(confirm, f"remove {nic} (MAC {dev.macAddress}) from VM {obj.name}")
        change = Dev(operation=Dev.Operation.remove, device=dev)
        result = wait_for_task(vc, obj.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change])))
        return {"vm": obj.name, "removed": nic, **result}


def _find_device(vc: VCenter, obj: vim.VirtualMachine, label: str, kind: type) -> Any:
    devices = [
        d
        for d in fetch(vc, obj, ["config.hardware.device"]).get("config.hardware.device") or []
        if isinstance(d, kind)
    ]
    for d in devices:
        if d.deviceInfo and d.deviceInfo.label.lower() == label.strip().lower():
            return d
    labels = ", ".join(d.deviceInfo.label for d in devices if d.deviceInfo)
    raise ToolError(f"VM {obj.name} has no device {label!r}. It has: {labels or 'none'}")


def _free_scsi_slot(devices: list[Any]) -> tuple[Any, int]:
    controllers = [d for d in devices if isinstance(d, vim.vm.device.VirtualSCSIController)]
    if not controllers:
        raise ToolError("The VM has no SCSI controller to attach a disk to.")
    for ctrl in sorted(controllers, key=lambda c: c.busNumber):
        used = {d.unitNumber for d in devices if getattr(d, "controllerKey", None) == ctrl.key}
        used.add(ctrl.scsiCtlrUnitNumber if ctrl.scsiCtlrUnitNumber is not None else 7)
        for unit in range(16):
            if unit not in used:
                return ctrl, unit
    raise ToolError("Every SCSI controller on this VM is full.")


def _nic_backing(net: Any) -> Any:
    if isinstance(net, vim.dvs.DistributedVirtualPortgroup):
        return vim.vm.device.VirtualEthernetCard.DistributedVirtualPortBackingInfo(
            port=vim.dvs.PortConnection(
                portgroupKey=net.key, switchUuid=net.config.distributedVirtualSwitch.uuid
            )
        )
    return vim.vm.device.VirtualEthernetCard.NetworkBackingInfo(deviceName=net.name, network=net)
