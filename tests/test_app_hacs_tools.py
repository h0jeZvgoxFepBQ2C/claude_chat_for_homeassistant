"""Home Assistant Apps (Supervisor) and HACS tools, against a mocked
Supervisor client and a fake HACS that registers the same websocket
commands as the real one."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.helpers.dispatcher import async_dispatcher_send

from custom_components.claude_chat.storage import SessionStore
from custom_components.claude_chat.tools import (
    TOOL_DEFINITIONS,
    ToolRegistry,
    _target_key,
    tool_definitions,
)

APP_TOOLS = {"list_apps", "list_app_repositories", "propose_app_repository_add",
             "propose_app_install", "propose_app_action"}
HACS_TOOLS = {"list_hacs_repositories", "propose_hacs_repository_add", "propose_hacs_download"}


@pytest.fixture
async def setup(hass):
    store = SessionStore(hass)
    await store.async_load()
    session = await store.create()
    return ToolRegistry(hass, store), store, session.id


async def _stage(tools, store, sid, name, args):
    result = await tools.call(name, {**args, "summary": "x"}, sid, "tu1")
    assert "pending_change_id" in result, result
    return result, store.get_or_raise(sid).pending_changes[-1]


# --- Supervisor fake -----------------------------------------------------------


def _app(slug, name, state="started", installed=True, update=False, repo="core", available=True):
    return SimpleNamespace(
        slug=slug, name=name, description=f"{name} app", state=state, version="1.0",
        version_latest="1.1" if update else "1.0", update_available=update,
        repository=repo, installed=installed, available=available,
    )


class FakeSupervisor:
    def __init__(self):
        self.installed = {"core_ssh": _app("core_ssh", "Terminal & SSH")}
        self.store_apps = [
            _app("core_ssh", "Terminal & SSH"),
            _app("core_mosquitto", "Mosquitto broker", installed=False, state=None),
            _app("abc_zigbee2mqtt", "Zigbee2MQTT", installed=False, state=None, repo="abc"),
        ]
        self.repos = [SimpleNamespace(slug="core", name="Official", source="core", url="https://home-assistant.io/addons", maintainer="HA")]
        self.addons = SimpleNamespace(
            list=AsyncMock(side_effect=lambda: list(self.installed.values())),
            start_addon=AsyncMock(), stop_addon=AsyncMock(), restart_addon=AsyncMock(),
            uninstall_addon=AsyncMock(),
        )
        self.store = SimpleNamespace(
            addons_list=AsyncMock(side_effect=lambda: list(self.store_apps)),
            repositories_list=AsyncMock(side_effect=lambda: list(self.repos)),
            add_repository=AsyncMock(side_effect=self._add_repo),
            remove_repository=AsyncMock(),
            install_addon=AsyncMock(),
            update_addon=AsyncMock(),
        )

    async def _add_repo(self, options):
        self.repos.append(SimpleNamespace(slug="abc", name="Community", source=options.repository,
                                          url=options.repository, maintainer="x"))


@pytest.fixture
def supervisor(hass):
    hass.config.components.add("hassio")
    fake = FakeSupervisor()
    with patch("custom_components.claude_chat.app_tools._supervisor_client", return_value=fake):
        yield fake


async def test_app_tools_only_offered_with_hassio(hass):
    names = {d["name"] for d in tool_definitions(hass)}
    assert not names & (APP_TOOLS | HACS_TOOLS)
    assert {d["name"] for d in TOOL_DEFINITIONS} == names
    hass.config.components.add("hassio")
    hass.config.components.add("hacs")
    names = {d["name"] for d in tool_definitions(hass)}
    assert APP_TOOLS | HACS_TOOLS <= names


async def test_app_tools_error_without_hassio(setup):
    tools, _, sid = setup
    result = await tools.call("list_apps", {}, sid)
    assert "hassio is not loaded" in result["error"]
    result = await tools.call("propose_app_install", {"slug": "x", "summary": "x"}, sid)
    assert "error" in result


async def test_list_apps_and_repositories(setup, supervisor):
    tools, _, sid = setup
    listed = await tools.call("list_apps", {}, sid)
    assert [a["slug"] for a in listed["installed"]] == ["core_ssh"]
    assert listed["installed"][0]["state"] == "started"
    assert "store" not in listed
    listed = await tools.call("list_apps", {"search": "zigbee"}, sid)
    assert [a["slug"] for a in listed["store"]] == ["abc_zigbee2mqtt"]
    listed = await tools.call("list_apps", {"repository": "core"}, sid)
    assert [a["slug"] for a in listed["store"]] == ["core_mosquitto"]  # installed ones excluded
    repos = await tools.call("list_app_repositories", {}, sid)
    assert repos["repositories"][0]["slug"] == "core"


async def test_app_repository_add_apply_and_undo(setup, supervisor):
    tools, store, sid = setup
    url = "https://github.com/someone/addons.git"
    _, change = await _stage(tools, store, sid, "propose_app_repository_add", {"url": url})
    assert change.payload["url"] == "https://github.com/someone/addons"
    assert change.display_title == "github.com/someone/addons"
    applied = await tools.apply_pending_change(change)
    assert applied["ok"] and applied["repository"] == "abc"
    assert supervisor.store.add_repository.await_args.args[0].repository == change.payload["url"]
    assert (await tools.revert_change(change))["ok"]
    supervisor.store.remove_repository.assert_awaited_once_with("abc")
    # Already present now → refused.
    again = await tools.call("propose_app_repository_add", {"url": url, "summary": "x"}, sid)
    assert "already added" in again["error"]


async def test_app_install_apply_undo(setup, supervisor):
    tools, store, sid = setup
    assert "already installed" in (await tools.call(
        "propose_app_install", {"slug": "core_ssh", "summary": "x"}, sid))["error"]
    assert "Unknown app" in (await tools.call(
        "propose_app_install", {"slug": "nope", "summary": "x"}, sid))["error"]
    _, change = await _stage(tools, store, sid, "propose_app_install", {"slug": "core_mosquitto"})
    assert change.display_title == "Mosquitto broker"
    assert (await tools.apply_pending_change(change))["ok"]
    supervisor.store.install_addon.assert_awaited_once_with("core_mosquitto")
    assert change.undo == {"type": "app", "op": "uninstall", "slug": "core_mosquitto"}
    assert (await tools.revert_change(change))["ok"]
    supervisor.addons.uninstall_addon.assert_awaited_once_with("core_mosquitto")


async def test_app_action_stop_undo_and_validation(setup, supervisor):
    tools, store, sid = setup
    assert "already running" in (await tools.call(
        "propose_app_action", {"slug": "core_ssh", "action": "start", "summary": "x"}, sid))["error"]
    assert "up to date" in (await tools.call(
        "propose_app_action", {"slug": "core_ssh", "action": "update", "summary": "x"}, sid))["error"]
    assert "not installed" in (await tools.call(
        "propose_app_action", {"slug": "core_mosquitto", "action": "stop", "summary": "x"}, sid))["error"]
    _, change = await _stage(tools, store, sid, "propose_app_action", {"slug": "core_ssh", "action": "stop"})
    assert (await tools.apply_pending_change(change))["ok"]
    supervisor.addons.stop_addon.assert_awaited_once_with("core_ssh")
    assert (await tools.revert_change(change))["ok"]
    supervisor.addons.start_addon.assert_awaited_once_with("core_ssh")


async def test_app_uninstall_and_update_have_no_undo(setup, supervisor):
    tools, store, sid = setup
    supervisor.installed["core_ssh"] = _app("core_ssh", "Terminal & SSH", update=True)
    _, change = await _stage(tools, store, sid, "propose_app_action", {"slug": "core_ssh", "action": "update"})
    assert change.highlights[0]["before"] == "1.0" and change.highlights[0]["after"] == "1.1"
    assert (await tools.apply_pending_change(change))["ok"]
    supervisor.store.update_addon.assert_awaited_once_with("core_ssh")
    assert change.undo is None
    _, change = await _stage(tools, store, sid, "propose_app_action", {"slug": "core_ssh", "action": "uninstall"})
    assert (await tools.apply_pending_change(change))["ok"]
    assert change.undo is None


async def test_app_supersede_same_slug(setup, supervisor):
    tools, store, sid = setup
    await _stage(tools, store, sid, "propose_app_action", {"slug": "core_ssh", "action": "restart"})
    _, change = await _stage(tools, store, sid, "propose_app_action", {"slug": "core_ssh", "action": "stop"})
    pending = [c for c in store.get_or_raise(sid).pending_changes if c.status == "pending"]
    assert [c.id for c in pending] == [change.id]
    assert _target_key(change) == "app:core_ssh"


async def test_app_apply_reports_supervisor_errors(setup, supervisor):
    tools, store, sid = setup
    _, change = await _stage(tools, store, sid, "propose_app_install", {"slug": "core_mosquitto"})
    supervisor.store.install_addon.side_effect = RuntimeError("no space left")
    result = await tools.apply_pending_change(change)
    assert "no space left" in result["error"]
    assert change.undo is None


# --- HACS fake -----------------------------------------------------------------


class FakeHacs:
    """State behind the fake websocket commands (shapes as in HACS 2.x)."""

    version = "2.0.5"

    def __init__(self):
        self.repos = {
            "1": self._repo("1", "piitaya/lovelace-mushroom", "plugin", installed=True, version="v4.0.0"),
            "2": self._repo("2", "AlexxIT/WebRTC", "integration", stars=2000),
        }
        self.downloads = []
        self.removed = []

    @staticmethod
    def _repo(rid, full_name, category, installed=False, version=None, custom=False, stars=100):
        return {"id": rid, "full_name": full_name, "name": full_name.split("/")[1],
                "category": category, "installed": installed, "installed_version": version,
                "available_version": "v9.9.9", "pending_upgrade": False, "custom": custom,
                "description": f"{full_name} repo", "stars": stars}


def _register_fake_hacs(hass, fake):
    @websocket_api.websocket_command({vol.Required("type"): "hacs/repositories/list"})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_list(hass, connection, msg):
        connection.send_message(websocket_api.result_message(msg["id"], [dict(r) for r in fake.repos.values()]))

    @websocket_api.websocket_command({vol.Required("type"): "hacs/repositories/add",
                                      vol.Required("repository"): str, vol.Required("category"): str})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_add(hass, connection, msg):
        if msg["repository"].startswith("bad/"):
            async_dispatcher_send(hass, "hacs_dispatch_error", {"message": "Repository structure not compliant"})
        else:
            rid = str(100 + len(fake.repos))
            fake.repos[rid] = fake._repo(rid, msg["repository"], msg["category"], custom=True)
        connection.send_message(websocket_api.result_message(msg["id"], {}))

    @websocket_api.websocket_command({vol.Required("type"): "hacs/repositories/remove",
                                      vol.Required("repository"): str})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_remove_repo(hass, connection, msg):
        fake.repos.pop(msg["repository"])
        connection.send_message(websocket_api.result_message(msg["id"], {}))

    @websocket_api.websocket_command({vol.Required("type"): "hacs/repository/info",
                                      vol.Required("repository_id"): str})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_info(hass, connection, msg):
        connection.send_message(websocket_api.result_message(msg["id"], fake.repos[msg["repository_id"]]))

    @websocket_api.websocket_command({vol.Required("type"): "hacs/repository/download",
                                      vol.Required("repository"): str, vol.Optional("version"): str})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_download(hass, connection, msg):
        repo = fake.repos[msg["repository"]]
        if repo["full_name"] == "broken/thing":
            connection.send_error(msg["id"], "error", "No releases found")
            return
        repo.update(installed=True, installed_version=msg.get("version") or repo["available_version"])
        fake.downloads.append((msg["repository"], msg.get("version")))
        connection.send_message(websocket_api.result_message(msg["id"], {}))

    @websocket_api.websocket_command({vol.Required("type"): "hacs/repository/remove",
                                      vol.Required("repository"): str})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_remove_download(hass, connection, msg):
        fake.repos[msg["repository"]].update(installed=False, installed_version=None)
        fake.removed.append(msg["repository"])
        connection.send_message(websocket_api.result_message(msg["id"], {}))

    for handler in (ws_list, ws_add, ws_remove_repo, ws_info, ws_download, ws_remove_download):
        websocket_api.async_register_command(hass, handler)


@pytest.fixture
def hacs(hass):
    fake = FakeHacs()
    hass.config.components.add("hacs")
    hass.data["hacs"] = SimpleNamespace(version=fake.version)
    _register_fake_hacs(hass, fake)
    return fake


async def test_hacs_not_loaded(setup):
    tools, _, sid = setup
    result = await tools.call("list_hacs_repositories", {}, sid)
    assert "not installed" in result["error"]


async def test_hacs_api_changed_gives_clear_error(setup, hass):
    tools, _, sid = setup
    hass.config.components.add("hacs")
    hass.data["hacs"] = SimpleNamespace(version="3.0.0")
    result = await tools.call("list_hacs_repositories", {}, sid)
    assert result["error"].startswith("HACS API changed or not available (HACS version 3.0.0)")


async def test_list_hacs_repositories(setup, hacs):
    tools, _, sid = setup
    listed = await tools.call("list_hacs_repositories", {}, sid)
    assert listed["count"] == 2
    assert listed["repositories"][0]["full_name"] == "piitaya/lovelace-mushroom"  # installed first
    listed = await tools.call("list_hacs_repositories", {"category": "integration"}, sid)
    assert [r["full_name"] for r in listed["repositories"]] == ["AlexxIT/WebRTC"]
    listed = await tools.call("list_hacs_repositories", {"installed": True, "search": "mush"}, sid)
    assert listed["count"] == 1
    listed = await tools.call("list_hacs_repositories", {"limit": 1}, sid)
    assert listed["truncated"] is True


async def test_hacs_repository_add_apply_undo(setup, hacs):
    tools, store, sid = setup
    _, change = await _stage(tools, store, sid, "propose_hacs_repository_add",
                             {"repository": "https://github.com/someone/my-card", "category": "dashboard"})
    assert change.payload == {"repository": "someone/my-card", "category": "plugin"}
    applied = await tools.apply_pending_change(change)
    assert applied["ok"], applied
    rid = applied["repository_id"]
    assert hacs.repos[rid]["custom"] is True
    assert (await tools.revert_change(change))["ok"]
    assert rid not in hacs.repos
    exists = await tools.call("propose_hacs_repository_add",
                              {"repository": "AlexxIT/WebRTC", "category": "integration", "summary": "x"}, sid)
    assert "already in HACS" in exists["error"]


async def test_hacs_repository_add_failure_surfaces_hacs_message(setup, hacs):
    tools, store, sid = setup
    _, change = await _stage(tools, store, sid, "propose_hacs_repository_add",
                             {"repository": "bad/repo", "category": "integration"})
    result = await tools.apply_pending_change(change)
    assert "Repository structure not compliant" in result["error"]


async def test_hacs_download_integration_apply_undo(setup, hacs):
    tools, store, sid = setup
    result, change = await _stage(tools, store, sid, "propose_hacs_download", {"repository": "alexxit/webrtc"})
    assert "restart" in result["note"].lower()
    assert change.payload["repository"] == "AlexxIT/WebRTC"
    assert any("Restart" in h["label"] for h in change.highlights)
    applied = await tools.apply_pending_change(change)
    assert applied["ok"] and applied["restart_required"] is True
    assert applied["installed_version"] == "v9.9.9"
    assert hacs.downloads == [("2", None)]
    assert (await tools.revert_change(change))["ok"]
    assert hacs.removed == ["2"] and hacs.repos["2"]["installed"] is False


async def test_hacs_download_of_installed_needs_version_and_has_no_undo(setup, hacs):
    tools, store, sid = setup
    up_to_date = await tools.call("propose_hacs_download", {"repository": "piitaya/lovelace-mushroom", "summary": "x"}, sid)
    assert "up to date" in up_to_date["error"]
    _, change = await _stage(tools, store, sid, "propose_hacs_download",
                             {"repository": "piitaya/lovelace-mushroom", "version": "v4.1.0"})
    assert change.highlights[-1]["before"] == "v4.0.0" and change.highlights[-1]["after"] == "v4.1.0"
    assert (await tools.apply_pending_change(change))["ok"]
    assert hacs.downloads == [("1", "v4.1.0")]
    assert change.undo is None


async def test_hacs_download_adds_unknown_repository_first(setup, hacs):
    tools, store, sid = setup
    missing = await tools.call("propose_hacs_download", {"repository": "new/card", "summary": "x"}, sid)
    assert "pass category" in missing["error"]
    _, change = await _stage(tools, store, sid, "propose_hacs_download",
                             {"repository": "new/card", "category": "plugin"})
    assert change.payload["add_repository"] is True
    applied = await tools.apply_pending_change(change)
    assert applied["ok"], applied
    assert "restart_required" not in applied
    repo = next(r for r in hacs.repos.values() if r["full_name"] == "new/card")
    assert repo["installed"] is True


async def test_hacs_download_error_is_reported(setup, hacs):
    tools, store, sid = setup
    hacs.repos["3"] = hacs._repo("3", "broken/thing", "integration")
    _, change = await _stage(tools, store, sid, "propose_hacs_download", {"repository": "broken/thing"})
    result = await tools.apply_pending_change(change)
    assert "No releases found" in result["error"]
    assert change.undo is None


async def test_hacs_supersede_keeps_add_and_download_apart(setup, hacs):
    tools, store, sid = setup
    await _stage(tools, store, sid, "propose_hacs_repository_add", {"repository": "x/y", "category": "theme"})
    await _stage(tools, store, sid, "propose_hacs_download", {"repository": "AlexxIT/WebRTC"})
    _, latest = await _stage(tools, store, sid, "propose_hacs_download",
                             {"repository": "AlexxIT/WebRTC", "version": "v1.0.0"})
    pending = [c for c in store.get_or_raise(sid).pending_changes if c.status == "pending"]
    assert [c.kind for c in pending] == ["hacs_repository_add", "hacs_download"]
    assert pending[-1].id == latest.id
    assert _target_key(latest) == "hacs_download:alexxit/webrtc"


async def test_mcp_offers_and_applies_app_changes(hass, fake_anthropic, hass_admin_user, supervisor):  # noqa: ARG001
    """With hassio loaded the MCP API lists the app tools, and apply_change
    (mcp_allow_apply on) applies them without any extra step."""
    from homeassistant.core import Context
    from homeassistant.helpers import llm
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.claude_chat.const import (
        CONF_API_KEY,
        CONF_MCP_ALLOW_APPLY,
        CONF_MCP_ENABLED,
        DOMAIN,
    )
    from custom_components.claude_chat.mcp_api import API_ID

    entry = MockConfigEntry(domain=DOMAIN, data={CONF_API_KEY: ""},
                            options={CONF_MCP_ENABLED: True, CONF_MCP_ALLOW_APPLY: True})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ctx = llm.LLMContext(platform="mcp_server", context=Context(user_id=hass_admin_user.id),
                         language="*", assistant="conversation", device_id=None)
    api = await llm.async_get_api(hass, API_ID, ctx)
    by_name = {t.name: t for t in api.tools}
    assert APP_TOOLS <= set(by_name)
    assert not HACS_TOOLS & set(by_name)

    async def call(name, **args):
        result = await by_name[name].async_call(hass, llm.ToolInput(tool_name=name, tool_args=args), ctx)
        return getattr(result, "data", result)

    staged = await call("propose_app_install", slug="core_mosquitto", summary="MQTT", chat_title="MQTT")
    applied = await call("apply_change", change_id=staged["pending_change_id"])
    assert applied["ok"] and applied["undo_available"] is True
    supervisor.store.install_addon.assert_awaited_once_with("core_mosquitto")
