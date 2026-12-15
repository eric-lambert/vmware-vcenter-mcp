"""Tags and tag categories. These live only in the vSphere REST API, not in pyVmomi."""

from __future__ import annotations

from typing import Any

from ..connection import VCenter
from ..safety import Access, ToolRegistrar


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.READ, title="List tag categories")
    def list_tag_categories() -> list[dict[str, Any]]:
        """List the vSphere tag categories, with their cardinality (single or multiple
        tags per object) and the object types they can be attached to."""
        result = []
        for cat_id in vc.rest("GET", "/api/cis/tagging/category") or []:
            cat = vc.rest("GET", f"/api/cis/tagging/category/{cat_id}")
            result.append(
                {
                    "id": cat.get("id", cat_id),
                    "name": cat.get("name"),
                    "description": cat.get("description"),
                    "cardinality": cat.get("cardinality"),
                    "associable_types": cat.get("associable_types", []),
                }
            )
        return result
