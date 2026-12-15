from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from vmware_vcenter_mcp.config import Mode, Settings


def make_settings(mode: Mode = Mode.READ_ONLY, **overrides) -> Settings:
    env = {"VCENTER_HOST": "vcenter.invalid", "VCENTER_USER": "u", "VCENTER_PASSWORD": "p"}
    env["VCENTER_MCP_MODE"] = mode.value
    env.update(overrides)
    return Settings.from_env(env)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def _run_vcsim() -> Iterator[dict[str, str]]:
    binary = os.environ.get("VCSIM_BIN") or shutil.which("vcsim")
    if not binary:
        pytest.skip("vcsim not found (set VCSIM_BIN or put vcsim on PATH)")
    port = _free_port()
    proc = subprocess.Popen(
        [binary, "-l", f"127.0.0.1:{port}", "-username", "user", "-password", "pass"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.2)
    else:
        proc.kill()
        pytest.fail("vcsim did not start")
    try:
        yield {
            "VCENTER_HOST": "127.0.0.1",
            "VCENTER_PORT": str(port),
            "VCENTER_USER": "user",
            "VCENTER_PASSWORD": "pass",
            "VCENTER_VERIFY_SSL": "false",
        }
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="session")
def vcsim() -> Iterator[dict[str, str]]:
    """A vCenter simulator shared by read-only tests. Don't change anything in it."""
    with _run_vcsim() as env:
        yield env


@pytest.fixture
def fresh_vcsim() -> Iterator[dict[str, str]]:
    """A new vCenter simulator for one test, which may change anything in it."""
    with _run_vcsim() as env:
        yield env
