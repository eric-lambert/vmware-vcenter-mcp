# Notes for AI coding agents

- MCP server for vCenter 8.0.3. pyVmomi first; the vSphere REST API (`VCenter.rest`, `/api/...`) only for
  what pyVmomi can't do (tags, content library, ...).
- Uses the official `mcp` SDK **v2**: `from mcp.server.mcpserver import MCPServer` (FastMCP was renamed).
- Every tool goes through `ToolRegistrar` in `safety.py` with an `Access` level. Destructive tools take
  `confirm: bool = False` and call `require_confirmation(confirm, "<what will happen>")` before acting,
  after resolving the target so the message names it.
- Raise `VCenterError` or `ToolError` for failures the agent should read; vmodl faults are translated
  automatically.
- Homelab focus: recommend best practices in docs/log warnings, never block on them.
- Tests: `uv run pytest`. vcsim tests need `VCSIM_BIN`. vcsim has no `/api` REST, so REST code is
  tested with `httpx.MockTransport` (see tests/test_rest.py).
- Find objects with `inventory.find(vc, type, name_or_moid)`. List many with `inventory.collect()` (one
  property-collector call). For one object, read specific paths with `inventory.fetch()` instead of
  whole properties like `vm.runtime`/`vm.summary`: vcsim sends an empty FaultToleranceState enum that
  makes pyVmomi fail on those, and targeted paths are faster anyway.
- Tools return a dict (wrap lists in a named key): a bare list becomes one MCP content item per element,
  and an empty list becomes no content at all.
- Write tools start a vCenter task and return `wait_for_task(vc, task)` (tasks.py), which gives up after
  VCENTER_TASK_TIMEOUT and hands back the task ID for `get_task`.
- Known vcsim gaps (tests allow for them): no `UpdatePortGroup`; refuses the same standard port group name
  on a second host (real ESXi allows it); task `entityName` is the moid.
