"""Device / area / floor / label / config-entry / repair tools, plus the
dangling-tool_use history repair."""
from __future__ import annotations

import pytest
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import label_registry as lr
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.claude_chat.claude_client import _repair_tool_pairs
from custom_components.claude_chat.storage import Message, SessionStore
from custom_components.claude_chat.tools import ToolRegistry, _target_key


@pytest.fixture
async def setup(hass):
    store = SessionStore(hass)
    await store.async_load()
    session = await store.create()
    return ToolRegistry(hass, store), store, session.id


async def _stage_apply(tools, store, sid, name, args):
    result = await tools.call(name, {**args, "summary": "x"}, sid, "tu1")
    assert "pending_change_id" in result, result
    change = store.get_or_raise(sid).pending_changes[-1]
    applied = await tools.apply_pending_change(change)
    assert applied.get("ok"), applied
    return change, applied


def _device(hass):
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    return dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "d1")}, name="Plug"
    )


async def test_device_update_and_undo(setup, hass):
    tools, store, sid = setup
    device = _device(hass)
    area = ar.async_get(hass).async_create("Küche")
    listed = await tools.call("list_devices", {"search": "plug"}, sid)
    assert listed["devices"][0]["device_id"] == device.id

    change, _ = await _stage_apply(
        tools, store, sid, "propose_device_update",
        {"device_id": device.id, "name": "Kaffeemaschine", "area_id": area.id},
    )
    d = dr.async_get(hass).async_get(device.id)
    assert (d.name_by_user, d.area_id) == ("Kaffeemaschine", area.id)
    assert (await tools.revert_change(change))["ok"]
    d = dr.async_get(hass).async_get(device.id)
    assert (d.name_by_user, d.area_id) == (None, None)


async def test_device_update_rejects_unknown_area(setup, hass):
    tools, _, sid = setup
    device = _device(hass)
    result = await tools.call(
        "propose_device_update", {"device_id": device.id, "area_id": "nope", "summary": "x"}, sid
    )
    assert "error" in result


async def test_area_create_update_delete(setup, hass):
    tools, store, sid = setup
    floor = fr.async_get(hass).async_create("EG", level=0)
    change, applied = await _stage_apply(
        tools, store, sid, "propose_registry_item",
        {"registry": "area", "action": "create", "fields": {"name": "Büro", "floor_id": floor.floor_id}},
    )
    area_id = applied["area_id"]
    assert ar.async_get(hass).async_get_area(area_id).floor_id == floor.floor_id

    upd, _ = await _stage_apply(
        tools, store, sid, "propose_registry_item",
        {"registry": "area", "action": "update", "item_id": area_id, "fields": {"name": "Arbeitszimmer"}},
    )
    assert ar.async_get(hass).async_get_area(area_id).name == "Arbeitszimmer"
    assert (await tools.revert_change(upd))["ok"]
    assert ar.async_get(hass).async_get_area(area_id).name == "Büro"

    assert (await tools.revert_change(change))["ok"]  # undo create → delete
    assert ar.async_get(hass).async_get_area(area_id) is None


async def test_label_and_floor_create(setup, hass):
    tools, store, sid = setup
    _, applied = await _stage_apply(
        tools, store, sid, "propose_registry_item",
        {"registry": "label", "action": "create", "fields": {"name": "Batterie", "color": "red"}},
    )
    assert lr.async_get(hass).async_get_label(applied["label_id"]).color == "red"
    _, applied = await _stage_apply(
        tools, store, sid, "propose_registry_item",
        {"registry": "floor", "action": "create", "fields": {"name": "OG", "level": 1}},
    )
    assert fr.async_get(hass).async_get_floor(applied["floor_id"]).level == 1


async def test_label_delete_has_no_undo(setup, hass):
    tools, store, sid = setup
    label = lr.async_get(hass).async_create("Alt")
    change, _ = await _stage_apply(
        tools, store, sid, "propose_registry_item",
        {"registry": "label", "action": "delete", "item_id": label.label_id},
    )
    assert lr.async_get(hass).async_get_label(label.label_id) is None
    assert change.undo is None


async def test_registry_item_rejects_unknown_field(setup, hass):
    tools, _, sid = setup
    result = await tools.call(
        "propose_registry_item",
        {"registry": "label", "action": "create", "fields": {"name": "x", "level": 3}, "summary": "x"},
        sid,
    )
    assert "error" in result and "level" in result["error"]


async def test_config_entry_disable_and_undo(setup, hass):
    tools, store, sid = setup
    entry = MockConfigEntry(domain="test", title="Testgerät")
    entry.add_to_hass(hass)
    listed = await tools.call("list_config_entries", {"domain": "test"}, sid)
    assert listed["entries"][0]["title"] == "Testgerät"
    change, _ = await _stage_apply(
        tools, store, sid, "propose_config_entry_action",
        {"entry_id": entry.entry_id, "action": "disable"},
    )
    assert entry.disabled_by is not None
    assert (await tools.revert_change(change))["ok"]
    assert entry.disabled_by is None


async def test_repair_ignore_and_undo(setup, hass):
    tools, store, sid = setup
    ir.async_create_issue(
        hass, "test", "broken", is_fixable=False, severity=ir.IssueSeverity.WARNING,
        translation_key="broken",
    )
    change, _ = await _stage_apply(
        tools, store, sid, "propose_repair_ignore", {"domain": "test", "issue_id": "broken"}
    )
    assert ir.async_get(hass).async_get_issue("test", "broken").dismissed_version is not None
    assert (await tools.revert_change(change))["ok"]
    assert ir.async_get(hass).async_get_issue("test", "broken").dismissed_version is None


async def test_registry_proposals_supersede(setup, hass):
    tools, store, sid = setup
    device = _device(hass)
    for name in ("A", "B"):
        await tools.call(
            "propose_device_update", {"device_id": device.id, "name": name, "summary": name}, sid
        )
    pending = store.get_or_raise(sid).pending_changes
    assert len(pending) == 1 and pending[0].payload["changes"]["name_by_user"] == "B"
    assert _target_key(pending[0]) == f"device:{device.id}"


async def test_entity_aliases_and_assist_exposure(setup, hass):
    assert await async_setup_component(hass, "homeassistant", {})
    tools, store, sid = setup
    entry = er.async_get(hass).async_get_or_create("light", "test", "l1", suggested_object_id="decke")
    change, _ = await _stage_apply(
        tools, store, sid, "propose_entity_update",
        {"entity_id": entry.entity_id, "aliases": ["Deckenlicht"], "assist_exposed": True},
    )
    updated = er.async_get(hass).async_get(entry.entity_id)
    assert "Deckenlicht" in updated.aliases
    from homeassistant.components.homeassistant import exposed_entities

    assert exposed_entities.async_should_expose(hass, "conversation", entry.entity_id)
    assert (await tools.revert_change(change))["ok"]
    assert "Deckenlicht" not in er.async_get(hass).async_get(entry.entity_id).aliases


async def test_zone_helper_create_and_update(setup, hass):
    assert await async_setup_component(hass, "zone", {})
    tools, store, sid = setup
    _, applied = await _stage_apply(
        tools, store, sid, "propose_helper_create",
        {"domain": "zone", "config": {"name": "Büro", "latitude": 48.2, "longitude": 16.37, "radius": 100}},
    )
    await hass.async_block_till_done()
    entity_id = applied["entity_id"]
    assert hass.states.get(entity_id) is not None
    await _stage_apply(
        tools, store, sid, "propose_helper_update",
        {"entity_id": entity_id, "config": {"name": "Büro", "latitude": 48.2, "longitude": 16.37, "radius": 250}},
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).attributes["radius"] == 250


# --- history repair -----------------------------------------------------


def _tu(i):
    return {"type": "tool_use", "id": i, "name": "x", "input": {}}


def _tr(i):
    return {"type": "tool_result", "tool_use_id": i, "content": "{}"}


def test_repair_fills_dangling_tool_use_before_next_user_text():
    msgs = [
        {"role": "user", "content": [{"type": "text", "text": "hi"}]},
        {"role": "assistant", "content": [_tu("a")]},
        {"role": "user", "content": [{"type": "text", "text": "next"}]},
    ]
    out = _repair_tool_pairs(msgs)
    assert out[2]["content"][0]["tool_use_id"] == "a"
    assert out[2]["content"][0]["is_error"] is True
    assert out[2]["content"][1]["text"] == "next"


def test_repair_drops_orphan_results_and_keeps_valid_ones():
    msgs = [
        {"role": "assistant", "content": [_tu("a")]},
        {"role": "user", "content": [_tr("a")]},
        {"role": "user", "content": [_tr("zombie")]},
    ]
    out = _repair_tool_pairs(msgs)
    assert out == msgs[:2]


def test_repair_trailing_tool_use_and_back_to_back_assistants():
    msgs = [
        {"role": "assistant", "content": [_tu("a")]},
        {"role": "assistant", "content": [_tu("b")]},
    ]
    out = _repair_tool_pairs(msgs)
    assert [m["role"] for m in out] == ["assistant", "user", "assistant", "user"]
    assert out[3]["content"][0]["tool_use_id"] == "b"


async def test_append_messages_is_single_step(hass):
    store = SessionStore(hass)
    await store.async_load()
    session = await store.create()
    await store.append_messages(
        session.id,
        [Message(role="assistant", content=[_tu("a")]), Message(role="user", content=[_tr("a")])],
    )
    assert [m.role for m in store.get_or_raise(session.id).messages] == ["assistant", "user"]
