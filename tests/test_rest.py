"""The REST half of the connection layer, against a mocked vCenter /api."""

import json
from unittest import mock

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
        self.tags = {
            "tag-1": {"id": "tag-1", "name": "prod", "category_id": "cat-1", "description": ""},
            "tag-2": {"id": "tag-2", "name": "lab", "category_id": "cat-1", "description": "Lab"},
        }
        self.attached = {"vm-42": ["tag-1"]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/session" and request.method == "POST":
            if request.headers.get("authorization") != httpx.BasicAuth("u", "p")._auth_header:
                return httpx.Response(401, json={"error_type": "UNAUTHENTICATED", "messages": []})
            self.logins += 1
            self.valid_token = f"token-{self.logins}"
            return httpx.Response(201, json=self.valid_token)
        if request.headers.get("vmware-api-session-id") != self.valid_token:
            return httpx.Response(401, json={"error_type": "UNAUTHENTICATED"})
        path = request.url.path
        action = request.url.params.get("action")
        body = json.loads(request.content) if request.content else {}
        if request.method == "POST" and path == "/api/cis/tagging/category":
            new_id = f"cat-{len(self.categories) + 1}"
            self.categories[new_id] = {"id": new_id, **body}
            return httpx.Response(201, json=new_id)
        if request.method == "POST" and path == "/api/cis/tagging/tag":
            new_id = f"tag-{len(self.tags) + 1}"
            self.tags[new_id] = {"id": new_id, **body}
            return httpx.Response(201, json=new_id)
        if request.method == "DELETE" and path.startswith("/api/cis/tagging/tag/"):
            tag_id = path.rsplit("/", 1)[1]
            self.tags.pop(tag_id)
            for tags in self.attached.values():
                if tag_id in tags:
                    tags.remove(tag_id)
            return httpx.Response(204)
        if request.method == "DELETE" and path.startswith("/api/cis/tagging/category/"):
            cat_id = path.rsplit("/", 1)[1]
            self.categories.pop(cat_id)
            self.tags = {k: v for k, v in self.tags.items() if v["category_id"] != cat_id}
            return httpx.Response(204)
        if path.startswith("/api/cis/tagging/tag-association/") and action in ("attach", "detach"):
            tag_id = path.rsplit("/", 1)[1]
            tags = self.attached.setdefault(body["object_id"]["id"], [])
            if action == "attach" and tag_id not in tags:
                tags.append(tag_id)
            if action == "detach" and tag_id in tags:
                tags.remove(tag_id)
            return httpx.Response(204)
        if path == "/api/cis/tagging/tag":
            return httpx.Response(200, json=list(self.tags))
        if path.startswith("/api/cis/tagging/tag/"):
            return httpx.Response(200, json=self.tags[path.rsplit("/", 1)[1]])
        if path == "/api/cis/tagging/tag-association" and action == "list-attached-tags":
            obj = json.loads(request.content)["object_id"]
            assert obj["type"] == "VirtualMachine"
            return httpx.Response(200, json=self.attached.get(obj["id"], []))
        if path.startswith("/api/cis/tagging/tag-association/") and action == "list-attached-objects":
            tag = path.rsplit("/", 1)[1]
            return httpx.Response(
                200, json=[{"id": o, "type": "VirtualMachine"} for o, t in self.attached.items() if tag in t]
            )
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
    assert json.loads(r.content[0].text)["categories"][0]["name"] == "env"
    assert "VirtualMachine" in r.content[0].text


async def test_list_tags_filtered_by_category():
    vc = make_vc(FakeVCenterApi())
    server, _, _ = build_server(vc.settings, vc)
    async with Client(server) as c:
        r = await c.call_tool("list_tags", {"category": "env"})
        assert not r.is_error, r.content
        data = json.loads(r.content[0].text)
        assert [t["name"] for t in data["tags"]] == ["lab", "prod"]
        assert {t["category"] for t in data["tags"]} == {"env"}
        r = await c.call_tool("list_tags", {"category": "nope"})
        assert r.is_error and "No tag category" in r.content[0].text


async def test_object_tags_and_tagged_objects():
    vc = make_vc(FakeVCenterApi())
    server, _, _ = build_server(vc.settings, vc)
    fake_vm = mock.Mock(_moId="vm-42")
    fake_vm.name = "web01"
    with (
        mock.patch("vmware_vcenter_mcp.tools.tags.find", return_value=fake_vm),
        mock.patch("vmware_vcenter_mcp.tools.tags.VIM_TYPES", {"vm": lambda moid, stub: fake_vm}),
        mock.patch.object(type(vc), "si", new_callable=mock.PropertyMock),
    ):
        async with Client(server) as c:
            r = await c.call_tool("get_object_tags", {"object_type": "vm", "name": "web01"})
            assert not r.is_error, r.content
            data = json.loads(r.content[0].text)
            assert data["object"] == "web01" and [t["name"] for t in data["tags"]] == ["prod"]
            r = await c.call_tool("list_tagged_objects", {"tag": "prod"})
            assert not r.is_error, r.content
            data = json.loads(r.content[0].text)
            assert data["objects"] == [{"type": "vm", "id": "vm-42", "name": "web01"}]


async def test_tag_write_tools():
    api = FakeVCenterApi()
    vc = make_vc(api, VCENTER_MCP_MODE="read-write")
    server, _, _ = build_server(vc.settings, vc)
    fake_vm = mock.Mock(_moId="vm-7")
    fake_vm.name = "db01"
    with mock.patch("vmware_vcenter_mcp.tools.tags.find", return_value=fake_vm):
        async with Client(server) as c:

            async def ok(tool, **args):
                r = await c.call_tool(tool, args)
                assert not r.is_error, r.content
                return json.loads(r.content[0].text)

            cat = await ok(
                "create_tag_category", name="tier", object_types=["vm"], multiple_tags_per_object=False
            )
            assert api.categories[cat["id"]]["associable_types"] == ["VirtualMachine"]
            assert api.categories[cat["id"]]["cardinality"] == "SINGLE"
            tag = await ok("create_tag", name="gold", category="tier")
            assert api.tags[tag["id"]]["category_id"] == cat["id"]

            await ok("attach_tag", tag="gold", object_type="vm", name="db01")
            assert api.attached["vm-7"] == [tag["id"]]
            await ok("detach_tag", tag="gold", object_type="vm", name="db01")
            assert api.attached["vm-7"] == []

            r = await c.call_tool("delete_tag", {"tag": "gold"})
            assert r.is_error and "Confirmation required" in r.content[0].text
            assert tag["id"] in api.tags
            await ok("delete_tag", tag="gold", confirm=True)
            assert tag["id"] not in api.tags

            r = await c.call_tool("delete_tag_category", {"category": "tier"})
            assert r.is_error and "delete tag category 'tier'" in r.content[0].text
            await ok("delete_tag_category", category="tier", confirm=True)
            assert cat["id"] not in api.categories
