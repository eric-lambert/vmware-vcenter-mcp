"""Waiting for vCenter tasks started by write tools."""

from __future__ import annotations

import time
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pyVmomi import vim

from .connection import VCenter
from .inventory import fetch, iso


def wait_for_task(vc: VCenter, task: vim.Task, timeout: float | None = None) -> dict[str, Any]:
    """Wait for a task to finish and return a summary of it.

    If it fails, raise a ToolError with vCenter's reason. If it is still running after
    ``timeout`` seconds (VCENTER_TASK_TIMEOUT by default), return with ``state: running`` so the
    agent can follow it with get_task instead of blocking.
    """
    deadline = time.monotonic() + (vc.settings.task_timeout if timeout is None else timeout)
    delay = 0.2
    while True:
        info = fetch(vc, task, ["info.key", "info.state", "info.progress", "info.error", "info.result"])
        state = info.get("info.state")
        if state == "success":
            return {
                "task_id": info.get("info.key"),
                "state": "success",
                "result": _result(info.get("info.result")),
            }
        if state == "error":
            err = info.get("info.error")
            raise ToolError(f"vCenter task {info.get('info.key')} failed: {getattr(err, 'msg', None) or err}")
        if time.monotonic() >= deadline:
            return {
                "task_id": info.get("info.key"),
                "state": state,
                "progress": info.get("info.progress"),
                "note": "Still running. Check on it later with get_task.",
            }
        time.sleep(delay)
        delay = min(delay * 1.5, 3.0)


def task_info(vc: VCenter, task_id: str) -> dict[str, Any]:
    task = vim.Task(task_id, vc.si._stub)
    try:
        info = fetch(
            vc,
            task,
            [
                "info.key",
                "info.descriptionId",
                "info.entityName",
                "info.state",
                "info.progress",
                "info.error",
                "info.result",
                "info.queueTime",
                "info.startTime",
                "info.completeTime",
            ],
        )
    except Exception as exc:  # noqa: BLE001 - old tasks are dropped by vCenter after a while
        raise ToolError(
            f"No task with ID {task_id!r} (vCenter forgets finished tasks after a while)"
        ) from exc
    if not info:
        raise ToolError(f"No task with ID {task_id!r}")
    err = info.get("info.error")
    return {
        "task_id": info.get("info.key"),
        "name": info.get("info.descriptionId"),
        "object": info.get("info.entityName"),
        "state": info.get("info.state"),
        "progress": info.get("info.progress"),
        "error": getattr(err, "msg", None) if err else None,
        "result": _result(info.get("info.result")),
        "queued": iso(info.get("info.queueTime")),
        "started": iso(info.get("info.startTime")),
        "completed": iso(info.get("info.completeTime")),
    }


def _result(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, vim.ManagedEntity):
        return {"type": type(value).__name__.rsplit(".", 1)[-1], "id": value._moId}
    if hasattr(value, "_moId"):
        return {"id": value._moId}
    if isinstance(value, str | int | float | bool):
        return value
    return None
