"""Scenes, system log, entity registry tools, and Undo of applied changes."""
from __future__ import annotations

import logging
import os
import shutil

import pytest
import yaml
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.claude_chat.storage import SessionStore
from custom_components.claude_chat.tools import ToolRegistry


@pytest.fixture
async def setup(hass):
    for name in ("scenes.yaml", "automations.yaml"):
        path = hass.config.path(name)
        if os.path.exists(path):
            os.remove(path)
    if os.path.isdir(hass.config.path("www")):
        shutil.rmtree(hass.config.path("www"))
    store = SessionStore(hass)
    await store.async_load()
    session = await store.create()
    return ToolRegistry(hass, store), store, session.id


def _read(hass, name):
    path = hass.config.path(name)
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return yaml.safe_load(f) or []


def _fake_reload(hass, domain, filename):
    """Mimic <domain>.reload: (re)create one state per item in the file."""

    async def reload(call):
        for state in hass.states.async_all(domain):
            hass.states.async_remove(state.entity_id)
        for item in _read(hass, filename):
            name = item.get("name") or item.get("alias")
            hass.states.async_set(
                f"{domain}.{name.lower().replace(' ', '_')}",
                "on",
                {"id": str(item["id"]), "friendly_name": name},
            )

    hass.services.async_register(domain, "reload", reload)


async def _stage(tools, store, sid, tool, args):
    result = await tools.call(tool, {"summary": "x", **args}, sid)
    assert "pending_change_id" in result, result
    return store.get_or_raise(sid).pending_changes[-1]


async def _apply(tools, store, sid, change):
    result = await tools.apply_pending_change(change)
    assert result.get("ok"), result
    await store.set_change_status(sid, change.id, "accepted")
    return result


# --- scenes ------------------------------------------------------------------


async def test_scene_create_update_delete_and_undo(setup, hass):
    tools, store, sid = setup
    _fake_reload(hass, "scene", "scenes.yaml")

    change = await _stage(
        tools, store, sid, "propose_scene_create",
        {"config": {"name": "TV Time", "entities": {"light.sofa": "off"}}},
    )
    assert "TV Time" in change.payload["yaml"]
    await _apply(tools, store, sid, change)
    scenes = _read(hass, "scenes.yaml")
    assert [s["name"] for s in scenes] == ["TV Time"]
    scene_id = scenes[0]["id"]

    listed = await tools.call("list_scenes", {}, sid)
    assert listed["scenes"][0]["scene_id"] == scene_id
    assert listed["scenes"][0]["editable"] is True

    got = await tools.call("get_scene", {"scene_id": scene_id}, sid)
    update = await _stage(
        tools, store, sid, "propose_scene_update",
        {
            "scene_id": scene_id,
            "config": {**got["config"], "entities": {"light.sofa": {"state": "on", "brightness": 80}}},
        },
    )
    assert update.diff and "brightness" in update.diff
    await _apply(tools, store, sid, update)
    assert _read(hass, "scenes.yaml")[0]["entities"]["light.sofa"]["brightness"] == 80

    # Undo the update → back to the original entities.
    assert (await tools.revert_change(update)).get("ok")
    assert _read(hass, "scenes.yaml")[0]["entities"] == {"light.sofa": "off"}

    delete = await _stage(tools, store, sid, "propose_scene_delete", {"scene_id": scene_id})
    await _apply(tools, store, sid, delete)
    assert _read(hass, "scenes.yaml") == []

    # Undo the delete → scene is back with the same id.
    assert (await tools.revert_change(delete)).get("ok")
    assert _read(hass, "scenes.yaml")[0]["id"] == scene_id


async def test_scene_create_requires_entities(setup, hass):
    tools, _, sid = setup
    result = await tools.call(
        "propose_scene_create", {"config": {"name": "Empty"}, "summary": "x"}, sid
    )
    assert "error" in result


async def test_scene_apply_warns_when_include_missing(setup, hass):
    tools, store, sid = setup

    async def silent_reload(call):
        return None

    hass.services.async_register("scene", "reload", silent_reload)
    change = await _stage(
        tools, store, sid, "propose_scene_create",
        {"config": {"name": "X", "entities": {"light.a": "on"}}},
    )
    result = await tools.apply_pending_change(change)
    assert "!include scenes.yaml" in result["error"]
    assert change.undo is None


# --- undo for other kinds ----------------------------------------------------


async def test_undo_automation_create_removes_it(setup, hass):
    tools, store, sid = setup
    _fake_reload(hass, "automation", "automations.yaml")
    change = await _stage(
        tools, store, sid, "propose_automation_create",
        {"config": {"alias": "Night", "triggers": [], "actions": []}},
    )
    await _apply(tools, store, sid, change)
    assert len(_read(hass, "automations.yaml")) == 1
    assert (await tools.revert_change(change)).get("ok")
    assert _read(hass, "automations.yaml") == []


async def test_undo_helper_create_and_delete(setup, hass):
    tools, store, sid = setup
    assert await async_setup_component(hass, "input_boolean", {})
    create = await _stage(
        tools, store, sid, "propose_helper_create",
        {"domain": "input_boolean", "config": {"name": "Guest Mode"}},
    )
    result = await _apply(tools, store, sid, create)
    entity_id = result["entity_id"]
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is not None

    delete = await _stage(tools, store, sid, "propose_helper_delete", {"entity_id": entity_id})
    await _apply(tools, store, sid, delete)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None

    # Undo the delete → recreated from the stored config.
    assert (await tools.revert_change(delete)).get("ok")
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is not None

    # Undo the original create → gone again.
    assert (await tools.revert_change(create)).get("ok")
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None


async def test_undo_file_write(setup, hass):
    tools, store, sid = setup
    path = hass.config.path("www/a.js")

    first = await _stage(tools, store, sid, "propose_file_write", {"path": "a.js", "content": "v1"})
    await _apply(tools, store, sid, first)
    second = await _stage(tools, store, sid, "propose_file_write", {"path": "a.js", "content": "v2"})
    await _apply(tools, store, sid, second)

    assert (await tools.revert_change(second)).get("ok")
    with open(path) as f:
        assert f.read() == "v1"
    assert (await tools.revert_change(first)).get("ok")
    assert not os.path.exists(path)


async def test_service_call_has_no_undo(setup, hass):
    tools, store, sid = setup
    hass.services.async_register("test", "ping", lambda call: None)
    change = await _stage(
        tools, store, sid, "propose_service_call", {"domain": "test", "service": "ping"}
    )
    await _apply(tools, store, sid, change)
    assert change.undo is None
    assert "error" in await tools.revert_change(change)


# --- entity registry -----------------------------------------------------------


async def test_entity_update_and_undo(setup, hass):
    tools, store, sid = setup
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create("light", "demo", "lamp1", suggested_object_id="lamp")
    area = ar.async_get(hass).async_create("Living Room")
    label = lr.async_get(hass).async_create("Cozy")

    change = await _stage(
        tools, store, sid, "propose_entity_update",
        {
            "entity_id": "light.lamp",
            "name": "Sofa Lamp",
            "area_id": area.id,
            "labels": [label.label_id],
            "hidden": True,
            "new_entity_id": "light.sofa_lamp",
        },
    )
    assert "Sofa Lamp" in change.diff
    await _apply(tools, store, sid, change)
    entry = ent_reg.async_get("light.sofa_lamp")
    assert entry.name == "Sofa Lamp"
    assert entry.area_id == area.id
    assert entry.labels == {label.label_id}
    assert entry.hidden_by == er.RegistryEntryHider.USER

    assert (await tools.revert_change(change)).get("ok")
    entry = ent_reg.async_get("light.lamp")
    assert entry is not None and ent_reg.async_get("light.sofa_lamp") is None
    assert entry.name is None and entry.area_id is None
    assert entry.labels == set() and entry.hidden_by is None


async def test_entity_update_validates(setup, hass):
    tools, _, sid = setup
    er.async_get(hass).async_get_or_create("light", "demo", "lamp1", suggested_object_id="lamp")

    async def call(**kw):
        return await tools.call("propose_entity_update", {"entity_id": "light.lamp", "summary": "x", **kw}, sid)

    assert "error" in await call(area_id="nope")
    assert "error" in await call(labels=["nope"])
    assert "error" in await call(new_entity_id="switch.lamp")
    assert "error" in await call()  # nothing to change
    result = await tools.call(
        "propose_entity_update", {"entity_id": "light.no_registry", "name": "x", "summary": "x"}, sid
    )
    assert "entity registry" in result["error"]


async def test_orphaned_entities_and_remove(setup, hass):
    tools, store, sid = setup
    ent_reg = er.async_get(hass)

    # Live entity: has a normal state → not orphaned, removal refused.
    ent_reg.async_get_or_create("sensor", "demo", "live", suggested_object_id="live")
    hass.states.async_set("sensor.live", "1")
    # Integration no longer provides it (no state at all).
    ent_reg.async_get_or_create("sensor", "demo", "gone", suggested_object_id="gone")
    # Integration failed to load → listed, but not removable.
    broken = MockConfigEntry(domain="demo", state=ConfigEntryState.SETUP_ERROR)
    broken.add_to_hass(hass)
    ent_reg.async_get_or_create(
        "sensor", "demo", "broken", suggested_object_id="broken", config_entry=broken
    )

    result = await tools.call("list_orphaned_entities", {}, sid)
    by_id = {e["entity_id"]: e for e in result["entities"]}
    assert "sensor.live" not in by_id
    assert by_id["sensor.gone"]["removable"] is True
    assert by_id["sensor.broken"]["removable"] is False

    for entity_id in ("sensor.live", "sensor.broken"):
        refused = await tools.call(
            "propose_entity_remove", {"entity_id": entity_id, "summary": "x"}, sid
        )
        assert "Refusing" in refused["error"]

    change = await _stage(tools, store, sid, "propose_entity_remove", {"entity_id": "sensor.gone"})
    await _apply(tools, store, sid, change)
    assert ent_reg.async_get("sensor.gone") is None
    assert change.undo is None


async def test_list_labels(setup, hass):
    tools, _, sid = setup
    lr.async_get(hass).async_create("Outdoor")
    result = await tools.call("list_labels", {}, sid)
    assert [lbl["name"] for lbl in result["labels"]] == ["Outdoor"]


# --- system log -----------------------------------------------------------------


async def test_get_error_log(setup, hass):
    tools, _, sid = setup
    assert await async_setup_component(hass, "system_log", {})
    logging.getLogger("homeassistant.components.mqtt").error("Broker unreachable")
    logging.getLogger("custom_components.foo").warning("Slow update")
    await hass.async_block_till_done()

    result = await tools.call("get_error_log", {}, sid)
    loggers = [e["logger"] for e in result["entries"]]
    assert "homeassistant.components.mqtt" in loggers
    assert "custom_components.foo" in loggers

    result = await tools.call("get_error_log", {"search": "mqtt"}, sid)
    assert [e["message"] for e in result["entries"]] == [["Broker unreachable"]]

    result = await tools.call("get_error_log", {"levels": ["ERROR"]}, sid)
    assert all(e["level"] == "ERROR" for e in result["entries"])


# --- websocket round trip -------------------------------------------------------


async def test_ws_approve_then_revert(hass, hass_ws_client, configured_entry):
    from custom_components.claude_chat.const import DOMAIN

    assert await async_setup_component(hass, "input_boolean", {})
    store, tools = hass.data[DOMAIN]["store"], hass.data[DOMAIN]["tools"]
    session = await store.create()
    change = await _stage(
        tools, store, session.id, "propose_helper_create",
        {"domain": "input_boolean", "config": {"name": "Undo Me"}},
    )

    client = await hass_ws_client(hass)
    base = {"session_id": session.id, "change_id": change.id}

    # Can't revert something that isn't applied yet.
    await client.send_json_auto_id({"type": "claude_chat/revert_change", **base})
    assert (await client.receive_json())["error"]["code"] == "not_revertible"

    await client.send_json_auto_id({"type": "claude_chat/approve_change", **base})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert hass.states.get("input_boolean.undo_me") is not None

    await client.send_json_auto_id({"type": "claude_chat/get_session", "session_id": session.id})
    stored = (await client.receive_json())["result"]["pending_changes"][0]
    assert stored["status"] == "accepted" and stored["undo"]

    await client.send_json_auto_id({"type": "claude_chat/revert_change", **base})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert hass.states.get("input_boolean.undo_me") is None
    assert store.get_or_raise(session.id).pending_changes[0].status == "reverted"
