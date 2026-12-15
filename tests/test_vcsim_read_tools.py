"""Every read tool, end to end against vcsim's default inventory.

vcsim's default inventory: datacenter DC0, cluster DC0_C0 (hosts DC0_C0_H0..H2), standalone
host DC0_H0, VMs DC0_H0_VM0/1 and DC0_C0_RP0_VM0/1, datastore LocalDS_0.
"""

import json

import pytest
from mcp import Client
from pyVim.task import WaitForTask

from vmware_vcenter_mcp.config import Settings
from vmware_vcenter_mcp.inventory import find
from vmware_vcenter_mcp.server import build_server

pytestmark = [pytest.mark.anyio, pytest.mark.vcsim]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def server(vcsim):
    server, _, vc = build_server(Settings.from_env(vcsim))
    yield server, vc
    vc.close()


async def call(server, name, args=None):
    async with Client(server) as c:
        r = await c.call_tool(name, args or {})
    text = r.content[0].text if r.content else ""
    return r.is_error, (json.loads(text) if not r.is_error else text)


async def test_list_datacenters(server):
    err, data = await call(server[0], "list_datacenters")
    assert not err and [d["name"] for d in data["datacenters"]] == ["DC0"]


async def test_list_clusters_and_get_cluster(server):
    err, data = await call(server[0], "list_clusters", {"datacenter": "DC0"})
    assert not err and data["clusters"][0]["name"] == "DC0_C0" and data["clusters"][0]["hosts"] == 3
    err, data = await call(server[0], "get_cluster", {"cluster": "DC0_C0"})
    assert not err and len(data["hosts"]) == 3


async def test_list_hosts_filtered_by_cluster(server):
    err, data = await call(server[0], "list_hosts", {"cluster": "DC0_C0"})
    assert not err
    assert sorted(h["name"] for h in data["hosts"]) == ["DC0_C0_H0", "DC0_C0_H1", "DC0_C0_H2"]
    assert all(h["cluster"] == "DC0_C0" for h in data["hosts"])


async def test_list_vms_filters(server):
    err, data = await call(server[0], "list_vms")
    assert not err and data["total"] == 4
    err, data = await call(server[0], "list_vms", {"cluster": "DC0_C0"})
    assert {v["name"] for v in data["vms"]} == {"DC0_C0_RP0_VM0", "DC0_C0_RP0_VM1"}
    err, data = await call(server[0], "list_vms", {"name_contains": "h0_vm", "limit": 1})
    assert data["total"] == 2 and data["returned"] == 1
    err, data = await call(server[0], "list_vms", {"power_state": "suspended"})
    assert data["total"] == 0


async def test_get_vm_by_name_and_id(server):
    err, by_name = await call(server[0], "get_vm", {"vm": "DC0_C0_RP0_VM0"})
    assert not err, by_name
    assert by_name["cluster"] == "DC0_C0" and by_name["disks"] and by_name["nics"]
    err, by_id = await call(server[0], "get_vm", {"vm": by_name["id"]})
    assert not err and by_id["name"] == "DC0_C0_RP0_VM0"


async def test_unknown_and_ambiguous_names(server):
    err, text = await call(server[0], "get_vm", {"vm": "VM0"})
    assert err and "Similar names" in text
    # vcsim has two root resource pools, both called "Resources".
    err, text = await call(server[0], "list_events", {"object_type": "resource_pool", "name": "Resources"})
    assert err and "Pass the ID instead" in text


async def test_snapshots(server):
    srv, vc = server
    vm = find(vc, "vm", "DC0_H0_VM1")
    WaitForTask(vm.CreateSnapshot_Task(name="before-upgrade", description="", memory=False, quiesce=False))
    WaitForTask(vm.CreateSnapshot_Task(name="after-upgrade", description="ok", memory=False, quiesce=False))
    err, data = await call(srv, "list_vm_snapshots", {"vm": "DC0_H0_VM1"})
    assert not err, data
    names = [s["name"] for s in data["snapshots"]]
    assert names == ["before-upgrade", "after-upgrade"]
    assert data["snapshots"][1]["parent"] == "before-upgrade" and data["snapshots"][1]["current"]
    err, details = await call(srv, "get_vm", {"vm": "DC0_H0_VM1"})
    assert details["snapshot_count"] == 2


async def test_datastores_networks_pools(server):
    err, data = await call(server[0], "list_datastores")
    assert not err and data["datastores"][0]["name"] == "LocalDS_0" and data["datastores"][0]["capacity_gb"]
    err, data = await call(server[0], "list_networks")
    types = {n["name"]: n["type"] for n in data["networks"]}
    assert types["VM Network"] == "standard_portgroup" and types["DC0_DVPG0"] == "distributed_portgroup"
    err, data = await call(server[0], "list_resource_pools", {"cluster": "DC0_C0"})
    assert not err and data["resource_pools"][0]["owner"] == "DC0_C0"


async def test_host_details_and_networking(server):
    err, data = await call(server[0], "get_host", {"host": "DC0_C0_H0"})
    assert not err and data["cluster"] == "DC0_C0" and data["cpu_cores"]
    err, data = await call(server[0], "get_host_networking", {"host": "DC0_C0_H0"})
    assert not err
    assert data["vswitches"][0]["name"] == "vSwitch0"
    assert {"VM Network", "Management Network"} <= {p["name"] for p in data["portgroups"]}


async def test_tasks_events_alarms(server):
    err, data = await call(server[0], "list_recent_tasks", {"limit": 5})
    assert not err and 0 < len(data["tasks"]) <= 5
    err, data = await call(server[0], "list_events", {"object_type": "vm", "name": "DC0_H0_VM0", "limit": 3})
    assert not err and data["events"] and all(e["object"] == "DC0_H0_VM0" for e in data["events"])
    err, data = await call(server[0], "list_triggered_alarms")
    assert not err and data == {"triggered_alarms": []}


async def test_performance(server):
    err, data = await call(
        server[0], "get_performance", {"object_type": "host", "name": "DC0_H0", "minutes": 2}
    )
    assert not err, data
    assert data["metrics"]["cpu.usage.average"]["unit"] == "%"
    assert data["from"] <= data["to"]
    err, text = await call(
        server[0], "get_performance", {"object_type": "vm", "name": "DC0_H0_VM0", "metrics": ["x"]}
    )
    assert err and "Unknown performance counter" in text
