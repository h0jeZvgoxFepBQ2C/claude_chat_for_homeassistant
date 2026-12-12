"""Ids in automations/scripts/scenes stay text, and applied items must really load.

HA requires an automation's `id` to be a string. An unquoted numeric id
(`id: 1763923445122`) loads as int; written back unquoted, HA disables the
automation with "expected str at 'id'".
"""
from __future__ import annotations

import os

import pytest
import yaml
from homeassistant.helpers import issue_registry as ir

from custom_components.claude_chat.storage import SessionStore
from custom_components.claude_chat.tools import ToolRegistry

NUMERIC_ID = "1763923445122"


@pytest.fixture
async def setup(hass):
    for name in ("automations.yaml", "scripts.yaml", "scenes.yaml"):
        path = hass.config.path(name)
        if os.path.exists(path):
            os.remove(path)
    store = SessionStore(hass)
    await store.async_load()
    session = await store.create()
    return ToolRegistry(hass, store), store, session.id


def _write(hass, name, text):
    with open(hass.config.path(name), "w") as f:
        f.write(text)


def _text(hass, name):
    with open(hass.config.path(name)) as f:
        return f.read()


def _automation_reload(hass, state="on"):
    """automation.reload stand-in: one entity per item, like HA."""

    async def reload(call):
        for s in hass.states.async_all("automation"):
            hass.states.async_remove(s.entity_id)
        data = yaml.safe_load(_text(hass, "automations.yaml")) or []
        for item in data:
            # HA rejects a non-str id: the entity exists but is unavailable.
            ok = isinstance(item["id"], str) and not item.get("alias", "").startswith("Broken")
            hass.states.async_set(
                f"automation.{item['alias'].lower().replace(' ', '_')}",
                state if ok else "unavailable",
                {"id": str(item["id"])},
            )

    hass.services.async_register("automation", "reload", reload)


async def _stage(tools, store, sid, tool, args):
    result = await tools.call(tool, {"summary": "x", **args}, sid)
    assert "pending_change_id" in result, result
    return store.get_or_raise(sid).pending_changes[-1]


AUTOMATIONS_UNQUOTED = f"""\
- id: {NUMERIC_ID}
  alias: Hallway
  triggers:
  - trigger: state
    entity_id: sun.sun
  actions: []
- id: 42
  alias: Other
  triggers: []
  actions: []
"""


async def test_get_automation_returns_numeric_id_as_text(setup, hass):
    tools, _, sid = setup
    _write(hass, "automations.yaml", AUTOMATIONS_UNQUOTED)
    result = await tools.call("get_automation", {"automation_id": NUMERIC_ID}, sid)
    assert result["automation_id"] == NUMERIC_ID
    assert result["config"]["id"] == NUMERIC_ID
    # Claude may send the id as a JSON number (MCP).
    result = await tools.call("get_automation", {"automation_id": int(NUMERIC_ID)}, sid)
    assert result["config"]["id"] == NUMERIC_ID


async def test_update_with_int_id_writes_quoted_text(setup, hass):
    tools, store, sid = setup
    _write(hass, "automations.yaml", AUTOMATIONS_UNQUOTED)
    _automation_reload(hass)
    change = await _stage(
        tools, store, sid, "propose_automation_update",
        {
            "automation_id": int(NUMERIC_ID),
            "config": {
                "id": int(NUMERIC_ID),
                "alias": "Hallway",
                "triggers": [{"trigger": "state", "entity_id": "sun.sun", "to": "on"}],
                "actions": [],
            },
        },
    )
    assert change.payload["config"]["id"] == NUMERIC_ID
    result = await tools.apply_pending_change(change)
    assert result.get("ok"), result

    text = _text(hass, "automations.yaml")
    assert f"id: '{NUMERIC_ID}'" in text
    assert "id: '42'" in text  # the other item's unquoted id got repaired too
    data = yaml.safe_load(text)
    assert [a["id"] for a in data] == [NUMERIC_ID, "42"]
    assert data[0]["triggers"][0]["to"] == "on"


async def test_invalid_automation_is_rejected_before_writing(setup, hass):
    tools, store, sid = setup
    _write(hass, "automations.yaml", AUTOMATIONS_UNQUOTED)
    before = _text(hass, "automations.yaml")
    reloads = []

    async def reload(call):
        reloads.append(call)

    hass.services.async_register("automation", "reload", reload)
    change = await _stage(
        tools, store, sid, "propose_automation_update",
        {
            "automation_id": NUMERIC_ID,
            "config": {
                "alias": "Hallway",
                "triggers": [{"trigger": "no_such_trigger_platform"}],
                "actions": [],
            },
        },
    )
    result = await tools.apply_pending_change(change)
    assert "error" in result
    assert "rejected the automation" in result["error"]
    assert _text(hass, "automations.yaml") == before
    assert not reloads


async def test_ws_approve_of_invalid_change_stays_pending(
    hass, hass_ws_client, configured_entry
):
    from custom_components.claude_chat.const import DOMAIN

    for name in ("automations.yaml",):
        if os.path.exists(hass.config.path(name)):
            os.remove(hass.config.path(name))
    store, tools = hass.data[DOMAIN]["store"], hass.data[DOMAIN]["tools"]
    session = await store.create()
    change = await _stage(
        tools, store, session.id, "propose_automation_create",
        {"config": {"alias": "Bad", "triggers": [{"trigger": "nope"}], "actions": []}},
    )
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "claude_chat/approve_change", "session_id": session.id, "change_id": change.id}
    )
    reply = await client.receive_json()
    assert not reply["success"]
    assert reply["error"]["code"] == "apply_failed"
    assert store.get_or_raise(session.id).pending_changes[0].status == "pending"
    assert not os.path.exists(hass.config.path("automations.yaml"))


async def test_unavailable_after_reload_restores_previous(setup, hass):
    """HA loaded it but marked it unavailable: put the old version back."""
    tools, store, sid = setup
    _write(hass, "automations.yaml", AUTOMATIONS_UNQUOTED)
    _automation_reload(hass)
    ir.async_create_issue(
        hass, "automation", "automation.broken_hallway_validation_failed_actions",
        is_fixable=False, severity=ir.IssueSeverity.ERROR,
        translation_key="validation_failed_actions",
        translation_placeholders={"error": "Unknown thing in actions"},
    )
    change = await _stage(
        tools, store, sid, "propose_automation_update",
        {
            "automation_id": NUMERIC_ID,
            "config": {"alias": "Broken hallway", "triggers": [], "actions": []},
        },
    )
    result = await tools.apply_pending_change(change)
    assert "error" in result, result
    assert "unavailable after reload" in result["error"]
    assert "Unknown thing in actions" in result["error"]
    assert "previous version was restored" in result["error"]
    data = yaml.safe_load(_text(hass, "automations.yaml"))
    assert data[0] == {
        "id": NUMERIC_ID,
        "alias": "Hallway",
        "triggers": [{"trigger": "state", "entity_id": "sun.sun"}],
        "actions": [],
    }
    assert hass.states.get("automation.hallway").state == "on"


async def test_unavailable_new_automation_is_removed_again(setup, hass):
    tools, store, sid = setup
    _automation_reload(hass)
    change = await _stage(
        tools, store, sid, "propose_automation_create",
        {"config": {"alias": "Broken new", "triggers": [], "actions": []}},
    )
    result = await tools.apply_pending_change(change)
    assert "removed again" in result.get("error", ""), result
    assert yaml.safe_load(_text(hass, "automations.yaml")) == []


async def test_script_numeric_key_is_text(setup, hass):
    tools, store, sid = setup
    _write(hass, "scripts.yaml", "123:\n  alias: Numbered\n  sequence: []\n")
    result = await tools.call("get_script", {"script_id": 123}, sid)
    assert result["config"]["alias"] == "Numbered", result

    async def reload(call):
        for key in yaml.safe_load(_text(hass, "scripts.yaml")):
            hass.states.async_set(f"script.{key}", "off")

    hass.services.async_register("script", "reload", reload)
    change = await _stage(
        tools, store, sid, "propose_script_update",
        {"script_id": 123, "config": {"alias": "Renamed", "sequence": []}},
    )
    assert (await tools.apply_pending_change(change)).get("ok")
    assert "'123':" in _text(hass, "scripts.yaml")


async def test_invalid_script_is_rejected(setup, hass):
    tools, store, sid = setup
    change = await _stage(
        tools, store, sid, "propose_script_create",
        {"script_id": "bad", "config": {"alias": "Bad", "sequence": [{"nonsense": 1}]}},
    )
    result = await tools.apply_pending_change(change)
    assert "rejected the script" in result.get("error", ""), result
    assert not os.path.exists(hass.config.path("scripts.yaml"))


async def test_scene_numeric_id_is_text(setup, hass):
    tools, _, sid = setup
    _write(hass, "scenes.yaml", f"- id: {NUMERIC_ID}\n  name: Evening\n  entities:\n    light.a: 'on'\n")
    result = await tools.call("get_scene", {"scene_id": NUMERIC_ID}, sid)
    assert result["config"]["id"] == NUMERIC_ID
