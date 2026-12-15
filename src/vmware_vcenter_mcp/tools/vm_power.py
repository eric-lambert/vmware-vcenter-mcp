"""VM power: power on, shut down / power off, restart, suspend."""

from __future__ import annotations

import time
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pyVmomi import vim

from ..connection import VCenter
from ..inventory import fetch, find
from ..safety import Access, ToolRegistrar, require_confirmation
from ..tasks import wait_for_task


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.WRITE, title="Power on VM", idempotent=True)
    def power_on_vm(vm: str) -> dict[str, Any]:
        """Power on a VM. Does nothing if it is already on.

        Args:
            vm: VM name or ID.
        """
        obj, state, _ = _state(vc, vm)
        if state == "poweredOn":
            return {"vm": obj.name, "power_state": state, "note": "Already powered on."}
        result = wait_for_task(vc, obj.PowerOnVM_Task())
        return {"vm": obj.name, **result}

    @tool(Access.DESTRUCTIVE, title="Shut down or power off VM")
    def power_off_vm(vm: str, graceful: bool = True, confirm: bool = False) -> dict[str, Any]:
        """Stop a VM. By default asks the guest OS to shut down cleanly (needs VMware Tools);
        with graceful=false it cuts the power, like pulling the plug, and unsaved data is lost.

        Args:
            vm: VM name or ID.
            graceful: true (default) for a clean guest shutdown, false for a hard power off.
            confirm: must be true to actually do it. Without it, nothing happens and you get a description.
        """
        obj, state, tools = _state(vc, vm)
        if state == "poweredOff":
            return {"vm": obj.name, "power_state": state, "note": "Already powered off."}
        if graceful and tools != "guestToolsRunning":
            raise ToolError(
                f"VMware Tools isn't running in {obj.name}, so a clean shutdown isn't possible. "
                "Use graceful=false for a hard power off (unsaved data in the guest is lost)."
            )
        how = "shut down the guest OS of" if graceful else "hard power off (unsaved data is lost)"
        require_confirmation(confirm, f"{how} VM {obj.name} ({obj._moId})")
        if not graceful:
            return {"vm": obj.name, **wait_for_task(vc, obj.PowerOffVM_Task())}
        obj.ShutdownGuest()
        return {"vm": obj.name, **_wait_for_power_state(vc, obj, "poweredOff")}

    @tool(Access.DESTRUCTIVE, title="Restart VM")
    def restart_vm(vm: str, graceful: bool = True, confirm: bool = False) -> dict[str, Any]:
        """Restart a VM. By default asks the guest OS to reboot (needs VMware Tools); with
        graceful=false it does a hard reset, and unsaved data is lost.

        Args:
            vm: VM name or ID.
            graceful: true (default) for a guest reboot, false for a hard reset.
            confirm: must be true to actually do it.
        """
        obj, state, tools = _state(vc, vm)
        if state != "poweredOn":
            raise ToolError(f"{obj.name} is {state}, not running. Use power_on_vm instead.")
        if graceful and tools != "guestToolsRunning":
            raise ToolError(
                f"VMware Tools isn't running in {obj.name}, so a guest reboot isn't possible. "
                "Use graceful=false for a hard reset."
            )
        how = "reboot the guest OS of" if graceful else "hard reset (unsaved data is lost)"
        require_confirmation(confirm, f"{how} VM {obj.name} ({obj._moId})")
        if not graceful:
            return {"vm": obj.name, **wait_for_task(vc, obj.ResetVM_Task())}
        obj.RebootGuest()
        return {"vm": obj.name, "state": "reboot requested", "note": "The guest OS is restarting."}

    @tool(Access.DESTRUCTIVE, title="Suspend VM")
    def suspend_vm(vm: str, confirm: bool = False) -> dict[str, Any]:
        """Suspend a running VM (its memory is saved to disk; power it on to resume).

        Args:
            vm: VM name or ID.
            confirm: must be true to actually do it.
        """
        obj, state, _ = _state(vc, vm)
        if state != "poweredOn":
            raise ToolError(f"{obj.name} is {state}; only a running VM can be suspended.")
        require_confirmation(confirm, f"suspend VM {obj.name} ({obj._moId}); its services stop until resumed")
        return {"vm": obj.name, **wait_for_task(vc, obj.SuspendVM_Task())}


def _state(vc: VCenter, vm: str) -> tuple[vim.VirtualMachine, str, str | None]:
    obj = find(vc, "vm", vm)
    p = fetch(vc, obj, ["runtime.powerState", "guest.toolsRunningStatus", "config.template"])
    if p.get("config.template"):
        raise ToolError(f"{obj.name} is a template; templates can't be powered on or off.")
    return obj, p.get("runtime.powerState"), p.get("guest.toolsRunningStatus")


def _wait_for_power_state(vc: VCenter, obj: vim.VirtualMachine, wanted: str) -> dict[str, Any]:
    deadline = time.monotonic() + vc.settings.task_timeout
    while time.monotonic() < deadline:
        state = fetch(vc, obj, ["runtime.powerState"]).get("runtime.powerState")
        if state == wanted:
            return {"state": "success", "power_state": state}
        time.sleep(2)
    return {
        "state": "running",
        "power_state": state,
        "note": "The guest is still shutting down. Check again with get_vm, or use graceful=false.",
    }
