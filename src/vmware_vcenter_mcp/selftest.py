"""``vmware-vcenter-mcp --self-test``: run every read tool once against the configured vCenter.

It always runs in read-only mode, whatever VCENTER_MCP_MODE says, so it can't change anything.
It prints one line per tool, and exits with status 1 if any tool failed.
"""

from __future__ import annotations

import json
import time
from typing import Any

from mcp import Client

from .config import Mode, Settings
from .server import build_server


async def run_self_test(settings: Settings) -> int:
    settings = settings.model_copy(update={"mode": Mode.READ_ONLY})
    server, _, vc = build_server(settings)
    results: list[tuple[str, bool, float, str]] = []

    async with Client(server) as client:

        async def call(tool: str, args: dict[str, Any] | None = None) -> dict[str, Any] | None:
            start = time.monotonic()
            r = await client.call_tool(tool, args or {})
            ms = (time.monotonic() - start) * 1000
            text = r.content[0].text if r.content else ""
            label = tool + (f"({', '.join(f'{k}={v}' for k, v in args.items())})" if args else "")
            if r.is_error:
                results.append((label, False, ms, text))
                return None
            try:
                data = json.loads(text)
            except ValueError:
                results.append((label, False, ms, f"not JSON: {text[:100]}"))
                return None
            results.append((label, True, ms, _summary(data)))
            return data

        info = await call("get_vcenter_info")
        if info is None:
            _print(results)
            print("\nCan't go further without a working connection.")
            return 1

        await call("list_datacenters")
        clusters = await call("list_clusters")
        hosts = await call("list_hosts")
        vms = await call("list_vms")
        await call("list_templates")
        await call("list_datastores")
        await call("list_networks")
        await call("list_resource_pools")
        await call("list_recent_tasks", {"limit": 5})
        await call("list_events", {"limit": 10})
        await call("list_triggered_alarms")

        if clusters and clusters["clusters"]:
            await call("get_cluster", {"cluster": clusters["clusters"][0]["id"]})
        host = next(
            (h for h in (hosts or {}).get("hosts", []) if h.get("connection_state") == "connected"), None
        )
        if host:
            await call("get_host", {"host": host["id"]})
            await call("get_host_networking", {"host": host["id"]})
            await call("get_performance", {"object_type": "host", "name": host["id"], "minutes": 5})
        vm = next((v for v in (vms or {}).get("vms", []) if v.get("power_state") == "poweredOn"), None)
        vm = vm or next(iter((vms or {}).get("vms", [])), None)
        if vm:
            await call("get_vm", {"vm": vm["id"]})
            await call("list_vm_snapshots", {"vm": vm["id"]})
            if vm.get("power_state") == "poweredOn":
                await call("get_performance", {"object_type": "vm", "name": vm["id"], "minutes": 5})
            await call("get_object_tags", {"object_type": "vm", "name": vm["id"]})

        await call("list_tag_categories")
        tags = await call("list_tags")
        if tags and tags["tags"]:
            await call("list_tagged_objects", {"tag": tags["tags"][0]["id"]})

    vc.close()
    _print(results)
    failed = sum(1 for r in results if not r[1])
    print(f"\n{len(results) - failed} passed, {failed} failed. ({info.get('name')})")
    return 1 if failed else 0


def _summary(data: dict[str, Any]) -> str:
    parts = []
    for key, value in data.items():
        if isinstance(value, list):
            parts.append(f"{len(value)} {key}")
    if "total" in data:
        parts.insert(0, f"total {data['total']}")
    if not parts and "name" in data:
        parts.append(str(data["name"]))
    return ", ".join(parts) or "ok"


def _print(results: list[tuple[str, bool, float, str]]) -> None:
    width = max((len(r[0]) for r in results), default=10)
    for label, ok, ms, detail in results:
        mark = "PASS" if ok else "FAIL"
        print(f"{mark}  {label:<{width}}  {ms:7.0f} ms  {detail.splitlines()[0][:160] if detail else ''}")
