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
