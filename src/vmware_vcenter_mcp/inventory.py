"""Helpers to find vSphere objects and read many properties in one round trip."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pyVmomi import vim, vmodl

from .connection import VCenter

ObjectType = Literal["vm", "host", "cluster", "datacenter", "datastore", "network", "resource_pool", "folder"]

VIM_TYPES: dict[str, type] = {
    "vm": vim.VirtualMachine,
    "host": vim.HostSystem,
    "cluster": vim.ClusterComputeResource,
    "datacenter": vim.Datacenter,
    "datastore": vim.Datastore,
    "network": vim.Network,
    "resource_pool": vim.ResourcePool,
    "folder": vim.Folder,
}

# Type names used by the REST API (tags) for each object type.
REST_TYPES: dict[str, str] = {
    "vm": "VirtualMachine",
    "host": "HostSystem",
    "cluster": "ClusterComputeResource",
    "datacenter": "Datacenter",
    "datastore": "Datastore",
    "network": "Network",
    "resource_pool": "ResourcePool",
    "folder": "Folder",
}

_PC = vmodl.query.PropertyCollector


def moid(obj: Any) -> str | None:
    return obj._moId if obj is not None else None


def collect(
    vc: VCenter,
    vimtype: type,
    props: Iterable[str],
    container: Any = None,
    recursive: bool = True,
) -> list[dict[str, Any]]:
    """Read ``props`` of every ``vimtype`` object under ``container`` in one property-collector call.

    Each result is a dict of the properties that are set, plus ``_obj`` (the managed object)
    and ``moid``. Unset properties are simply missing, so read them with ``.get``.
    """
    content = vc.content
    view = content.viewManager.CreateContainerView(container or content.rootFolder, [vimtype], recursive)
    try:
        spec = _PC.FilterSpec(
            objectSet=[
                _PC.ObjectSpec(
                    obj=view,
                    skip=True,
                    selectSet=[_PC.TraversalSpec(name="view", type=vim.view.ContainerView, path="view")],
                )
            ],
            propSet=[_PC.PropertySpec(type=vimtype, pathSet=list(props), all=False)],
        )
        pc = content.propertyCollector
        out: list[dict[str, Any]] = []
        result = pc.RetrievePropertiesEx([spec], _PC.RetrieveOptions(maxObjects=1000))
        while result:
            for oc in result.objects:
                row = {p.name: p.val for p in (oc.propSet or [])}
                row["_obj"] = oc.obj
                row["moid"] = oc.obj._moId
                out.append(row)
            result = pc.ContinueRetrievePropertiesEx(result.token) if result.token else None
        return out
    finally:
        view.Destroy()


def fetch(vc: VCenter, obj: Any, props: Iterable[str]) -> dict[str, Any]:
    """Read only the listed properties of one object, in one round trip.

    Prefer this to reading big properties such as ``vm.runtime`` or ``vm.summary`` whole: it is
    faster, and it skips fields that some vCenter versions (and vcsim) send malformed.
    """
    spec = _PC.FilterSpec(
        objectSet=[_PC.ObjectSpec(obj=obj, skip=False)],
        propSet=[_PC.PropertySpec(type=type(obj), pathSet=list(props), all=False)],
    )
    result = vc.content.propertyCollector.RetrievePropertiesEx([spec], _PC.RetrieveOptions())
    if not result or not result.objects:
        return {}
    return {p.name: p.val for p in (result.objects[0].propSet or [])}


def names_by_moid(vc: VCenter, vimtype: type, container: Any = None) -> dict[str, str]:
    return {r["moid"]: r.get("name", r["moid"]) for r in collect(vc, vimtype, ["name"], container)}


def find(vc: VCenter, object_type: str, ref: str) -> Any:
    """Find one object by managed object ID (e.g. ``vm-42``) or by exact name.

    Raises a ToolError the agent can act on when nothing or more than one object matches.
    """
    vimtype = VIM_TYPES[object_type]
    ref = ref.strip()
    obj = _by_moid(vc, vimtype, ref)
    if obj is not None:
        return obj
    matches = [r for r in collect(vc, vimtype, ["name"]) if r.get("name") == ref]
    if not matches:
        lowered = ref.lower()
        similar = [r["name"] for r in collect(vc, vimtype, ["name"]) if lowered in r.get("name", "").lower()]
        hint = f" Similar names: {', '.join(sorted(similar)[:10])}." if similar else ""
        raise ToolError(f"No {object_type} named or with ID {ref!r}.{hint}")
    if len(matches) > 1:
        ids = ", ".join(m["moid"] for m in matches)
        raise ToolError(f"{len(matches)} {object_type}s are named {ref!r} ({ids}). Pass the ID instead.")
    return matches[0]["_obj"]


def _by_moid(vc: VCenter, vimtype: type, ref: str) -> Any:
    if "-" not in ref or " " in ref:
        return None
    obj = vimtype(ref, vc.si._stub)
    try:
        obj.name  # noqa: B018 - forces a round trip to check the object exists
    except vmodl.fault.ManagedObjectNotFound:
        return None
    except vmodl.fault.InvalidArgument:
        return None
    return obj


def path_of(vc: VCenter, obj: Any) -> str:
    """Inventory path such as ``/DC0/vm/Prod/web01`` (the root folder is left out)."""
    root = vc.content.rootFolder._moId
    parts = []
    while obj is not None and obj._moId != root:
        parts.append(obj.name)
        obj = obj.parent
    return "/" + "/".join(reversed(parts))


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def mb_to_gb(value: float | None) -> float | None:
    return round(value / 1024, 2) if value is not None else None


def bytes_to_gb(value: float | None) -> float | None:
    return round(value / 1024**3, 1) if value is not None else None
