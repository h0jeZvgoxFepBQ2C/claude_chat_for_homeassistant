"""Creating, renaming and deleting Lovelace dashboards (storage collection)."""
from __future__ import annotations

import pytest
from homeassistant.components.frontend import async_panel_exists
from homeassistant.setup import async_setup_component

from custom_components.claude_chat.storage import SessionStore
from custom_components.claude_chat.tools import ToolRegistry, _target_key

VIEWS = {"views": [{"title": "Wohnzimmer", "path": "wohnzimmer", "cards": [{"type": "markdown", "content": "Hi"}]}]}


async def _registry(hass):
    store = SessionStore(hass)
    await store.async_load()
    session = await store.create()
    return ToolRegistry(hass, store), store, session.id


@pytest.fixture
async def setup(hass):
    assert await async_setup_component(hass, "lovelace", {})
    return await _registry(hass)


async def _stage_apply(tools, store, sid, name, args):
    result = await tools.call(name, {"summary": "s", **args}, sid)
    assert result.get("status") == "awaiting_user_approval", result
    change = next(c for c in store.get_or_raise(sid).pending_changes if c.id == result["pending_change_id"])
    applied = await tools.apply_pending_change(change)
    assert applied.get("ok"), applied
    return change


async def _listed(tools, sid):
    return {d["url_path"]: d for d in (await tools.call("list_dashboards", {}, sid))["dashboards"]}


async def test_create_without_config(hass, setup):
    tools, store, sid = setup
    change = await _stage_apply(tools, store, sid, "propose_dashboard_create",
                                {"url_path": "test-dash", "title": "Test", "icon": "mdi:sofa"})
    assert change.display_title == "Test"
    assert change.diff_yaml is None
    assert async_panel_exists(hass, "test-dash")
    listed = await _listed(tools, sid)
    assert listed["test-dash"]["title"] == "Test"
    assert listed["test-dash"]["icon"] == "mdi:sofa"
    assert listed["test-dash"]["show_in_sidebar"] is True
    assert listed["test-dash"]["require_admin"] is False
    assert listed["test-dash"]["has_stored_config"] is False

    # Undo deletes it again.
    assert (await tools.revert_change(change)).get("ok")
    assert "test-dash" not in await _listed(tools, sid)
    assert not async_panel_exists(hass, "test-dash")


async def test_create_with_config_is_one_approval(hass, setup):
    tools, store, sid = setup
    change = await _stage_apply(tools, store, sid, "propose_dashboard_create",
                                {"url_path": "energy-view", "title": "Energie", "config": VIEWS,
                                 "show_in_sidebar": False, "require_admin": True})
    assert "+- title: Wohnzimmer" in change.diff_yaml
    assert all(not line.startswith("-") or line.startswith("---") for line in change.diff_yaml.splitlines())
    got = await tools.call("get_dashboard", {"url_path": "energy-view"}, sid)
    assert got["config"] == VIEWS
    listed = (await _listed(tools, sid))["energy-view"]
    assert listed["show_in_sidebar"] is False and listed["require_admin"] is True


@pytest.mark.parametrize("url_path", ["nohyphen", "Bad-Path", "with space-x", ""])
async def test_create_invalid_url_path(setup, url_path):
    tools, _, sid = setup
    result = await tools.call("propose_dashboard_create", {"url_path": url_path, "title": "X", "summary": "s"}, sid)
    assert "error" in result


async def test_create_hyphen_error_is_clear(setup):
    tools, _, sid = setup
    result = await tools.call("propose_dashboard_create", {"url_path": "energy", "title": "X", "summary": "s"}, sid)
    assert "hyphen" in result["error"]


async def test_create_duplicate_url_path(setup):
    tools, store, sid = setup
    await _stage_apply(tools, store, sid, "propose_dashboard_create", {"url_path": "my-dash", "title": "A"})
    again = await tools.call("propose_dashboard_create", {"url_path": "my-dash", "title": "B", "summary": "s"}, sid)
    assert "already" in again["error"]


async def test_meta_update_and_undo(setup):
    tools, store, sid = setup
    await _stage_apply(tools, store, sid, "propose_dashboard_create",
                       {"url_path": "my-dash", "title": "Alt", "icon": "mdi:home"})
    change = await _stage_apply(tools, store, sid, "propose_dashboard_meta_update",
                                {"url_path": "my-dash", "title": "Neu", "icon": "", "show_in_sidebar": False})
    assert {h["label"] for h in change.highlights} == {"title", "icon", "show_in_sidebar"}
    listed = (await _listed(tools, sid))["my-dash"]
    assert listed["title"] == "Neu" and listed["icon"] is None and listed["show_in_sidebar"] is False

    assert (await tools.revert_change(change)).get("ok")
    listed = (await _listed(tools, sid))["my-dash"]
    assert listed["title"] == "Alt" and listed["icon"] == "mdi:home" and listed["show_in_sidebar"] is True


async def test_meta_update_nothing_to_change(setup):
    tools, store, sid = setup
    await _stage_apply(tools, store, sid, "propose_dashboard_create", {"url_path": "my-dash", "title": "A"})
    result = await tools.call("propose_dashboard_meta_update", {"url_path": "my-dash", "title": "A", "summary": "s"}, sid)
    assert "Nothing to change" in result["error"]
    missing = await tools.call("propose_dashboard_meta_update", {"url_path": "nope-x", "title": "A", "summary": "s"}, sid)
    assert "not found" in missing["error"]


async def test_delete_and_undo_restores_config(hass, setup):
    tools, store, sid = setup
    await _stage_apply(tools, store, sid, "propose_dashboard_create",
                       {"url_path": "my-dash", "title": "Mein", "icon": "mdi:star", "config": VIEWS})
    change = await _stage_apply(tools, store, sid, "propose_dashboard_delete", {"url_path": "my-dash"})
    assert change.display_title == "Mein"
    assert "Wohnzimmer" in change.diff_yaml
    assert "my-dash" not in await _listed(tools, sid)
    assert not async_panel_exists(hass, "my-dash")

    assert (await tools.revert_change(change)).get("ok")
    listed = (await _listed(tools, sid))["my-dash"]
    assert listed["title"] == "Mein" and listed["icon"] == "mdi:star"
    got = await tools.call("get_dashboard", {"url_path": "my-dash"}, sid)
    assert got["config"] == VIEWS


async def test_default_dashboard_protected(setup):
    tools, _, sid = setup
    result = await tools.call("propose_dashboard_delete", {"url_path": "lovelace", "summary": "s"}, sid)
    assert "default" in result["error"]


async def test_yaml_dashboard_rejected(hass, tmp_path):
    (tmp_path / "y.yaml").write_text("views: []\n")
    assert await async_setup_component(hass, "lovelace", {"lovelace": {"dashboards": {
        "yaml-dash": {"mode": "yaml", "filename": str(tmp_path / "y.yaml"), "title": "Y"},
    }}})
    tools, _, sid = await _registry(hass)
    for name, extra in (("propose_dashboard_meta_update", {"title": "Z"}), ("propose_dashboard_delete", {})):
        result = await tools.call(name, {"url_path": "yaml-dash", "summary": "s", **extra}, sid)
        assert "YAML" in result["error"], name
    dup = await tools.call("propose_dashboard_create", {"url_path": "yaml-dash", "title": "Y", "summary": "s"}, sid)
    assert "already" in dup["error"]


async def test_supersede_same_url_path(setup):
    tools, store, sid = setup
    await _stage_apply(tools, store, sid, "propose_dashboard_create", {"url_path": "my-dash", "title": "A"})
    await tools.call("propose_dashboard_meta_update", {"url_path": "my-dash", "title": "B", "summary": "1"}, sid)
    await tools.call("propose_dashboard_delete", {"url_path": "my-dash", "summary": "2"}, sid)
    pending = [c for c in store.get_or_raise(sid).pending_changes if c.status == "pending"]
    assert [c.kind for c in pending] == ["dashboard_delete"]
    # A view/content update of the same dashboard is a different target.
    await tools.call("propose_dashboard_update", {"url_path": "my-dash", "new_config": VIEWS, "summary": "3"}, sid)
    pending = [c for c in store.get_or_raise(sid).pending_changes if c.status == "pending"]
    assert sorted(c.kind for c in pending) == ["dashboard_delete", "dashboard_update"]
    assert _target_key(pending[0]) != _target_key(pending[1])


async def test_create_then_fill_via_mcp_apply_change(hass, fake_anthropic, hass_admin_user):  # noqa: ARG001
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

    async def call(name, **args):
        tool = next(t for t in api.tools if t.name == name)
        return (await tool.async_call(hass, llm.ToolInput(tool_name=name, tool_args=args), ctx)).data

    staged = await call("propose_dashboard_create", url_path="mcp-dash", title="Von MCP",
                        config=VIEWS, summary="neues Dashboard")
    # The proposed views reach the MCP client (no JSON diff for a create).
    pending = (await call("list_pending_changes"))["pending_changes"]
    assert pending[0]["diff"].startswith("--- current") and "+views:" in pending[0]["diff"]
    applied = await call("apply_change", change_id=staged["pending_change_id"])
    assert applied["ok"] and applied["undo_available"]
    got = await call("get_dashboard", url_path="mcp-dash")
    assert got["config"] == VIEWS


async def test_create_rejects_existing_panel(hass, setup):
    from homeassistant.components.frontend import async_register_built_in_panel

    tools, _, sid = setup
    async_register_built_in_panel(hass, "iframe", frontend_url_path="some-panel")
    result = await tools.call("propose_dashboard_create", {"url_path": "some-panel", "title": "B", "summary": "s"}, sid)
    assert "already" in result["error"]
