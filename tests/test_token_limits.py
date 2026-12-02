"""Caps on large read-tool results and placeholders for old history."""
from __future__ import annotations

import json
import os

import pytest
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.claude_chat.claude_client import (
    OMIT_RESULT_CHARS,
    _omit_old_results,
    _to_api_messages,
)
from custom_components.claude_chat.storage import Message, SessionStore
from custom_components.claude_chat.tools import ToolRegistry, _cap_json


@pytest.fixture
async def setup(hass):
    store = SessionStore(hass)
    await store.async_load()
    session = await store.create()
    return ToolRegistry(hass, store), session.id


async def test_list_entities_default_limit_and_total(setup, hass):
    tools, sid = setup
    for i in range(70):
        hass.states.async_set(f"sensor.s{i}", "1")
    result = await tools.call("list_entities", {"domain": "sensor"}, sid)
    assert len(result["entities"]) == 50
    assert result["total"] == 70 and result["truncated"] is True


async def test_list_entities_multiword_search_area_and_domains(setup, hass):
    tools, sid = setup
    kitchen = ar.async_get(hass).async_create("Küche")
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "x")}
    )
    dr.async_get(hass).async_update_device(device.id, area_id=kitchen.id)
    ent = er.async_get(hass).async_get_or_create(
        "sensor", "test", "t1", suggested_object_id="temperatur", device_id=device.id
    )
    hass.states.async_set(ent.entity_id, "21")
    hass.states.async_set("sensor.temperatur_bad", "23")
    hass.states.async_set("light.kuche", "on")

    # "küche" only matches via the area inherited from the device.
    result = await tools.call("list_entities", {"search": "küche temp"}, sid)
    assert [e["entity_id"] for e in result["entities"]] == [ent.entity_id]
    assert result["entities"][0]["area"] == "Küche"

    by_area = await tools.call("list_entities", {"area": "Küche"}, sid)
    assert [e["entity_id"] for e in by_area["entities"]] == [ent.entity_id]

    multi = await tools.call("list_entities", {"domain": "light, sensor"}, sid)
    assert multi["total"] == 3


async def test_get_entity_caps_huge_attributes(setup, hass):
    tools, sid = setup
    hass.states.async_set("media_player.tv", "on", {"source_list": [f"s{i}" for i in range(500)], "blob": "x" * 5000})
    attrs = (await tools.call("get_entity", {"entity_id": "media_player.tv"}, sid))["attributes"]
    assert len(attrs["source_list"]) == 51 and "450 more items" in attrs["source_list"][-1]
    assert len(attrs["blob"]) < 1100


def test_cap_json_leaves_small_values_alone():
    data = {"a": [1, 2], "b": "short", "c": {"d": None}}
    assert _cap_json(data) == data


async def test_get_file_is_chunked(setup, hass, tmp_path):
    tools, sid = setup
    hass.config.config_dir = str(tmp_path)
    os.makedirs(tmp_path / "www")
    (tmp_path / "www" / "big.js").write_text("a" * 50_000 + "b" * 30_000)
    first = await tools.call("get_file", {"path": "big.js"}, sid)
    assert first["truncated"] is True and first["next_offset"] == 40_000
    assert first["total_chars"] == 80_000
    second = await tools.call("get_file", {"path": "big.js", "offset": first["next_offset"]}, sid)
    assert second["truncated"] is False and "next_offset" not in second
    assert first["content"] + second["content"] == "a" * 50_000 + "b" * 30_000
    small = await tools.call("get_file", {"path": "big.js", "max_chars": 200_000}, sid)
    assert "truncated" not in small


# --- old-result placeholders ----------------------------------------------


def _user(text):
    return Message(role="user", content=[{"type": "text", "text": text}])


def _call(tid, name="get_dashboard", thinking=True):
    blocks = [{"type": "thinking", "thinking": "", "signature": "sig"}] if thinking else []
    return Message(role="assistant", content=[*blocks, {"type": "tool_use", "id": tid, "name": name, "input": {}}])


def _result(tid, size):
    return Message(role="user", content=[{"type": "tool_result", "tool_use_id": tid, "content": "x" * size}])


def _answer():
    return Message(role="assistant", content=[
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "text", "text": "done"},
    ])


def test_omits_large_results_older_than_previous_request():
    big = OMIT_RESULT_CHARS + 1
    history = [
        _user("one"), _call("t1"), _result("t1", big), _answer(),       # request 1
        _user("two"), _call("t2"), _result("t2", big), _answer(),       # request 2 (previous)
        _user("three"),                                                 # current
    ]
    out = _omit_old_results(history)
    old = json.loads(out[2].content[0]["content"])
    assert "get_dashboard" in old["omitted"]
    assert out[6].content[0]["content"] == "x" * big  # previous request kept
    # Thinking after the first edit is dropped (it was produced with the
    # full result in its prefix); thinking before it stays.
    assert out[1].content[0]["type"] == "thinking"
    assert all(b["type"] != "thinking" for m in out[3:] if m.role == "assistant" for b in m.content)
    # Stored history untouched.
    assert history[2].content[0]["content"] == "x" * big
    assert history[3].content[0]["type"] == "thinking"


def test_small_results_and_short_sessions_untouched():
    history = [_user("one"), _call("t1"), _result("t1", 100), _answer(), _user("two"), _user("three")]
    assert _omit_old_results(history) == history
    short = [_user("one"), _call("t1"), _result("t1", 10_000), _answer(), _user("two")]
    assert _omit_old_results(short) is short


async def test_old_images_become_text(hass):
    history = [
        Message(role="user", content=[{"type": "image_ref", "media_type": "image/png", "filename": "a.png"}]),
        _answer(), _user("two"), _answer(), _user("three"),
    ]
    out = _to_api_messages(history, hass, "sid")
    assert out[0]["content"][0]["type"] == "text"
