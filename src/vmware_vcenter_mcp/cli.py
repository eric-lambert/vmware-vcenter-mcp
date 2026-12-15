"""Command line entry point: ``vmware-vcenter-mcp``."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from . import __version__
from .config import ConfigError, Settings
from .server import build_server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="vmware-vcenter-mcp",
        description="MCP server for VMware vCenter. Configure it with VCENTER_* environment variables.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="stdio (default) for a local agent; streamable-http to serve over HTTP",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("VCENTER_MCP_HTTP_HOST", "127.0.0.1"),
        help="HTTP bind address (streamable-http only; default 127.0.0.1, use 0.0.0.0 for all interfaces)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("VCENTER_MCP_HTTP_PORT", "8000")),
        help="HTTP port (streamable-http only; default 8000)",
    )
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run every read tool once against your vCenter (always read-only) and print the results",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    # stdout carries the MCP protocol on stdio, so logs must go to stderr.
    logging.basicConfig(
        level=args.log_level, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # One line per vCenter REST call is noise unless you're debugging.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.DEBUG if args.log_level == "DEBUG" else logging.WARNING)

    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"vmware-vcenter-mcp: {exc}", file=sys.stderr)
        sys.exit(2)

    if args.self_test:
        import anyio

        from .selftest import run_self_test

        sys.exit(anyio.run(run_self_test, settings))

    server, _, _ = build_server(settings)
    if args.transport == "stdio":
        server.run("stdio")
    else:
        from .http import serve_http

        serve_http(server, args.host, args.port, _http_token(), args.log_level)


def _http_token() -> str | None:
    """VCENTER_MCP_HTTP_TOKEN, or the contents of the file named by VCENTER_MCP_HTTP_TOKEN_FILE."""
    token = os.environ.get("VCENTER_MCP_HTTP_TOKEN")
    path = os.environ.get("VCENTER_MCP_HTTP_TOKEN_FILE")
    if not token and path:
        try:
            with open(path, encoding="utf-8") as f:
                token = f.read().strip()
        except OSError as exc:
            print(f"vmware-vcenter-mcp: can't read VCENTER_MCP_HTTP_TOKEN_FILE: {exc}", file=sys.stderr)
            sys.exit(2)
    return token or None
