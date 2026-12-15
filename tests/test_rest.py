"""The REST half of the connection layer, against a mocked vCenter /api."""

import httpx
import pytest
from mcp import Client

from vmware_vcenter_mcp.connection import VCenter, VCenterError
from vmware_vcenter_mcp.server import build_server

from .conftest import make_settings

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FakeVCenterApi:
    def __init__(self):
        self.logins = 0
        self.valid_token = None
        self.categories = {
            "cat-1": {
                "id": "cat-1",
                "name": "env",
                "description": "Environment",
                "cardinality": "SINGLE",
                "associable_types": ["VirtualMachine"],
            }
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/session" and request.method == "POST":
            if request.headers.get("authorization") != httpx.BasicAuth("u", "p")._auth_header:
                return httpx.Response(401, json={"error_type": "UNAUTHENTICATED", "messages": []})
            self.logins += 1
            self.valid_token = f"token-{self.logins}"
            return httpx.Response(201, json=self.valid_token)
        if request.headers.get("vmware-api-session-id") != self.valid_token:
            return httpx.Response(401, json={"error_type": "UNAUTHENTICATED"})
        if request.url.path == "/api/cis/tagging/category":
            return httpx.Response(200, json=list(self.categories))
        if request.url.path.startswith("/api/cis/tagging/category/"):
            cat = self.categories.get(request.url.path.rsplit("/", 1)[1])
            if cat is None:
                return httpx.Response(
                    404,
                    json={"error_type": "NOT_FOUND", "messages": [{"default_message": "Category not found"}]},
                )
            return httpx.Response(200, json=cat)
        return httpx.Response(404)


def make_vc(api, **env):
    return VCenter(make_settings(**env), rest_transport=httpx.MockTransport(api))


def test_login_once_and_reuse_session():
    api = FakeVCenterApi()
    vc = make_vc(api)
    assert vc.rest("GET", "/api/cis/tagging/category") == ["cat-1"]
    assert vc.rest("GET", "/api/cis/tagging/category") == ["cat-1"]
    assert api.logins == 1


def test_relogin_when_session_expires():
    api = FakeVCenterApi()
    vc = make_vc(api)
    vc.rest("GET", "/api/cis/tagging/category")
    api.valid_token = "expired-on-server"
    assert vc.rest("GET", "/api/cis/tagging/category") == ["cat-1"]
    assert api.logins == 2


def test_error_message_from_vcenter():
    vc = make_vc(FakeVCenterApi())
    with pytest.raises(VCenterError, match="Category not found"):
        vc.rest("GET", "/api/cis/tagging/category/nope")


def test_bad_credentials():
    vc = make_vc(FakeVCenterApi(), VCENTER_PASSWORD="wrong")
    with pytest.raises(VCenterError, match="rejected the login"):
        vc.rest("GET", "/api/cis/tagging/category")


async def test_list_tag_categories_tool():
    vc = make_vc(FakeVCenterApi())
    server, _, _ = build_server(vc.settings, vc)
    async with Client(server) as c:
        r = await c.call_tool("list_tag_categories", {})
    assert not r.is_error, r.content
    assert '"name": "env"' in r.content[0].text
    assert "VirtualMachine" in r.content[0].text
