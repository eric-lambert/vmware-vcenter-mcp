"""Tags and tag categories. These live only in the vSphere REST API, not in pyVmomi."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from ..connection import VCenter
from ..inventory import REST_TYPES, VIM_TYPES, ObjectType, find
from ..safety import Access, ToolRegistrar, require_confirmation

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

    @tool(Access.WRITE, title="Create tag category")
    def create_tag_category(
        name: str,
        multiple_tags_per_object: bool = False,
        object_types: list[ObjectType] | None = None,
        description: str = "",
    ) -> dict[str, Any]:
        """Create a tag category.

        Args:
            name: category name.
            multiple_tags_per_object: allow several tags of this category on one object (default: one).
            object_types: object types it can be attached to (e.g. ["vm", "host"]); default: all.
            description: optional description.
        """
        cat_id = vc.rest(
            "POST",
            "/api/cis/tagging/category",
            json={
                "name": name,
                "description": description,
                "cardinality": "MULTIPLE" if multiple_tags_per_object else "SINGLE",
                "associable_types": [REST_TYPES[t] for t in object_types or []],
            },
        )
        return {"category": name, "id": cat_id}

    @tool(Access.WRITE, title="Create tag")
    def create_tag(name: str, category: str, description: str = "") -> dict[str, Any]:
        """Create a tag in a category.

        Args:
            name: tag name.
            category: category name or ID.
            description: optional description.
        """
        cat = find_category(vc, category)
        tag_id = vc.rest(
            "POST",
            "/api/cis/tagging/tag",
            json={"name": name, "description": description, "category_id": cat["id"]},
        )
        return {"tag": name, "category": cat["name"], "id": tag_id}

    @tool(Access.WRITE, title="Attach tag", idempotent=True)
    def attach_tag(
        tag: str, object_type: ObjectType, name: str, category: str | None = None
    ) -> dict[str, Any]:
        """Attach a tag to an object.

        Args:
            tag: tag name or ID.
            object_type: vm, host, cluster, datacenter, datastore, network, resource_pool or folder.
            name: name or ID of the object.
            category: the tag's category, needed only if the tag name exists in several categories.
        """
        t = find_tag(vc, tag, category)
        obj = find(vc, object_type, name)
        vc.rest(
            "POST",
            f"/api/cis/tagging/tag-association/{t['id']}",
            params={"action": "attach"},
            json={"object_id": {"id": obj._moId, "type": REST_TYPES[object_type]}},
        )
        return {"tag": t["name"], "attached_to": obj.name, "id": obj._moId}

    @tool(Access.WRITE, title="Detach tag", idempotent=True)
    def detach_tag(
        tag: str, object_type: ObjectType, name: str, category: str | None = None
    ) -> dict[str, Any]:
        """Remove a tag from an object.

        Args:
            tag: tag name or ID.
            object_type: object type, as for attach_tag.
            name: name or ID of the object.
            category: the tag's category, if the tag name is ambiguous.
        """
        t = find_tag(vc, tag, category)
        obj = find(vc, object_type, name)
        vc.rest(
            "POST",
            f"/api/cis/tagging/tag-association/{t['id']}",
            params={"action": "detach"},
            json={"object_id": {"id": obj._moId, "type": REST_TYPES[object_type]}},
        )
        return {"tag": t["name"], "detached_from": obj.name, "id": obj._moId}

    @tool(Access.DESTRUCTIVE, title="Delete tag")
    def delete_tag(tag: str, category: str | None = None, confirm: bool = False) -> dict[str, Any]:
        """Delete a tag. It is removed from every object that carries it.

        Args:
            tag: tag name or ID.
            category: the tag's category, if the tag name is ambiguous.
            confirm: must be true to actually do it.
        """
        t = find_tag(vc, tag, category)
        refs = vc.rest(
            "POST", f"/api/cis/tagging/tag-association/{t['id']}", params={"action": "list-attached-objects"}
        )
        require_confirmation(
            confirm, f"delete tag {t['name']!r}, removing it from {len(refs or [])} object(s)"
        )
        vc.rest("DELETE", f"/api/cis/tagging/tag/{t['id']}")
        return {"deleted_tag": t["name"], "id": t["id"]}

    @tool(Access.DESTRUCTIVE, title="Delete tag category")
    def delete_tag_category(category: str, confirm: bool = False) -> dict[str, Any]:
        """Delete a tag category with all of its tags, removing them from every object.

        Args:
            category: category name or ID.
            confirm: must be true to actually do it.
        """
        cat = find_category(vc, category)
        count = sum(1 for t in tags(vc) if t.get("category_id") == cat["id"])
        require_confirmation(confirm, f"delete tag category {cat['name']!r} and its {count} tag(s)")
        vc.rest("DELETE", f"/api/cis/tagging/category/{cat['id']}")
        return {"deleted_category": cat["name"], "id": cat["id"]}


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
