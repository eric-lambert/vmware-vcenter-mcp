"""Write tools, end to end against a fresh vcsim per test, in read-write mode."""

import json

import pytest
from mcp import Client

from vmware_vcenter_mcp.config import Settings
from vmware_vcenter_mcp.server import build_server

pytestmark = [pytest.mark.anyio, pytest.mark.vcsim]


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Agent:
    def __init__(self, client):
        self.c = client

    async def ok(self, tool, **args):
        r = await self.c.call_tool(tool, args)
        text = r.content[0].text if r.content else ""
        assert not r.is_error, f"{tool}: {text}"
        return json.loads(text)

    async def fails(self, tool, **args):
        r = await self.c.call_tool(tool, args)
        text = r.content[0].text if r.content else ""
        assert r.is_error, f"{tool} should have failed: {text}"
        return text


@pytest.fixture
async def agent(fresh_vcsim):
    server, _, vc = build_server(Settings.from_env({**fresh_vcsim, "VCENTER_MCP_MODE": "read-write"}))
    async with Client(server) as client:
        yield Agent(client)
    vc.close()


async def power(agent, vm):
    return (await agent.ok("get_vm", vm=vm))["power_state"]


async def test_destructive_tools_do_nothing_without_confirm(agent):
    text = await agent.fails("power_off_vm", vm="DC0_H0_VM0", graceful=False)
    assert "Confirmation required" in text and "DC0_H0_VM0" in text
    assert await power(agent, "DC0_H0_VM0") == "poweredOn"


async def test_power_cycle(agent):
    vm = "DC0_H0_VM0"
    text = await agent.fails("power_off_vm", vm=vm, confirm=True)
    assert "graceful=false" in text  # vcsim has no VMware Tools running
    await agent.ok("power_off_vm", vm=vm, graceful=False, confirm=True)
    assert await power(agent, vm) == "poweredOff"
    assert "Already" in (await agent.ok("power_off_vm", vm=vm, graceful=False, confirm=True))["note"]
    await agent.ok("power_on_vm", vm=vm)
    assert await power(agent, vm) == "poweredOn"
    await agent.ok("restart_vm", vm=vm, graceful=False, confirm=True)
    await agent.ok("suspend_vm", vm=vm, confirm=True)
    assert await power(agent, vm) == "suspended"


async def test_snapshots(agent):
    vm = "DC0_H0_VM1"
    await agent.ok("create_vm_snapshot", vm=vm, name="s1")
    await agent.ok("create_vm_snapshot", vm=vm, name="s2", description="second")
    snaps = (await agent.ok("list_vm_snapshots", vm=vm))["snapshots"]
    assert [s["name"] for s in snaps] == ["s1", "s2"]
    assert "Confirmation required" in await agent.fails("revert_vm_snapshot", vm=vm, snapshot="s1")
    await agent.ok("revert_vm_snapshot", vm=vm, snapshot="s1", confirm=True)
    assert "no snapshot 'nope'" in await agent.fails(
        "delete_vm_snapshot", vm=vm, snapshot="nope", confirm=True
    )
    await agent.ok("delete_vm_snapshot", vm=vm, snapshot="s2", confirm=True)
    assert [s["name"] for s in (await agent.ok("list_vm_snapshots", vm=vm))["snapshots"]] == ["s1"]
    await agent.ok("delete_all_vm_snapshots", vm=vm, confirm=True)
    assert (await agent.ok("list_vm_snapshots", vm=vm))["snapshots"] == []


async def test_clone_template_migrate_rename_delete(agent):
    await agent.ok("clone_vm", source="DC0_C0_RP0_VM0", name="web01", cluster="DC0_C0", power_on=True)
    assert (await agent.ok("get_vm", vm="web01"))["cluster"] == "DC0_C0"

    assert "powered off first" in await agent.fails("convert_vm_to_template", vm="web01")
    await agent.ok("power_off_vm", vm="web01", graceful=False, confirm=True)
    await agent.ok("convert_vm_to_template", vm="web01")
    assert (await agent.ok("list_templates"))["vms"][0]["name"] == "web01"

    assert "give a cluster" in await agent.fails("clone_vm", source="web01", name="web02")
    await agent.ok("clone_vm", source="web01", name="web02", host="DC0_C0_H1", power_on=True)
    vm = await agent.ok("get_vm", vm="web02")
    assert vm["host"] == "DC0_C0_H1" and vm["power_state"] == "poweredOn"

    moved = await agent.ok("migrate_vm", vm="web02", host="DC0_C0_H2")
    assert moved["now_on_host"] == "DC0_C0_H2"

    await agent.ok("rename_vm", vm="web02", new_name="web03")
    assert "powered off first" in (await agent.fails("delete_vm", vm="web03", confirm=True)).replace(
        "Power it off first", "powered off first"
    )
    await agent.ok("power_off_vm", vm="web03", graceful=False, confirm=True)
    text = await agent.fails("delete_vm", vm="web03")
    assert "permanently delete VM web03" in text
    await agent.ok("delete_vm", vm="web03", confirm=True)
    assert "No vm named" in await agent.fails("get_vm", vm="web03")

    await agent.ok("convert_template_to_vm", template="web01", cluster="DC0_C0")
    assert (await agent.ok("get_vm", vm="web01"))["template"] is False


async def test_reconfigure_and_devices(agent):
    vm = "DC0_H0_VM0"
    await agent.ok("power_off_vm", vm=vm, graceful=False, confirm=True)
    await agent.ok("reconfigure_vm", vm=vm, cpus=4, memory_gb=2, notes="managed by MCP")
    d = await agent.ok("get_vm", vm=vm)
    assert d["cpus"] == 4 and d["memory_gb"] == 2.0 and d["notes"] == "managed by MCP"

    await agent.ok("add_vm_disk", vm=vm, size_gb=5)
    disks = (await agent.ok("get_vm", vm=vm))["disks"]
    assert len(disks) == 2 and disks[1]["capacity_gb"] == 5.0
    new_label = disks[1]["label"]
    assert "only grow" in await agent.fails("extend_vm_disk", vm=vm, disk=new_label, new_size_gb=1)
    await agent.ok("extend_vm_disk", vm=vm, disk=new_label, new_size_gb=8)
    assert (await agent.ok("get_vm", vm=vm))["disks"][1]["capacity_gb"] == 8.0
    await agent.ok("remove_vm_disk", vm=vm, disk=new_label, confirm=True)
    assert len((await agent.ok("get_vm", vm=vm))["disks"]) == 1

    await agent.ok("add_vm_nic", vm=vm, network="VM Network")
    nics = (await agent.ok("get_vm", vm=vm))["nics"]
    assert len(nics) == 2 and nics[1]["network"] == "VM Network" and nics[1]["type"] == "VirtualVmxnet3"
    await agent.ok("set_vm_nic_network", vm=vm, nic=nics[1]["label"], network="DC0_DVPG0", confirm=True)
    assert (await agent.ok("get_vm", vm=vm))["nics"][1]["network"] == "DC0_DVPG0"
    await agent.ok("remove_vm_nic", vm=vm, nic=nics[1]["label"], confirm=True)
    assert len((await agent.ok("get_vm", vm=vm))["nics"]) == 1


async def test_maintenance_mode(agent):
    host = "DC0_C0_H2"
    text = await agent.fails("enter_maintenance_mode", host=host)
    assert "maintenance mode" in text
    await agent.ok("enter_maintenance_mode", host=host, confirm=True)
    assert (await agent.ok("get_host", host=host))["maintenance_mode"] is True
    await agent.ok("exit_maintenance_mode", host=host)
    assert (await agent.ok("get_host", host=host))["maintenance_mode"] is False


async def test_port_groups_on_one_host(agent):
    assert "either a cluster" in await agent.fails("add_port_group", name="lab-vlan20", vlan_id=20)
    assert "between 0 and 4095" in await agent.fails("add_port_group", name="x", vlan_id=5000, host="DC0_H0")
    added = await agent.ok("add_port_group", name="lab-vlan20", vlan_id=20, host="DC0_H0")
    assert added["hosts"] == [{"host": "DC0_H0", "result": "added", "vlan_id": 20}]
    again = await agent.ok("add_port_group", name="lab-vlan20", vlan_id=20, host="DC0_H0")
    assert again["hosts"][0]["result"] == "already exists"

    net = await agent.ok("get_host_networking", host="DC0_H0")
    assert {"name": "lab-vlan20", "vswitch": "vSwitch0", "vlan_id": 20, "active_ports": 0} in net[
        "portgroups"
    ]

    assert "Confirmation required" in await agent.fails(
        "set_port_group_vlan", name="lab-vlan20", vlan_id=30, host="DC0_H0"
    )
    changed = await agent.ok(
        "set_port_group_vlan", name="lab-vlan20", vlan_id=30, host="DC0_H0", confirm=True
    )
    result = changed["hosts"][0]
    if result["result"] == "failed":
        # vcsim doesn't implement HostNetworkSystem.UpdatePortGroup; real ESXi does.
        assert "MethodNotFound" in result["error"] and "note" in changed
    else:
        net = await agent.ok("get_host_networking", host="DC0_H0")
        assert next(p for p in net["portgroups"] if p["name"] == "lab-vlan20")["vlan_id"] == 30

    await agent.ok("remove_port_group", name="lab-vlan20", host="DC0_H0", confirm=True)
    net = await agent.ok("get_host_networking", host="DC0_H0")
    assert "lab-vlan20" not in {p["name"] for p in net["portgroups"]}


async def test_port_groups_across_cluster_report_each_host(agent):
    # vcsim wrongly refuses the same port group name on a second host (real ESXi allows it), so
    # this checks the per-host reporting rather than full success.
    added = await agent.ok("add_port_group", name="lab-vlan40", vlan_id=40, cluster="DC0_C0")
    assert [h["host"] for h in added["hosts"]] == ["DC0_C0_H0", "DC0_C0_H1", "DC0_C0_H2"]
    assert added["hosts"][0]["result"] == "added"
    for h in added["hosts"]:
        if h["result"] == "failed":
            assert "DuplicateName" in h["error"] and "note" in added


async def test_get_task_after_write(agent):
    result = await agent.ok("create_vm_snapshot", vm="DC0_H0_VM0", name="t")
    task = await agent.ok("get_task", task_id=result["task_id"])
    assert task["state"] == "success" and task["name"].startswith("VirtualMachine.createSnapshot")
    assert "No task" in await agent.fails("get_task", task_id="task-999999")
