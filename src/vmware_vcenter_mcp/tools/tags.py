"""Tags and tag categories. These live only in the vSphere REST API, not in pyVmomi."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from ..connection import VCenter
from ..inventory import REST_TYPES, VIM_TYPES, ObjectType, find
from ..safety import Access, ToolRegistrar

_VIM_BY_REST = {v: k for k, v in REST_TYPES.items()}


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.READ, title="List tag categories")
    def list_tag_categories() -> dict[str, Any]:
        """List the vSphere tag categories, with their cardinality (single or multiple
        tags per object) and the object types they can be attached to."""
        return {"categories": [_category_out(c) for c in categories(vc)]}

    @tool(Access.READ, title="List tags")
    def list_tags(category: str | None = None) -> dict[str, Any]:
        """List vSphere tags with their category.

        Args:
            category: only tags in this category (name or ID).
        """
        cats = {c["id"]: c for c in categories(vc)}
        wanted = find_category(vc, category)["id"] if category else None
        out = []
        for tag in tags(vc):
            if wanted and tag.get("category_id") != wanted:
                continue
            out.append(_tag_out(tag, cats))
        return {"tags": sorted(out, key=lambda t: (t["category"] or "", t["name"] or ""))}

    @tool(Access.READ, title="Get tags on an object")
    def get_object_tags(object_type: ObjectType, name: str) -> dict[str, Any]:
        """List the tags attached to one object (VM, host, cluster, datastore...).

        Args:
            object_type: vm, host, cluster, datacenter, datastore, network, resource_pool or folder.
            name: name or ID of the object.
        """
        obj = find(vc, object_type, name)
        tag_ids = vc.rest(
            "POST",
            "/api/cis/tagging/tag-association",
            params={"action": "list-attached-tags"},
            json={"object_id": {"id": obj._moId, "type": REST_TYPES[object_type]}},
        )
        cats = {c["id"]: c for c in categories(vc)}
        return {
            "object": obj.name,
            "id": obj._moId,
            "tags": [_tag_out(vc.rest("GET", f"/api/cis/tagging/tag/{t}"), cats) for t in tag_ids or []],
        }

    @tool(Access.READ, title="List objects with a tag")
    def list_tagged_objects(tag: str, category: str | None = None) -> dict[str, Any]:
        """List the objects that carry a tag.

        Args:
            tag: tag name or ID.
            category: the tag's category, needed only if the same tag name exists in several categories.
        """
        t = find_tag(vc, tag, category)
        refs = vc.rest(
            "POST", f"/api/cis/tagging/tag-association/{t['id']}", params={"action": "list-attached-objects"}
        )
        objects = []
        for ref in refs or []:
            kind = _VIM_BY_REST.get(ref.get("type"))
            name = None
            if kind:
                try:
                    name = VIM_TYPES[kind](ref["id"], vc.si._stub).name
                except Exception:  # noqa: BLE001 - deleted objects can linger in tag associations
                    name = None
            objects.append({"type": kind or ref.get("type"), "id": ref.get("id"), "name": name})
        return {"tag": t["name"], "tag_id": t["id"], "objects": objects}


def categories(vc: VCenter) -> list[dict[str, Any]]:
    return [
        vc.rest("GET", f"/api/cis/tagging/category/{cid}")
        for cid in vc.rest("GET", "/api/cis/tagging/category") or []
    ]


def tags(vc: VCenter) -> list[dict[str, Any]]:
    return [
        vc.rest("GET", f"/api/cis/tagging/tag/{tid}") for tid in vc.rest("GET", "/api/cis/tagging/tag") or []
    ]


def find_category(vc: VCenter, ref: str) -> dict[str, Any]:
    matches = [c for c in categories(vc) if ref in (c.get("id"), c.get("name"))]
    if not matches:
        raise ToolError(f"No tag category named or with ID {ref!r}")
    return matches[0]


def find_tag(vc: VCenter, ref: str, category: str | None = None) -> dict[str, Any]:
    cat_id = find_category(vc, category)["id"] if category else None
    matches = [t for t in tags(vc) if ref in (t.get("id"), t.get("name"))]
    if cat_id:
        matches = [t for t in matches if t.get("category_id") == cat_id]
    if not matches:
        raise ToolError(
            f"No tag named or with ID {ref!r}" + (f" in category {category!r}" if category else "")
        )
    if len(matches) > 1:
        raise ToolError(f"Several tags are named {ref!r}; pass the category too.")
    return matches[0]


def _category_out(cat: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": cat.get("id"),
        "name": cat.get("name"),
        "description": cat.get("description") or None,
        "cardinality": cat.get("cardinality"),
        "associable_types": cat.get("associable_types", []),
    }


def _tag_out(tag: dict[str, Any], cats: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": tag.get("id"),
        "name": tag.get("name"),
        "category": cats.get(tag.get("category_id"), {}).get("name"),
        "category_id": tag.get("category_id"),
        "description": tag.get("description") or None,
    }
