"""Serving the MCP server over streamable HTTP, optionally behind a bearer token."""

from __future__ import annotations

import hmac
import json
import logging
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer

log = logging.getLogger(__name__)

LOCALHOST = ("127.0.0.1", "localhost", "::1")


class BearerTokenAuth:
    """ASGI middleware: every HTTP request must carry ``Authorization: Bearer <token>``.

    ``/healthz`` stays open so load balancers and Docker health checks work without the token.
    """

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            if scope.get("path") == "/healthz":
                await _respond(send, 200, {"status": "ok"})
                return
            given = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(given, self._expected):
                await _respond(send, 401, {"error": "missing or wrong bearer token"}, bearer=True)
                return
        await self.app(scope, receive, send)


async def _respond(send: Any, status: int, body: dict[str, Any], bearer: bool = False) -> None:
    payload = json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())]
    if bearer:
        headers.append((b"www-authenticate", b'Bearer realm="vmware-vcenter-mcp"'))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": payload})


def build_http_app(server: MCPServer, host: str, token: str | None) -> Any:
    app = server.streamable_http_app(host=host)
    return BearerTokenAuth(app, token) if token else app


def serve_http(server: MCPServer, host: str, port: int, token: str | None, log_level: str = "info") -> None:
    if not token:
        if host in LOCALHOST:
            log.warning("No VCENTER_MCP_HTTP_TOKEN set: anything on this machine can use the server.")
        else:
            log.warning(
                "No VCENTER_MCP_HTTP_TOKEN set and listening on %s: ANYONE who can reach this port can use "
                "your vCenter through this server. Recommended: set a token (openssl rand -hex 32) and put "
                "the server behind HTTPS.",
                host,
            )
    log.info("Serving MCP over HTTP at http://%s:%d/mcp", host, port)
    uvicorn.run(build_http_app(server, host, token), host=host, port=port, log_level=log_level.lower())
