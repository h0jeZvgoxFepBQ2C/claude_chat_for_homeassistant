"""Claude Chat tools exposed as an HA LLM API (served over MCP by mcp_server)."""
from __future__ import annotations

import probatio
import pytest
from homeassistant.core import Context
from homeassistant.helpers import llm
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.claude_chat.const import (
    CONF_API_KEY,
    CONF_MCP_ALLOW_APPLY,
    CONF_MCP_ENABLED,
    DOMAIN,
)
from custom_components.claude_chat.mcp_api import (
    API_ID,
    LEGACY_MCP_SESSION_PREFIX,
    MCP_SESSION_PREFIX,
)
from custom_components.claude_chat.tools import TOOL_DEFINITIONS


async def _setup(hass, **options):
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_API_KEY: ""}, options=options, title="Claude Chat & Extended MCP")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def configured_entry(hass, fake_anthropic):  # noqa: ARG001 — overrides conftest's
    """MCP-only setup: no API key, MCP on, applying from MCP allowed."""
    return await _setup(hass, **{CONF_MCP_ENABLED: True, CONF_MCP_ALLOW_APPLY: True})


def _ctx(user_id=None):
    return llm.LLMContext(
        platform="mcp_server", context=Context(user_id=user_id), language="*",
        assistant="conversation", device_id=None,
    )


@pytest.fixture
async def admin_id(hass_admin_user):
    return hass_admin_user.id


async def _api(hass, user_id):
    return await llm.async_get_api(hass, API_ID, _ctx(user_id))


async def _call(api, name, **args):
    # APIInstance.async_call_tool would only add a conversation-trace entry
    # (and needs the whole Assist stack installed); call the tool directly.
    tool = next(t for t in api.tools if t.name == name)
    result = await tool.async_call(api.api.hass, llm.ToolInput(tool_name=name, tool_args=args), api.llm_context)
    return result.data


def _format(tool, serializer):
    """What mcp_server's _format_tool sends as inputSchema."""
    return probatio.to_openapi(tool.parameters, custom_serializer=serializer, openapi_version="3.1.0")


async def test_api_registered_with_all_tools(hass, configured_entry, admin_id):
    api = await _api(hass, admin_id)
    names = {t.name for t in api.tools}
    assert {d["name"] for d in TOOL_DEFINITIONS} <= names
    assert {"list_pending_changes", "apply_change", "reject_change"} <= names


async def test_every_tool_formats_for_mcp_unchanged(hass, configured_entry, admin_id):
    """mcp_server's own formatter must emit our JSON schemas as-is."""
    api = await _api(hass, admin_id)
    by_name = {d["name"]: d["input_schema"] for d in TOOL_DEFINITIONS}
    for tool in api.tools:
        schema = _format(tool, api.custom_serializer)
        assert schema["type"] == "object"
        if tool.name in by_name:
            expected = by_name[tool.name]
            props = dict(schema["properties"])
            if tool.name.startswith("propose_"):
                assert props.pop("chat_title")["type"] == "string"
            else:
                assert "chat_title" not in props
            assert props == expected.get("properties", {})
            assert sorted(schema.get("required", [])) == sorted(expected.get("required", []))


async def test_read_tools_are_marked_read_only(hass, configured_entry, admin_id):
    api = await _api(hass, admin_id)
    tools = {t.name: t for t in api.tools}
    assert tools["list_entities"].annotations.read_only is True
    assert tools["apply_change"].annotations.destructive is True
    assert tools["propose_entity_update"].annotations.destructive is False


async def test_propose_then_apply_via_mcp(hass, configured_entry, admin_id):
    from homeassistant.helpers import label_registry as lr

    api = await _api(hass, admin_id)
    staged = await _call(
        api, "propose_registry_item",
        registry="label", action="create", fields={"name": "Garten"}, summary="label",
    )
    change_id = staged["pending_change_id"]

    # Lands in today's MCP session, visible in the panel.
    store = hass.data[DOMAIN]["store"]
    session = next(s for s in store.list_sessions() if store.get(s["id"]).mcp_day)
    assert session["has_pending"]

    pending = await _call(api, "list_pending_changes")
    assert [c["change_id"] for c in pending["pending_changes"]] == [change_id]

    applied = await _call(api, "apply_change", change_id=change_id)
    assert applied["ok"] and applied["undo_available"]
    assert any(label.name == "Garten" for label in lr.async_get(hass).async_list_labels())

    again = await _call(api, "apply_change", change_id=change_id)
    assert "already accepted" in again["error"]


async def test_reject_and_unknown_change(hass, configured_entry, admin_id):
    api = await _api(hass, admin_id)
    staged = await _call(
        api, "propose_registry_item",
        registry="label", action="create", fields={"name": "X"}, summary="x",
    )
    assert (await _call(api, "reject_change", change_id=staged["pending_change_id"]))["ok"]
    assert (await _call(api, "list_pending_changes"))["count"] == 0
    assert "error" in await _call(api, "apply_change", change_id="nope")


async def test_api_unregistered_on_unload(hass, configured_entry):
    await hass.config_entries.async_unload(configured_entry.entry_id)
    assert API_ID not in {a.id for a in llm.async_get_apis(hass)}


async def test_api_not_offered_when_mcp_disabled(hass, fake_anthropic):  # noqa: ARG001
    await _setup(hass, **{CONF_MCP_ENABLED: False})
    assert API_ID not in {a.id for a in llm.async_get_apis(hass)}


async def test_panel_chat_refused_without_api_key(hass, hass_ws_client, configured_entry):
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "claude_chat/diagnostics"})
    diag = (await client.receive_json())["result"]
    assert diag["chat_enabled"] is False and diag["mcp_enabled"] is True
    await client.send_json_auto_id({"type": "claude_chat/create_session"})
    sid = (await client.receive_json())["result"]["id"]
    await client.send_json_auto_id({"type": "claude_chat/send_message", "session_id": sid, "text": "hi"})
    res = await client.receive_json()
    assert not res["success"] and res["error"]["code"] == "no_api_key"


async def test_no_tools_for_non_admin_or_anonymous(hass, configured_entry, hass_read_only_user, admin_id):
    assert (await _api(hass, hass_read_only_user.id)).tools == []
    assert (await _api(hass, None)).tools == []  # e.g. a voice satellite

    # Defense in depth: a tool instance obtained as admin still refuses a
    # call made in a non-admin context.
    admin_api = await _api(hass, admin_id)
    tool = next(t for t in admin_api.tools if t.name == "apply_change")
    result = await tool.async_call(
        hass, llm.ToolInput(tool_name="apply_change", tool_args={"change_id": "x"}), _ctx(hass_read_only_user.id)
    )
    assert "admin" in result.data["error"]


async def test_apply_change_off_by_default(hass, fake_anthropic, hass_admin_user):  # noqa: ARG001
    entry = await _setup(hass, **{CONF_MCP_ENABLED: True})
    api = await _api(hass, hass_admin_user.id)
    names = {t.name for t in api.tools}
    assert "apply_change" not in names
    assert {"list_pending_changes", "reject_change", "propose_entity_update"} <= names

    # A client holding a stale tool list still can't apply.
    from custom_components.claude_chat.mcp_api import MCP_ONLY_TOOLS, _ClaudeChatTool

    tool = _ClaudeChatTool(next(d for d in MCP_ONLY_TOOLS if d["name"] == "apply_change"))
    result = await tool.async_call(
        hass, llm.ToolInput(tool_name="apply_change", tool_args={"change_id": "x"}), _ctx(hass_admin_user.id)
    )
    assert "panel" in result.data["error"]
    assert entry.options.get(CONF_MCP_ALLOW_APPLY) is None


async def _propose_label(api, name, summary, **extra):
    return await _call(
        api, "propose_registry_item",
        registry="label", action="create", fields={"name": name}, summary=summary, **extra,
    )


def _today():
    from homeassistant.util import dt as dt_util

    return dt_util.now().date().isoformat()


async def test_read_only_call_creates_no_session(hass, configured_entry, admin_id):
    api = await _api(hass, admin_id)
    await _call(api, "list_entities")
    await _call(api, "list_pending_changes")
    assert hass.data[DOMAIN]["store"].list_sessions() == []


async def test_mcp_session_named_after_first_change(hass, configured_entry, admin_id):
    api = await _api(hass, admin_id)
    store = hass.data[DOMAIN]["store"]
    long_summary = "Create a label for all the garden irrigation valves and sprinklers in the backyard"
    await _propose_label(api, "Garten", long_summary)
    [s] = store.list_sessions()
    title = s["title"]
    assert title.endswith("…") and len(title) <= 60
    assert long_summary.startswith(title[:-1])
    assert store.get(s["id"]).mcp_day == _today()

    # Second proposal: same chat, title unchanged.
    await _propose_label(api, "Keller", "Basement label")
    [s] = store.list_sessions()
    assert s["title"] == title and s["pending_count"] == 2


async def test_chat_title_wins_and_never_reaches_registry(hass, configured_entry, admin_id):
    api = await _api(hass, admin_id)
    registry = hass.data[DOMAIN]["tools"]
    seen = []
    orig = registry.call

    async def spy(name, args, session_id, tool_use_id=None):
        seen.append(dict(args))
        return await orig(name, args, session_id, tool_use_id)

    registry.call = spy
    try:
        await _propose_label(api, "Garten", "Some summary", chat_title="  Tapo-Kameras umstellen ")
    finally:
        registry.call = orig
    assert all("chat_title" not in a for a in seen) and seen
    [s] = hass.data[DOMAIN]["store"].list_sessions()
    assert s["title"] == "Tapo-Kameras umstellen"


async def test_user_renamed_mcp_session_keeps_name(hass, configured_entry, admin_id):
    api = await _api(hass, admin_id)
    store = hass.data[DOMAIN]["store"]
    await _propose_label(api, "A", "first")
    [s] = store.list_sessions()
    await store.rename(s["id"], "My own name")
    await _propose_label(api, "B", "second", chat_title="Other title")
    [s] = store.list_sessions()
    assert s["title"] == "My own name" and s["pending_count"] == 2


async def test_legacy_titled_session_is_reused(hass, configured_entry, admin_id):
    store = hass.data[DOMAIN]["store"]
    legacy = await store.create(title=LEGACY_MCP_SESSION_PREFIX + _today())
    api = await _api(hass, admin_id)
    await _propose_label(api, "A", "Garden label")
    [s] = store.list_sessions()
    assert s["id"] == legacy.id and s["title"] == "Garden label"
    assert store.get(legacy.id).mcp_day == _today()


async def test_new_mcp_session_gets_placeholder_until_staged(hass, configured_entry, admin_id):
    api = await _api(hass, admin_id)
    # A proposal that fails to stage leaves the placeholder title.
    res = await _call(api, "propose_registry_item", registry="nope", action="create", fields={}, summary="x")
    assert "error" in res
    [s] = hass.data[DOMAIN]["store"].list_sessions()
    assert s["title"] == MCP_SESSION_PREFIX + _today()
