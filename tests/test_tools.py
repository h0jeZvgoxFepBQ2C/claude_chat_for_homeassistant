"""Unit tests for the ToolRegistry — drives tools directly, no Anthropic involved."""
from __future__ import annotations

import pytest

from custom_components.claude_chat.storage import SessionStore
from custom_components.claude_chat.tools import ToolRegistry


@pytest.fixture
async def setup(hass):
    # Seed a couple of states so list_entities has something to return.
    hass.states.async_set("sensor.living_room_temperature", "21.4", {"unit_of_measurement": "°C"})
    hass.states.async_set("sensor.bedroom_temperature", "19.2", {"unit_of_measurement": "°C"})
    hass.states.async_set("light.kitchen", "on")
    store = SessionStore(hass)
    await store.async_load()
    session = await store.create()
    return ToolRegistry(hass, store), store, session.id


async def test_list_entities_no_filter(setup):
    tools, _, sid = setup
    result = await tools.call("list_entities", {}, sid)
    ids = {e["entity_id"] for e in result["entities"]}
    assert "sensor.living_room_temperature" in ids
    assert "light.kitchen" in ids


async def test_list_entities_domain_filter(setup):
    tools, _, sid = setup
    result = await tools.call("list_entities", {"domain": "sensor"}, sid)
    domains = {e["entity_id"].split(".")[0] for e in result["entities"]}
    assert domains == {"sensor"}


async def test_get_entity(setup):
    tools, _, sid = setup
    result = await tools.call(
        "get_entity", {"entity_id": "sensor.living_room_temperature"}, sid
    )
    assert result["state"] == "21.4"
    assert result["attributes"]["unit_of_measurement"] == "°C"


async def test_get_entity_not_found(setup):
    tools, _, sid = setup
    result = await tools.call("get_entity", {"entity_id": "sensor.nope"}, sid)
    assert "error" in result


async def test_unknown_tool(setup):
    tools, _, sid = setup
    result = await tools.call("does_not_exist", {}, sid)
    assert "Unknown tool" in result["error"]


async def test_propose_dashboard_update_no_dashboard(setup):
    """When there's no Lovelace data, proposing should return an error rather than crash."""
    tools, _, sid = setup
    result = await tools.call(
        "propose_dashboard_update",
        {"new_config": {"views": []}, "summary": "test"},
        sid,
    )
    assert "error" in result


class _FakeDashboardStore:
    mode = "storage"

    def __init__(self, config):
        self.config = config

    async def async_load(self, force=False):
        return self.config

    async def async_save(self, config):
        self.config = config


@pytest.fixture
def fake_dashboard(setup, monkeypatch):
    tools, store, sid = setup
    dash = _FakeDashboardStore({
        "views": [
            {"title": "Home", "cards": []},
            {"title": "Kitchen", "path": "kitchen", "cards": []},
        ]
    })
    monkeypatch.setattr(
        tools,
        "_lovelace_dashboards",
        lambda: {"lovelace": {"title": "Overview", "mode": "storage", "store": dash}},
    )
    return tools, store, sid, dash


@pytest.mark.parametrize(
    ("view_path", "title"),
    [(1, "Kitchen"), ("1", "Kitchen"), (0, "Home"), ("kitchen", "Kitchen")],
)
async def test_get_dashboard_view_by_int_index_str_index_and_path(fake_dashboard, view_path, title):
    tools, _, sid, _ = fake_dashboard
    result = await tools.call("get_dashboard_view", {"view_path": view_path}, sid)
    assert "error" not in result, result
    assert result["view"]["title"] == title
    assert result["view_path"] == str(view_path)


async def test_get_dashboard_view_unknown_int_index(fake_dashboard):
    tools, _, sid, _ = fake_dashboard
    result = await tools.call("get_dashboard_view", {"view_path": 7}, sid)
    assert "View not found" in result["error"]


async def test_propose_dashboard_view_update_int_index_stores_str(fake_dashboard):
    tools, store, sid, dash = fake_dashboard
    result = await tools.call(
        "propose_dashboard_view_update",
        {"view_path": 0, "new_view": {"title": "Start", "cards": []}, "summary": "rename"},
        sid,
    )
    assert "pending_change_id" in result, result
    change = store.get_or_raise(sid).pending_changes[0]
    assert change.payload["view_path"] == "0"

    applied = await tools.apply_pending_change(change)
    assert applied.get("ok"), applied
    assert dash.config["views"][0]["title"] == "Start"
    assert dash.config["views"][1]["title"] == "Kitchen"


def test_find_view_accepts_int_and_str():
    from custom_components.claude_chat.tools import _find_view

    views = [{"title": "A"}, {"title": "B", "path": "b"}]
    assert _find_view(views, 1) == (1, views[1])
    assert _find_view(views, "1") == (1, views[1])
    assert _find_view(views, "b") == (1, views[1])
    assert _find_view(views, 5) == (None, None)
