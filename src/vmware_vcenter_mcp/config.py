"""Settings, read from environment variables.

Every setting has a ``VCENTER_`` or ``VCENTER_MCP_`` environment variable. See README.md
for the full list.
"""

from __future__ import annotations

import logging
import os
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field, SecretStr, field_validator

log = logging.getLogger(__name__)

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class Mode(StrEnum):
    """What the server is allowed to do to vCenter."""

    READ_ONLY = "read-only"
    """Only tools that never change anything are exposed. The default."""

    READ_WRITE = "read-write"
    """Write tools are exposed too. Destructive ones still need ``confirm=true``."""


class ConfigError(ValueError):
    """The settings are missing or invalid."""


class Settings(BaseModel):
    host: str = Field(description="vCenter host name or IP, without https://")
    user: str
    password: SecretStr
    port: int = 443
    verify_ssl: bool = True
    ca_bundle: Path | None = None
    mode: Mode = Mode.READ_ONLY
    timeout: float = 60.0
    task_timeout: float = 600.0

    @field_validator("host")
    @classmethod
    def _strip_scheme(cls, v: str) -> str:
        v = v.strip()
        for prefix in ("https://", "http://"):
            if v.lower().startswith(prefix):
                v = v[len(prefix) :]
        return v.rstrip("/")

    @property
    def base_url(self) -> str:
        return f"https://{self.host}" if self.port == 443 else f"https://{self.host}:{self.port}"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ if env is None else env)
        if not env.get("VCENTER_PASSWORD") and env.get("VCENTER_PASSWORD_FILE"):
            # For Docker secrets and systemd credentials: keep the password out of the environment.
            try:
                env["VCENTER_PASSWORD"] = (
                    Path(env["VCENTER_PASSWORD_FILE"]).read_text(encoding="utf-8").strip()
                )
            except OSError as exc:
                raise ConfigError(f"Can't read VCENTER_PASSWORD_FILE: {exc}") from exc
        missing = [k for k in ("VCENTER_HOST", "VCENTER_USER", "VCENTER_PASSWORD") if not env.get(k)]
        if missing:
            raise ConfigError(
                f"Missing required environment variable(s): {', '.join(missing)}"
                + (" (or VCENTER_PASSWORD_FILE)" if "VCENTER_PASSWORD" in missing else "")
            )
        try:
            settings = cls(
                host=env["VCENTER_HOST"],
                user=env["VCENTER_USER"],
                password=SecretStr(env["VCENTER_PASSWORD"]),
                port=int(env.get("VCENTER_PORT", "443")),
                verify_ssl=_parse_bool(env.get("VCENTER_VERIFY_SSL", "true"), "VCENTER_VERIFY_SSL"),
                ca_bundle=Path(env["VCENTER_CA_BUNDLE"]) if env.get("VCENTER_CA_BUNDLE") else None,
                mode=_parse_mode(env.get("VCENTER_MCP_MODE", Mode.READ_ONLY.value)),
                timeout=float(env.get("VCENTER_TIMEOUT", "60")),
                task_timeout=float(env.get("VCENTER_TASK_TIMEOUT", "600")),
            )
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        settings.warn_about_risky_choices()
        return settings

    def warn_about_risky_choices(self) -> None:
        """Best practices are recommended, never enforced: log a warning and carry on."""
        if not self.verify_ssl:
            log.warning(
                "TLS certificate verification is OFF (VCENTER_VERIFY_SSL=false). Fine for a lab, but "
                "anyone on the network path could intercept your vCenter credentials. Recommended: "
                "keep verification on and set VCENTER_CA_BUNDLE to your vCenter's root CA "
                "(download it from https://<vcenter>/certs/download.zip)."
            )
        if self.user.lower().startswith("administrator@"):
            log.warning(
                "Connecting as %s. Recommended: a dedicated service account with only the "
                "privileges the agent needs.",
                self.user,
            )
        if self.mode is Mode.READ_WRITE:
            log.warning("Running in read-write mode: the agent can change your vCenter.")


def _parse_bool(value: str, name: str) -> bool:
    v = value.strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    raise ConfigError(f"{name} must be true or false, got {value!r}")


def _parse_mode(value: str) -> Mode:
    v = value.strip().lower().replace("_", "-")
    aliases = {"ro": Mode.READ_ONLY, "rw": Mode.READ_WRITE}
    if v in aliases:
        return aliases[v]
    try:
        return Mode(v)
    except ValueError:
        raise ConfigError(f"VCENTER_MCP_MODE must be read-only or read-write, got {value!r}") from None
