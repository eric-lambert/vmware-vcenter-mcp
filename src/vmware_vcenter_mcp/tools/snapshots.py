"""VM snapshots: create, revert, delete."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pyVmomi import vim

from ..connection import VCenter
from ..inventory import fetch, find
from ..safety import Access, ToolRegistrar, require_confirmation
from ..tasks import wait_for_task


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.WRITE, title="Create VM snapshot")
    def create_vm_snapshot(
        vm: str, name: str, description: str = "", include_memory: bool = False, quiesce: bool = False
    ) -> dict[str, Any]:
        """Take a snapshot of a VM.

        Tip: snapshots are not backups, and they slow the VM down and grow over time. Delete them
        once you no longer need them.

        Args:
            vm: VM name or ID.
            name: snapshot name.
            description: optional description.
            include_memory: also save the running memory, so a revert resumes the VM exactly (slower).
            quiesce: ask VMware Tools to flush the guest file system first (ignored with include_memory).
        """
        obj = find(vc, "vm", vm)
        task = obj.CreateSnapshot_Task(
            name=name, description=description, memory=include_memory, quiesce=quiesce and not include_memory
        )
        result = wait_for_task(vc, task)
        return {"vm": obj.name, "snapshot": name, **result}

    @tool(Access.DESTRUCTIVE, title="Revert VM to snapshot")
    def revert_vm_snapshot(vm: str, snapshot: str | None = None, confirm: bool = False) -> dict[str, Any]:
        """Revert a VM to a snapshot. Every change made since that snapshot is lost.

        Args:
            vm: VM name or ID.
            snapshot: snapshot name or ID; defaults to the current snapshot.
            confirm: must be true to actually do it.
        """
        obj = find(vc, "vm", vm)
        snap_obj, snap_name = _find_snapshot(vc, obj, snapshot)
        require_confirmation(
            confirm, f"revert VM {obj.name} to snapshot {snap_name!r}, losing every change made since then"
        )
        return {"vm": obj.name, "snapshot": snap_name, **wait_for_task(vc, snap_obj.RevertToSnapshot_Task())}

    @tool(Access.DESTRUCTIVE, title="Delete VM snapshot")
    def delete_vm_snapshot(
        vm: str, snapshot: str, include_children: bool = False, confirm: bool = False
    ) -> dict[str, Any]:
        """Delete a snapshot. The VM keeps its current state; you just can't go back to that
        point any more. Deleting a large snapshot can take a while (its changes are merged).

        Args:
            vm: VM name or ID.
            snapshot: snapshot name or ID.
            include_children: also delete every snapshot taken after it on the same branch.
            confirm: must be true to actually do it.
        """
        obj = find(vc, "vm", vm)
        snap_obj, snap_name = _find_snapshot(vc, obj, snapshot)
        extra = " and all of its child snapshots" if include_children else ""
        require_confirmation(confirm, f"delete snapshot {snap_name!r}{extra} of VM {obj.name}")
        task = snap_obj.RemoveSnapshot_Task(removeChildren=include_children)
        return {"vm": obj.name, "snapshot": snap_name, **wait_for_task(vc, task)}

    @tool(Access.DESTRUCTIVE, title="Delete all VM snapshots")
    def delete_all_vm_snapshots(vm: str, confirm: bool = False) -> dict[str, Any]:
        """Delete every snapshot of a VM and merge them into its disks.

        Args:
            vm: VM name or ID.
            confirm: must be true to actually do it.
        """
        obj = find(vc, "vm", vm)
        count = len(_all_snapshots(fetch(vc, obj, ["snapshot"]).get("snapshot")))
        if count == 0:
            return {"vm": obj.name, "note": "The VM has no snapshots."}
        require_confirmation(confirm, f"delete all {count} snapshot(s) of VM {obj.name}")
        return {"vm": obj.name, "deleted": count, **wait_for_task(vc, obj.RemoveAllSnapshots_Task())}


def _all_snapshots(info: Any) -> list[Any]:
    out: list[Any] = []

    def walk(trees: list[Any]) -> None:
        for t in trees or []:
            out.append(t)
            walk(t.childSnapshotList)

    if info is not None:
        walk(info.rootSnapshotList)
    return out


def _find_snapshot(vc: VCenter, obj: vim.VirtualMachine, ref: str | None) -> tuple[Any, str]:
    info = fetch(vc, obj, ["snapshot"]).get("snapshot")
    snaps = _all_snapshots(info)
    if not snaps:
        raise ToolError(f"VM {obj.name} has no snapshots.")
    if ref is None:
        current = info.currentSnapshot
        for t in snaps:
            if t.snapshot._moId == current._moId:
                return t.snapshot, t.name
        raise ToolError(f"VM {obj.name} has no current snapshot.")
    matches = [t for t in snaps if ref in (t.name, t.snapshot._moId)]
    if not matches:
        names = ", ".join(t.name for t in snaps)
        raise ToolError(f"VM {obj.name} has no snapshot {ref!r}. Its snapshots: {names}")
    if len(matches) > 1:
        ids = ", ".join(t.snapshot._moId for t in matches)
        raise ToolError(f"Several snapshots of {obj.name} are named {ref!r} ({ids}). Pass the ID instead.")
    return matches[0].snapshot, matches[0].name
