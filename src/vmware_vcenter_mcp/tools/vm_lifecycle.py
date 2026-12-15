"""VM lifecycle: clone / deploy from template, rename, templates, migrate, delete."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pyVmomi import vim

from ..connection import VCenter
from ..inventory import fetch, find
from ..safety import Access, ToolRegistrar, require_confirmation
from ..tasks import wait_for_task


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.WRITE, title="Clone VM or deploy from template")
    def clone_vm(
        source: str,
        name: str,
        cluster: str | None = None,
        host: str | None = None,
        resource_pool: str | None = None,
        datastore: str | None = None,
        folder: str | None = None,
        power_on: bool = False,
        as_template: bool = False,
        thin_provision: bool | None = None,
        customization_spec: str | None = None,
    ) -> dict[str, Any]:
        """Create a new VM by copying a VM or a template (this is also how you deploy from a
        template). Placement defaults to the source's folder, datastore and resource pool; a
        template has no resource pool, so give a cluster, host or resource pool for it.

        Args:
            source: VM or template name or ID to copy.
            name: name of the new VM.
            cluster: run it in this cluster (DRS picks the host if host is not given).
            host: run it on this host.
            resource_pool: put it in this resource pool.
            datastore: store its files here (default: same as the source).
            folder: VM folder name or ID (default: the source's folder).
            power_on: power on the new VM when done.
            as_template: create a template instead of a VM.
            thin_provision: true for thin disks, false for thick; default keeps the source's format.
            customization_spec: name of a saved guest customization spec (sets hostname, IP, etc.).
        """
        src = find(vc, "vm", source)
        p = fetch(vc, src, ["parent", "resourcePool", "config.template"])
        pool, host_obj = _placement(vc, cluster, host, resource_pool, default_pool=p.get("resourcePool"))
        if pool is None and not as_template:
            raise ToolError(
                f"{src.name} is a template: give a cluster, host or resource_pool for the new VM."
            )
        relocate = vim.vm.RelocateSpec(pool=pool, host=host_obj)
        if datastore:
            relocate.datastore = find(vc, "datastore", datastore)
        if thin_provision is not None:
            relocate.transform = "sparse" if thin_provision else "flat"
        spec = vim.vm.CloneSpec(location=relocate, powerOn=power_on, template=as_template)
        if customization_spec:
            mgr = vc.content.customizationSpecManager
            if not mgr.DoesCustomizationSpecExist(customization_spec):
                raise ToolError(f"No guest customization spec named {customization_spec!r}")
            spec.customization = mgr.GetCustomizationSpec(customization_spec).spec
        target_folder = find(vc, "folder", folder) if folder else p.get("parent")
        result = wait_for_task(vc, src.CloneVM_Task(folder=target_folder, name=name, spec=spec))
        return {"source": src.name, "name": name, **result}

    @tool(Access.WRITE, title="Rename VM")
    def rename_vm(vm: str, new_name: str) -> dict[str, Any]:
        """Rename a VM or template in the inventory (its files on the datastore keep their names).

        Args:
            vm: VM name or ID.
            new_name: the new name.
        """
        obj = find(vc, "vm", vm)
        old = obj.name
        return {"old_name": old, "new_name": new_name, **wait_for_task(vc, obj.Rename_Task(newName=new_name))}

    @tool(Access.WRITE, title="Convert VM to template")
    def convert_vm_to_template(vm: str) -> dict[str, Any]:
        """Turn a powered-off VM into a template (convert_template_to_vm turns it back).

        Args:
            vm: VM name or ID.
        """
        obj = find(vc, "vm", vm)
        p = fetch(vc, obj, ["runtime.powerState", "config.template"])
        if p.get("config.template"):
            return {"vm": obj.name, "note": "Already a template."}
        if p.get("runtime.powerState") != "poweredOff":
            raise ToolError(f"{obj.name} must be powered off first.")
        obj.MarkAsTemplate()
        return {"vm": obj.name, "template": True}

    @tool(Access.WRITE, title="Convert template to VM")
    def convert_template_to_vm(
        template: str, cluster: str | None = None, host: str | None = None, resource_pool: str | None = None
    ) -> dict[str, Any]:
        """Turn a template back into a VM. Give a cluster, host or resource pool for it to run in.

        Args:
            template: template name or ID.
            cluster: cluster to run it in.
            host: host to run it on.
            resource_pool: resource pool to put it in.
        """
        obj = find(vc, "vm", template)
        if not fetch(vc, obj, ["config.template"]).get("config.template"):
            return {"vm": obj.name, "note": "Already a VM, not a template."}
        pool, host_obj = _placement(vc, cluster, host, resource_pool, default_pool=None)
        if pool is None:
            raise ToolError("Give a cluster, host or resource_pool for the VM to run in.")
        obj.MarkAsVirtualMachine(pool=pool, host=host_obj)
        return {"vm": obj.name, "template": False}

    @tool(Access.WRITE, title="Migrate VM")
    def migrate_vm(
        vm: str,
        host: str | None = None,
        cluster: str | None = None,
        datastore: str | None = None,
        resource_pool: str | None = None,
    ) -> dict[str, Any]:
        """Move a VM to another host (vMotion), datastore (Storage vMotion), or both, while it runs.

        Args:
            vm: VM name or ID.
            host: destination host.
            cluster: destination cluster (DRS picks the host if host is not given).
            datastore: destination datastore for all of the VM's files.
            resource_pool: destination resource pool.
        """
        if not any([host, cluster, datastore, resource_pool]):
            raise ToolError("Say where to move it: host, cluster, datastore and/or resource_pool.")
        obj = find(vc, "vm", vm)
        spec = vim.vm.RelocateSpec()
        if host or cluster or resource_pool:
            pool, host_obj = _placement(vc, cluster, host, resource_pool, default_pool=None)
            spec.pool, spec.host = pool, host_obj
        if datastore:
            spec.datastore = find(vc, "datastore", datastore)
        result = wait_for_task(vc, obj.RelocateVM_Task(spec=spec))
        p = fetch(vc, obj, ["runtime.host", "datastore"])
        h = p.get("runtime.host")
        return {
            "vm": obj.name,
            **result,
            "now_on_host": h.name if h is not None else None,
            "now_on_datastores": [d.name for d in p.get("datastore") or []],
        }

    @tool(Access.DESTRUCTIVE, title="Delete VM")
    def delete_vm(vm: str, confirm: bool = False) -> dict[str, Any]:
        """Permanently delete a powered-off VM or template, with its disks and files. This can't be undone.

        Args:
            vm: VM or template name or ID.
            confirm: must be true to actually do it.
        """
        obj = find(vc, "vm", vm)
        p = fetch(vc, obj, ["runtime.powerState", "config.template", "summary.storage.committed"])
        if p.get("runtime.powerState") != "poweredOff":
            raise ToolError(
                f"{obj.name} is {p.get('runtime.powerState')}. Power it off first with power_off_vm."
            )
        kind = "template" if p.get("config.template") else "VM"
        size = (p.get("summary.storage.committed") or 0) / 1024**3
        require_confirmation(
            confirm,
            f"permanently delete {kind} {obj.name} ({obj._moId}) and its files ({size:.1f} GB); "
            "this can't be undone",
        )
        name = obj.name
        return {"deleted": name, **wait_for_task(vc, obj.Destroy_Task())}


def _placement(
    vc: VCenter, cluster: str | None, host: str | None, resource_pool: str | None, default_pool: Any
) -> tuple[Any, Any]:
    """Work out the resource pool (and optional host) for a VM from what the caller gave."""
    host_obj = find(vc, "host", host) if host else None
    if resource_pool:
        return find(vc, "resource_pool", resource_pool), host_obj
    if cluster:
        return find(vc, "cluster", cluster).resourcePool, host_obj
    if host_obj is not None:
        return host_obj.parent.resourcePool, host_obj
    return default_pool, None
