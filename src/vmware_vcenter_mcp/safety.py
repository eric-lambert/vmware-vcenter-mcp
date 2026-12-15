"""Guardrails: read-only mode, confirmation for destructive tools, and error translation.

Every tool is registered through :class:`ToolRegistrar` with an :class:`Access` level:

* ``READ`` tools never change vCenter. They are always available.
* ``WRITE`` tools change vCenter in ways that are easy to undo (power on, create a
  snapshot, add a tag). They exist only in read-write mode.
* ``DESTRUCTIVE`` tools can lose data or cause an outage (delete, power off, revert a
  snapshot). They exist only in read-write mode, and must take a ``confirm: bool = False``
  argument and call :func:`require_confirmation` before doing anything.

In read-only mode, write and destructive tools are not registered at all, so the agent
never sees them.
"""

from __future__ import annotations

import functools
import inspect
import logging
from collections.abc import Callable
from enum import StrEnum
from typing import Any, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pyVmomi import vmodl

from .config import Mode, Settings
from .connection import VCenterError

log = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])


class Access(StrEnum):
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class ConfirmationRequired(ToolError):
    """A destructive tool was called without ``confirm=true``. Nothing was changed."""


def require_confirmation(confirm: bool, action: str) -> None:
    """Stop a destructive tool unless the caller passed ``confirm=true``.

    ``action`` completes the sentence "This will ...", e.g. "power off VM web01 (hard stop)".
    """
    if not confirm:
        raise ConfirmationRequired(
            f"Confirmation required. This will {action}. Nothing was changed. "
            "Check with the user, then call this tool again with confirm=true."
        )


def translate_errors[F: Callable[..., Any]](fn: F) -> F:
    """Turn vCenter failures into ToolErrors, so the agent sees the real reason.

    Without this, the MCP SDK hides any unexpected exception behind a generic message.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except VCenterError as exc:
            raise ToolError(str(exc)) from exc
        except vmodl.MethodFault as exc:
            raise ToolError(describe_fault(exc)) from exc

    return wrapper  # type: ignore[return-value]


def describe_fault(exc: vmodl.MethodFault) -> str:
    """A one-line description of a vSphere fault, even when vCenter sent no message."""
    name = type(exc).__name__.rsplit(".", 1)[-1]
    msg = exc.msg or "; ".join(m.message for m in exc.faultMessage or [] if getattr(m, "message", None))
    details = []
    for attr in ("name", "object", "property", "reason", "invalidProperty"):
        value = getattr(exc, attr, None)
        if value:
            details.append(f"{attr}={getattr(value, '_moId', value)}")
    text = f"vCenter fault {name}"
    if msg:
        text += f": {msg}"
    if details:
        text += f" ({', '.join(details)})"
    return text


class ToolRegistrar:
    """Registers tools on the server according to the configured mode."""

    def __init__(self, server: MCPServer, settings: Settings) -> None:
        self.server = server
        self.settings = settings
        self.registered: dict[str, Access] = {}
        self.hidden: dict[str, Access] = {}

    def __call__(
        self, access: Access, *, title: str | None = None, idempotent: bool | None = None
    ) -> Callable[[F], F]:
        def decorator(fn: F) -> F:
            name = fn.__name__
            if access is Access.DESTRUCTIVE:
                _check_confirm_param(fn)
            if access is not Access.READ and self.settings.mode is Mode.READ_ONLY:
                self.hidden[name] = access
                return fn
            self.server.add_tool(
                translate_errors(fn),
                name=name,
                title=title,
                annotations=ToolAnnotations(
                    title=title,
                    read_only_hint=access is Access.READ,
                    destructive_hint=access is Access.DESTRUCTIVE,
                    idempotent_hint=True if access is Access.READ else idempotent,
                    open_world_hint=False,
                ),
            )
            self.registered[name] = access
            return fn

        return decorator


def _check_confirm_param(fn: Callable[..., Any]) -> None:
    param = inspect.signature(fn).parameters.get("confirm")
    if param is None or param.default is not False:
        raise TypeError(f"Destructive tool {fn.__name__} must take a 'confirm: bool = False' parameter")
