"""Connections to vCenter: one pyVmomi (SOAP) session and one REST session.

pyVmomi covers most of the vSphere API. The REST API (``/api``) is used only for what
pyVmomi can't reach, such as tags and content libraries.

Both sessions are opened lazily on first use, so the MCP server starts even when vCenter
is unreachable, and both log in again on their own when vCenter expires the session.
"""

from __future__ import annotations

import contextlib
import logging
import ssl
import threading
from typing import Any

import httpx
from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim, vmodl

from .config import Settings

log = logging.getLogger(__name__)


class VCenterError(RuntimeError):
    """vCenter refused or failed a request. The message is safe to show the agent."""


def build_ssl_context(settings: Settings) -> ssl.SSLContext:
    if not settings.verify_ssl:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context(cafile=str(settings.ca_bundle) if settings.ca_bundle else None)


class VCenter:
    """Shared access to one vCenter for all tools. Safe to use from several threads."""

    def __init__(self, settings: Settings, *, rest_transport: httpx.BaseTransport | None = None) -> None:
        self.settings = settings
        self._rest_transport = rest_transport  # tests inject a mock here
        self._ssl = build_ssl_context(settings)
        self._si: vim.ServiceInstance | None = None
        self._si_lock = threading.Lock()
        self._rest: httpx.Client | None = None
        self._rest_token: str | None = None
        self._rest_lock = threading.Lock()

    # ------------------------------------------------------------------ pyVmomi (SOAP)

    @property
    def si(self) -> vim.ServiceInstance:
        """The pyVmomi ServiceInstance, logged in. Reconnects if the session expired."""
        with self._si_lock:
            if self._si is not None and self._session_alive(self._si):
                return self._si
            if self._si is not None:
                log.info("vCenter SOAP session expired, logging in again")
            self._si = self._connect_soap()
            return self._si

    @property
    def content(self) -> vim.ServiceInstanceContent:
        return self.si.RetrieveContent()

    def _connect_soap(self) -> vim.ServiceInstance:
        s = self.settings
        try:
            si = SmartConnect(
                host=s.host,
                port=s.port,
                user=s.user,
                pwd=s.password.get_secret_value(),
                sslContext=self._ssl,
                httpConnectionTimeout=int(s.timeout),
            )
        except vim.fault.InvalidLogin as exc:
            raise VCenterError(f"vCenter rejected the login for {s.user}: {exc.msg}") from exc
        except ssl.SSLCertVerificationError as exc:
            raise VCenterError(_ssl_hint(exc)) from exc
        except (OSError, ConnectionError) as exc:
            raise VCenterError(f"Cannot reach vCenter at {s.base_url}: {exc}") from exc
        log.info("Connected to %s (%s)", s.host, si.content.about.fullName)
        return si

    @staticmethod
    def _session_alive(si: vim.ServiceInstance) -> bool:
        try:
            return si.content.sessionManager.currentSession is not None
        except (vmodl.MethodFault, OSError, ConnectionError):
            return False

    # ------------------------------------------------------------------ REST (/api)

    def rest(self, method: str, path: str, **kwargs: Any) -> Any:
        """Call the vSphere REST API and return the decoded JSON (or None for an empty body).

        ``path`` starts with ``/api``, e.g. ``/api/cis/tagging/category``.
        """
        with self._rest_lock:
            client = self._rest_client()
            if self._rest_token is None:
                self._rest_login(client)
        resp = self._rest_send(client, method, path, **kwargs)
        if resp.status_code == 401:
            log.info("vCenter REST session expired, logging in again")
            with self._rest_lock:
                self._rest_login(client)
            resp = self._rest_send(client, method, path, **kwargs)
        if resp.is_error:
            raise VCenterError(f"REST {method} {path} failed ({resp.status_code}): {_rest_message(resp)}")
        return resp.json() if resp.content else None

    def _rest_client(self) -> httpx.Client:
        if self._rest is None:
            self._rest = httpx.Client(
                base_url=self.settings.base_url,
                verify=self._ssl,
                timeout=self.settings.timeout,
                transport=self._rest_transport,
            )
        return self._rest

    def _rest_login(self, client: httpx.Client) -> None:
        s = self.settings
        try:
            resp = client.post("/api/session", auth=(s.user, s.password.get_secret_value()))
        except httpx.ConnectError as exc:
            if isinstance(exc.__context__, ssl.SSLCertVerificationError):
                raise VCenterError(_ssl_hint(exc.__context__)) from exc
            raise VCenterError(f"Cannot reach vCenter REST API at {s.base_url}: {exc}") from exc
        if resp.status_code == 401:
            raise VCenterError(f"vCenter REST API rejected the login for {s.user}")
        if resp.is_error:
            raise VCenterError(f"vCenter REST login failed ({resp.status_code}): {_rest_message(resp)}")
        self._rest_token = resp.json()

    def _rest_send(self, client: httpx.Client, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = {"vmware-api-session-id": self._rest_token or "", **kwargs.pop("headers", {})}
        try:
            return client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise VCenterError(f"REST {method} {path} failed: {exc}") from exc

    # ------------------------------------------------------------------ lifecycle

    def close(self) -> None:
        with self._si_lock:
            if self._si is not None:
                with contextlib.suppress(Exception):
                    Disconnect(self._si)
                self._si = None
        with self._rest_lock:
            if self._rest is not None:
                if self._rest_token:
                    with contextlib.suppress(httpx.HTTPError):
                        self._rest.delete("/api/session", headers={"vmware-api-session-id": self._rest_token})
                self._rest.close()
                self._rest = None
                self._rest_token = None


def _ssl_hint(exc: BaseException) -> str:
    return (
        f"TLS certificate verification failed ({exc}). vCenter probably uses its own CA. "
        "Recommended: set VCENTER_CA_BUNDLE to the vCenter root CA "
        "(from https://<vcenter>/certs/download.zip). "
        "Lab shortcut: set VCENTER_VERIFY_SSL=false."
    )


def _rest_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:300]
    if isinstance(body, dict):
        msgs = body.get("messages") or []
        texts = [m.get("default_message") for m in msgs if isinstance(m, dict) and m.get("default_message")]
        if texts:
            return "; ".join(texts)
        if body.get("error_type"):
            return str(body["error_type"])
    return str(body)[:300]
