"""Home Assistant's own "Home Assistant" LLM API (HA ≥ 2026.12) in the panel
and its effect on our MCP tool list. The test env predates that API, so a
minimal stand-in is registered under its id."""
from __future__ import annotations

import json

import probatio
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import llm
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.claude_chat.claude_client import ClaudeClient
from custom_components.claude_chat.const import CONF_MCP_ENABLED, DOMAIN
from custom_components.claude_chat.ha_llm_tools import HA_API_ID, REPLACED_BY_HA
from custom_components.claude_chat.mcp_api import API_ID
from custom_components.claude_chat.storage import Message, SessionStore
from custom_components.claude_chat.tools import TOOL_DEFINITIONS, ToolRegistry

from .fake_anthropic import FakeAsyncAnthropic, text_event, tool_use_event

READ = llm.ToolAnnotations(read_only=True, destructive=False, idempotent=True, open_world=False)
WRITE = llm.ToolAnnotations(read_only=False, destructive=True, idempotent=False, open_world=True)


class _FakeTool(llm.Tool):
    integration = "test"

    def __init__(self, name, annotations, result=None, fail=False, params=None):
        self.name = name
        self.description = f"{name} description"
        self.annotations = annotations
        self.parameters = probatio.Schema(params or {})
        self._result = result if result is not None else {"ok": name}
        self._fail = fail
        self.calls: list[dict] = []

    async def async_call(self, hass, tool_input, llm_context):
        self.calls.append({"args": tool_input.tool_args, "user_id": llm_context.context.user_id})
        if self._fail:
            raise HomeAssistantError("boom")
        return llm.ToolResult(data=self._result)


class _Instance(llm.APIInstance):
    async def async_call_tool(self, tool_input):
        # The real one first appends a conversation-trace event, which needs
        # the Assist stack (hassil) that the test env lacks.
        for tool in self.tools:
            if tool.name == tool_input.tool_name:
                return await tool.async_call(self.api.hass, tool_input, self.llm_context)
        raise HomeAssistantError(f'Tool "{tool_input.tool_name}" not found')


class _FakeHomeAssistantAPI(llm.API):
    def __init__(self, hass, tools):
        super().__init__(hass=hass, id=HA_API_ID, name="Home Assistant")
        self.fake_tools = tools

    async def async_get_api_instance(self, llm_context):
        return _Instance(api=self, api_prompt="", llm_context=llm_context, tools=self.fake_tools)


def _tools():
    return {
        t.name: t
        for t in [
            _FakeTool(
                "system_log__get_entries", READ,
                result={"entries": ["x" * 100]},
                params={probatio.Optional("level"): str},
            ),
            _FakeTool("trace__list_traces", READ, params={probatio.Required("entity_id"): str}),
            _FakeTool("trace__get_trace", READ),
            _FakeTool("homeassistant__search_actions", READ, fail=True),
            _FakeTool("homeassistant__call_action", WRITE),  # write: never offered
            _FakeTool("config__get_core_config", WRITE),  # allowlisted, but not read-only
            _FakeTool("automation__get_config", READ),  # read-only, not allowlisted
        ]
    }


@pytest.fixture
def ha_api(hass):
    tools = _tools()
    unregister = llm.async_register_api(hass, _FakeHomeAssistantAPI(hass, list(tools.values())))
    yield tools
    unregister()


async def _client(hass, fake):
    store = SessionStore(hass)
    await store.async_load()
    client = ClaudeClient.__new__(ClaudeClient)
    client._client = fake
    client._default_model = "test"
    client._tools = ToolRegistry(hass, store)
    return client, await store.create()


async def _noop(_e):
    return None


def _names(call):
    return [t["name"] for t in call["tools"]]


async def test_panel_offers_ha_read_tools_and_hides_duplicates(hass, ha_api, hass_admin_user):
    fake = FakeAsyncAnthropic().script(
        tool_use_event(tool_id="t1", name="system_log__get_entries", input_obj={"level": "ERROR"}),
        tool_use_event(tool_id="t2", name="homeassistant__search_actions", input_obj={}),
        tool_use_event(tool_id="t3", name="homeassistant__call_action", input_obj={}),
        text_event("done"),
    )
    client, session = await _client(hass, fake)
    events: list[dict] = []

    async def emit(e):
        events.append(e)

    history = [Message(role="user", content=[{"type": "text", "text": "errors?"}])]
    new = await client.stream_chat(history, session.id, emit, user_id=hass_admin_user.id)

    names = _names(fake.calls[0])
    ha_names = [n for n in names if "__" in n]
    # Allowlisted + read-only only, sorted, after ours.
    assert ha_names == [
        "homeassistant__search_actions",
        "system_log__get_entries",
        "trace__get_trace",
        "trace__list_traces",
    ]
    assert names[-len(ha_names):] == ha_names
    assert fake.calls[0]["tools"][-1].get("cache_control") == {"type": "ephemeral"}
    for hidden in REPLACED_BY_HA:
        assert hidden not in names
    assert "get_state_history" in names and "list_entities" in names
    # Identical tool list on every turn (stable prefix for caching).
    assert all(c["tools"] == fake.calls[0]["tools"] for c in fake.calls)
    # Schema converted to JSON schema.
    trace_def = next(t for t in fake.calls[0]["tools"] if t["name"] == "trace__list_traces")
    assert trace_def["input_schema"] == {
        "type": "object",
        "properties": {"entity_id": {"type": "string"}},
        "required": ["entity_id"],
    }

    # Dispatch with the panel user's context.
    assert ha_api["system_log__get_entries"].calls == [
        {"args": {"level": "ERROR"}, "user_id": hass_admin_user.id}
    ]
    results = [b for m in new if m.role == "user" for b in m.content]
    ok, failed, write = results
    assert json.loads(ok["content"]) == {"entries": ["x" * 100]}
    assert "is_error" not in ok
    assert failed["is_error"] is True and "boom" in failed["content"]
    # A write tool is not ours to call even if the model names it.
    assert ha_api["homeassistant__call_action"].calls == []
    assert "Unknown tool" in write["content"]
    assert any(e["type"] == "turn_complete" for e in events)


async def test_panel_without_user_or_api_keeps_own_tools(hass, ha_api):
    fake = FakeAsyncAnthropic().script(text_event("hi"))
    client, session = await _client(hass, fake)
    history = [Message(role="user", content=[{"type": "text", "text": "hi"}])]
    await client.stream_chat(history, session.id, _noop)  # no user_id
    names = _names(fake.calls[0])
    assert not [n for n in names if "__" in n]
    assert set(REPLACED_BY_HA) <= set(names)


async def test_older_ha_without_api_keeps_own_tools(hass, hass_admin_user):
    fake = FakeAsyncAnthropic().script(text_event("hi"))
    client, session = await _client(hass, fake)
    history = [Message(role="user", content=[{"type": "text", "text": "hi"}])]
    await client.stream_chat(history, session.id, _noop, user_id=hass_admin_user.id)
    names = _names(fake.calls[0])
    assert set(REPLACED_BY_HA) <= set(names)
    assert not [n for n in names if "__" in n]


async def test_partial_replacement_hides_only_covered_tools(hass, hass_admin_user):
    tools = [_FakeTool("system_log__get_entries", READ)]
    unregister = llm.async_register_api(hass, _FakeHomeAssistantAPI(hass, tools))
    try:
        fake = FakeAsyncAnthropic().script(text_event("hi"))
        client, session = await _client(hass, fake)
        history = [Message(role="user", content=[{"type": "text", "text": "hi"}])]
        await client.stream_chat(history, session.id, _noop, user_id=hass_admin_user.id)
    finally:
        unregister()
    names = set(_names(fake.calls[0]))
    assert "get_error_log" not in names
    assert {"list_automation_traces", "get_automation_trace", "list_services", "get_service"} <= names


async def test_large_ha_result_is_capped(hass, hass_admin_user):
    from custom_components.claude_chat.ha_llm_tools import RESULT_MAX_CHARS, HAReadTools

    tools = [_FakeTool("system_log__get_logs", READ, result={"result": "y" * 100_000})]
    unregister = llm.async_register_api(hass, _FakeHomeAssistantAPI(hass, tools))
    try:
        ha = await HAReadTools.async_create(hass, hass_admin_user.id)
        result, is_error = await ha.async_call("system_log__get_logs", {})
    finally:
        unregister()
    assert not is_error
    assert len(json.dumps(result)) < RESULT_MAX_CHARS + 200


# --- MCP ---------------------------------------------------------------------


@pytest.fixture
async def mcp_entry(hass, fake_anthropic):  # noqa: ARG001
    entry = MockConfigEntry(domain=DOMAIN, data={"api_key": ""}, options={CONF_MCP_ENABLED: True})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
def mcp_server(hass):
    """Add a loaded-looking mcp_server entry (the component itself needs
    packages the test env lacks, so it's never really set up)."""
    entries = []

    def add(**data):
        entry = MockConfigEntry(domain="mcp_server", data=data, state=ConfigEntryState.LOADED)
        entry.add_to_hass(hass)
        entries.append(entry)

    yield add
    for entry in entries:  # else teardown tries to unload it
        entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def _mcp_names(hass, user_id):
    ctx = llm.LLMContext(
        platform="mcp_server", context=Context(user_id=user_id), language="*",
        assistant="conversation", device_id=None,
    )
    api = await llm.async_get_api(hass, API_ID, ctx)
    return {t.name for t in api.tools}


@pytest.mark.parametrize(
    "data",
    [
        {"all_llm_apis": True, "llm_hass_api": []},
        {"all_llm_apis": False, "llm_hass_api": [API_ID, HA_API_ID]},
        {"llm_hass_api": [API_ID, HA_API_ID]},  # entries from before all_llm_apis
    ],
)
async def test_mcp_hides_duplicates_when_ha_api_served(hass, mcp_entry, ha_api, hass_admin_user, mcp_server, data):
    mcp_server(**data)
    names = await _mcp_names(hass, hass_admin_user.id)
    assert not set(REPLACED_BY_HA) & names
    assert not [n for n in names if "__" in n]  # HA serves its tools itself
    assert {d["name"] for d in TOOL_DEFINITIONS} - set(REPLACED_BY_HA) <= names


@pytest.mark.parametrize("data", [None, {"all_llm_apis": False, "llm_hass_api": [API_ID]}, {"llm_hass_api": API_ID}])
async def test_mcp_keeps_tools_when_ha_api_not_served(hass, mcp_entry, ha_api, hass_admin_user, mcp_server, data):
    if data is not None:
        mcp_server(**data)
    names = await _mcp_names(hass, hass_admin_user.id)
    assert set(REPLACED_BY_HA) <= names


async def test_mcp_keeps_tools_on_older_ha(hass, mcp_entry, hass_admin_user, mcp_server):
    mcp_server(all_llm_apis=True, llm_hass_api=[])
    names = await _mcp_names(hass, hass_admin_user.id)
    assert set(REPLACED_BY_HA) <= names
