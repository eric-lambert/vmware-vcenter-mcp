"""What's happening: recent tasks, events, triggered alarms, and performance counters."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pyVmomi import vim

from ..connection import VCenter
from ..inventory import ObjectType, fetch, find, iso
from ..safety import Access, ToolRegistrar
from ..tasks import task_info

PerfObjectType = Literal["vm", "host"]

DEFAULT_METRICS = {
    "vm": [
        "cpu.usage.average",
        "cpu.ready.summation",
        "mem.usage.average",
        "mem.active.average",
        "disk.usage.average",
        "net.usage.average",
    ],
    "host": [
        "cpu.usage.average",
        "mem.usage.average",
        "disk.usage.average",
        "net.usage.average",
    ],
}


def register(tool: ToolRegistrar, vc: VCenter) -> None:
    @tool(Access.READ, title="List recent tasks")
    def list_recent_tasks(
        object_type: ObjectType | None = None, name: str | None = None, limit: int = 25
    ) -> dict[str, Any]:
        """List recent vCenter tasks (the "Recent Tasks" pane), newest first: what ran, on what,
        by whom, its state, progress and error.

        Args:
            object_type: with name, only tasks on this object (vm, host, cluster, ...).
            name: name or ID of that object.
            limit: maximum tasks returned (default 25).
        """
        entity = find(vc, object_type, name) if object_type and name else None
        tm = vc.content.taskManager
        collector = tm.CreateCollectorForTasks(
            vim.TaskFilterSpec(entity=vim.TaskFilterSpec.ByEntity(entity=entity, recursion="all"))
            if entity is not None
            else vim.TaskFilterSpec()
        )
        try:
            collector.ResetCollector()
            infos = collector.ReadPreviousTasks(max(1, min(limit, 500))) or []
        finally:
            collector.DestroyCollector()
        if not infos and entity is None:
            infos = [t.info for t in tm.recentTask]
        infos = sorted(infos, key=lambda i: i.queueTime or i.startTime, reverse=True)[:limit]
        return {"tasks": [task_summary(i) for i in infos]}

    @tool(Access.READ, title="Get task status")
    def get_task(task_id: str) -> dict[str, Any]:
        """Check on one vCenter task by ID (e.g. task-123), such as a long clone or migration that
        a write tool handed back while it was still running.

        Args:
            task_id: the task ID.
        """
        return task_info(vc, task_id)

    @tool(Access.READ, title="List events")
    def list_events(
        object_type: ObjectType | None = None,
        name: str | None = None,
        minutes: int = 1440,
        limit: int = 50,
        warnings_and_errors_only: bool = False,
    ) -> dict[str, Any]:
        """List vCenter events, newest first (logins, power changes, vMotions, alarms, errors...).

        Args:
            object_type: with name, only events on this object and the objects under it.
            name: name or ID of that object.
            minutes: how far back to look (default 1440 = 24 hours).
            limit: maximum events returned (default 50).
            warnings_and_errors_only: skip informational events.
        """
        em = vc.content.eventManager
        now = vc.si.CurrentTime()
        spec = vim.event.EventFilterSpec(
            time=vim.event.EventFilterSpec.ByTime(beginTime=now - timedelta(minutes=max(1, minutes)))
        )
        if object_type and name:
            spec.entity = vim.event.EventFilterSpec.ByEntity(
                entity=find(vc, object_type, name), recursion="all"
            )
        if warnings_and_errors_only:
            spec.category = ["warning", "error"]
        collector = em.CreateCollectorForEvents(spec)
        try:
            collector.ResetCollector()
            events = collector.ReadPreviousEvents(max(1, min(limit, 1000))) or []
        finally:
            collector.DestroyCollector()
        events = sorted(events, key=lambda e: e.createdTime, reverse=True)[:limit]
        return {
            "events": [
                {
                    "time": iso(e.createdTime),
                    "type": type(e).__name__.replace("vim.event.", ""),
                    "severity": getattr(e, "severity", None) or _severity(e),
                    "message": (e.fullFormattedMessage or "").strip(),
                    "user": e.userName or None,
                    "object": _event_object(e),
                }
                for e in events
            ]
        }

    @tool(Access.READ, title="List triggered alarms")
    def list_triggered_alarms(
        object_type: ObjectType | None = None, name: str | None = None
    ) -> dict[str, Any]:
        """List alarms currently triggered (red or yellow), on the whole vCenter or on one object.

        Args:
            object_type: with name, only alarms on this object and the objects under it.
            name: name or ID of that object.
        """
        entity = find(vc, object_type, name) if object_type and name else vc.content.rootFolder
        return {
            "triggered_alarms": [
                {
                    "alarm": s.alarm.info.name,
                    "status": s.overallStatus,
                    "object": s.entity.name,
                    "object_id": s.entity._moId,
                    "time": iso(s.time),
                    "acknowledged": s.acknowledged,
                    "acknowledged_by": s.acknowledgedByUser,
                }
                for s in entity.triggeredAlarmState or []
            ]
        }

    @tool(Access.READ, title="Get performance stats")
    def get_performance(
        object_type: PerfObjectType, name: str, minutes: int = 10, metrics: list[str] | None = None
    ) -> dict[str, Any]:
        """Real-time performance of a VM or host over the last few minutes (20-second samples):
        latest, average and peak for each metric.

        Default metrics are CPU usage %, CPU ready (VM), memory usage %, active memory (VM),
        disk and network throughput. Other counters can be named as "group.name.rollup", e.g.
        "disk.maxTotalLatency.latest" or "mem.swapused.average".

        Args:
            object_type: vm or host.
            name: name or ID of the VM or host.
            minutes: how far back to look, up to 60 (real-time data is kept for one hour).
            metrics: counters to read, instead of the defaults.
        """
        entity = find(vc, object_type, name)
        pm = vc.content.perfManager
        counters = {f"{c.groupInfo.key}.{c.nameInfo.key}.{c.rollupType}": c for c in pm.perfCounter}
        wanted = metrics or DEFAULT_METRICS[object_type]
        unknown = [m for m in wanted if m not in counters]
        if unknown:
            raise ToolError(f"Unknown performance counter(s): {', '.join(unknown)}")
        samples = max(1, min(minutes, 60) * 3)
        spec = vim.PerformanceManager.QuerySpec(
            entity=entity,
            metricId=[
                vim.PerformanceManager.MetricId(counterId=counters[m].key, instance="") for m in wanted
            ],
            intervalId=20,
            maxSample=samples,
            format="normal",
        )
        results = pm.QueryPerf([spec]) or []
        by_id = {c.key: name for name, c in counters.items()}
        out: dict[str, Any] = {}
        timestamps: list[str] = []
        for r in results:
            stamps = [si.timestamp for si in r.sampleInfo or []]
            order = sorted(
                range(len(stamps)), key=lambda k: stamps[k]
            )  # oldest first, whatever the order sent
            timestamps = [iso(stamps[k]) for k in order]
            for series in r.value or []:
                metric = by_id.get(series.id.counterId)
                if metric is None:
                    continue
                vals = list(series.value or [])
                out[metric] = _summarize(counters[metric], [vals[k] for k in order if k < len(vals)])
        if (
            isinstance(entity, vim.VirtualMachine)
            and fetch(vc, entity, ["runtime.powerState"]).get("runtime.powerState") != "poweredOn"
        ):
            note = "VM is not powered on, so there is no real-time data."
        elif not out:
            note = "No real-time data returned (the object may be off or not reporting)."
        else:
            note = None
        return {
            "object": entity.name,
            "id": entity._moId,
            "from": timestamps[0] if timestamps else None,
            "to": timestamps[-1] if timestamps else None,
            "samples": len(timestamps),
            "metrics": out,
            "note": note,
        }


def task_summary(i: vim.TaskInfo) -> dict[str, Any]:
    return {
        "task_id": i.key,
        "name": i.descriptionId,
        "object": i.entityName,
        "object_id": i.entity._moId if i.entity is not None else None,
        "state": i.state,
        "progress": i.progress,
        "user": getattr(i.reason, "userName", None),
        "queued": iso(i.queueTime),
        "started": iso(i.startTime),
        "completed": iso(i.completeTime),
        "error": i.error.msg if i.error else None,
    }


def _severity(e: Any) -> str:
    name = type(e).__name__
    if "Failed" in name or "Error" in name:
        return "error"
    if "Warning" in name or "Lost" in name:
        return "warning"
    return "info"


def _event_object(e: Any) -> str | None:
    for attr in ("vm", "host", "computeResource", "ds", "net", "datacenter"):
        ref = getattr(e, attr, None)
        if ref is not None and getattr(ref, "name", None):
            return ref.name
    return None


def _summarize(counter: Any, values: list[int]) -> dict[str, Any]:
    unit = counter.unitInfo.key
    values = [v for v in values if v >= 0]
    scale, display_unit = {
        "percent": (100.0, "%"),
        "kiloBytes": (1024.0, "MB"),
        "kiloBytesPerSecond": (1.0, "KB/s"),
        "megaHertz": (1.0, "MHz"),
        "millisecond": (1.0, "ms"),
    }.get(unit, (1.0, unit))
    if not values:
        return {"unit": display_unit, "latest": None, "average": None, "max": None}
    return {
        "unit": display_unit,
        "latest": round(values[-1] / scale, 2),
        "average": round(sum(values) / len(values) / scale, 2),
        "max": round(max(values) / scale, 2),
    }
