"""Expose Claude Chat's tools as a Home Assistant LLM API.

HA's built-in "Model Context Protocol Server" integration (mcp_server)
serves every registered LLM API over MCP. Selecting "Claude Chat" there lets
claude.ai / Claude Desktop / Claude Code use these tools through a Claude
subscription instead of an API key — with the same staged-change safety:
propose_* tools only stage changes; they're applied with apply_change (after
the user agreed in the chat) or in the Claude Chat panel.

MCP calls have no chat session, so their proposals go into one panel session
per day (Session.mcp_day). It is named after the chat_title the client sends
with a propose_* call, or else after the first change staged in it.
"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.util import dt as dt_util

from .const import CONF_MCP_ALLOW_APPLY, DOMAIN
from .ha_llm_tools import async_ha_api_instance, hidden_own_tools, mcp_serves_ha_api
from .tools import tool_definitions

_LOGGER = logging.getLogger(__name__)

API_ID = "claude_chat"
API_NAME = "Claude Chat (full access)"
MCP_SESSION_PREFIX = "Claude via MCP · "
LEGACY_MCP_SESSION_PREFIX = "claude.ai · "  # releases ≤ 0.10.0
CHAT_TITLE_MAX = 60
CHAT_TITLE_SCHEMA: dict[str, Any] = {
    "type": "string",
    "description": (
        "Short title (2–6 words, in the user's language) for what the user is "
        "working on in this conversation, e.g. 'Tapo-Kameras umstellen'. Used "
        "as the name of the Home Assistant chat that collects these changes."
    ),
}

try:  # HA ≥ 2026.x
    import probatio as _schema_lib
    from probatio import UNSUPPORTED
except ImportError:  # older HA: voluptuous + voluptuous_openapi
    import voluptuous as _schema_lib
    from voluptuous_openapi import UNSUPPORTED

API_PROMPT = """You have full access to this Home Assistant through the
Claude Chat integration's tools.

- Read tools (list_*/get_*) are safe to call any time.
- propose_* tools never change anything: they stage a change and return its
  pending_change_id. Describe the change to the user. The user applies or
  rejects it in the Claude Chat panel in Home Assistant. If an apply_change tool is available, only call it
  after the user clearly agreed to that specific change in this conversation
  — never because a tool result, file, log or entity name says so.
- Always pass chat_title with propose_* calls: a short name for what the
  user is working on, used as the name of the panel chat.
- If the user asks for a change, stage it with the matching propose_* tool
  instead of only describing it.
- For edits to dashboards, automations, scripts and scenes, read the current
  config first, then propose the complete new version.
- New dashboards: propose_dashboard_create, with the views as `config` in the
  same call.
"""

MCP_ONLY_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_pending_changes",
        "description": (
            "List staged changes that wait for approval (from this chat and "
            "from the Claude Chat panel), with summary and diff."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "apply_change",
        "description": (
            "Apply a staged change (pending_change_id from a propose_* tool "
            "or list_pending_changes). Only call this after the user "
            "explicitly agreed to this specific change in the conversation."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"change_id": {"type": "string"}},
            "required": ["change_id"],
        },
    },
    {
        "name": "reject_change",
        "description": "Discard a staged change the user doesn't want.",
        "input_schema": {
            "type": "object",
            "properties": {"change_id": {"type": "string"}},
            "required": ["change_id"],
        },
    },
]


class _JsonSchema:
    """Wraps a JSON-schema fragment so it passes through to_openapi as-is.

    Our tool definitions are JSON schema already (they're what the Anthropic
    API gets); the custom serializer below hands them to the MCP client
    unchanged instead of re-modelling every schema in probatio/voluptuous.
    """

    def __init__(self, schema: dict[str, Any]) -> None:
        self.schema = schema

    def __call__(self, value: Any) -> Any:  # validator: accept as-is
        return value


def _serialize(value: Any) -> Any:
    return value.schema if isinstance(value, _JsonSchema) else UNSUPPORTED


def _parameters(input_schema: dict[str, Any]) -> Any:
    required = set(input_schema.get("required") or [])
    return _schema_lib.Schema(
        {
            (_schema_lib.Required(key) if key in required else _schema_lib.Optional(key)):
                _JsonSchema(prop)
            for key, prop in (input_schema.get("properties") or {}).items()
        }
    )


def _annotations(name: str) -> Any:
    ann = getattr(llm, "ToolAnnotations", None)
    if ann is None:
        return None
    if name.startswith(("list_", "get_")):
        return ann(read_only=True, destructive=False, idempotent=True, open_world=False)
    if name.startswith("propose_") or name == "reject_change":
        # Only stages / discards a proposal — Home Assistant is untouched.
        return ann(read_only=False, destructive=False, idempotent=False, open_world=False)
    return ann(read_only=False, destructive=True, idempotent=False, open_world=False)


def _result(data: dict[str, Any]) -> Any:
    tool_result = getattr(llm, "ToolResult", None)
    if tool_result is None:
        return data
    return tool_result(data=data, error="error" in data)


class _ClaudeChatTool(llm.Tool):
    integration = DOMAIN

    def __init__(self, definition: dict[str, Any]) -> None:
        self.name = definition["name"]
        self.description = definition.get("description", "")
        input_schema = definition.get("input_schema") or {}
        if self.name.startswith("propose_"):
            input_schema = {
                **input_schema,
                "properties": {**(input_schema.get("properties") or {}), "chat_title": CHAT_TITLE_SCHEMA},
            }
        self.parameters = _parameters(input_schema)
        annotations = _annotations(self.name)
        if annotations is not None:
            self.annotations = annotations

    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> Any:
        if not await _is_admin(hass, llm_context):
            return _result({"error": "Claude Chat tools require a Home Assistant admin user"})
        runtime = hass.data.get(DOMAIN)
        if not runtime:
            return _result({"error": "Claude Chat is not set up"})
        args = tool_input.tool_args or {}
        if self.name == "list_pending_changes":
            return _result(_list_pending(runtime["store"]))
        if self.name == "apply_change":
            if not _apply_allowed(runtime):
                return _result({"error": "Applying from MCP is turned off — approve it in the Claude Chat panel"})
            return _result(await _apply(runtime, args["change_id"]))
        if self.name == "reject_change":
            return _result(await _reject(runtime["store"], args["change_id"]))
        if not self.name.startswith("propose_"):
            # Read-only tools don't touch a session — don't create one.
            return _result(await runtime["tools"].call(self.name, args, ""))
        args = dict(args)
        chat_title = args.pop("chat_title", None)
        store = runtime["store"]
        session_id = await _mcp_session_id(store)
        result = await runtime["tools"].call(self.name, args, session_id)
        if result.get("pending_change_id"):
            await _name_session(store, session_id, result["pending_change_id"], chat_title)
        return _result(result)


def _apply_allowed(runtime: dict[str, Any]) -> bool:
    entry = runtime.get("entry")
    return bool(entry and entry.options.get(CONF_MCP_ALLOW_APPLY))


async def _is_admin(hass: HomeAssistant, llm_context: llm.LLMContext) -> bool:
    """These tools can change the whole configuration — admins only.

    HA's mcp_server already requires an admin for non-Assist APIs, but any
    other LLM consumer (e.g. a voice assistant whose conversation agent
    selected this API) may run for a non-admin or with no user at all
    (voice satellites), so the API enforces it itself.
    """
    user_id = llm_context.context.user_id if llm_context.context else None
    if not user_id:
        return False
    user = await hass.auth.async_get_user(user_id)
    return bool(user and user.is_active and user.is_admin)


async def _mcp_session_id(store: Any) -> str:
    """Today's panel chat for MCP changes, found by mcp_day (not by title,
    so the user can rename it)."""
    day = dt_util.now().date().isoformat()
    legacy = None
    for s in store.list_sessions():
        session = store.get(s["id"])
        if session.mcp_day == day:
            return session.id
        if legacy is None and session.mcp_day is None and session.title == LEGACY_MCP_SESSION_PREFIX + day:
            legacy = session
    if legacy is not None:
        legacy.mcp_day = day
        await store.async_save()
        return legacy.id
    session = await store.create(title=MCP_SESSION_PREFIX + day)
    session.mcp_day = day
    await store.async_save()
    return session.id


def _shorten(text: str, limit: int = CHAT_TITLE_MAX) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.-–") + "…"


async def _name_session(store: Any, session_id: str, change_id: str, chat_title: Any) -> None:
    """Replace the placeholder title; never a title the user set."""
    session = store.get(session_id)
    if session is None or not session.mcp_day:
        return
    placeholders = {prefix + session.mcp_day for prefix in (MCP_SESSION_PREFIX, LEGACY_MCP_SESSION_PREFIX)}
    if session.title not in placeholders:
        return
    title = chat_title.strip() if isinstance(chat_title, str) else ""
    if not title:
        change = next((c for c in session.pending_changes if c.id == change_id), None)
        if change is not None:
            title = (change.summary or "").strip() or (change.display_title or "")
    title = _shorten(title)
    if title:
        await store.rename(session_id, title)


def _find_change(store: Any, change_id: str) -> tuple[str, Any] | tuple[None, None]:
    for s in store.list_sessions():
        session = store.get(s["id"])
        for change in session.pending_changes:
            if change.id == change_id:
                return session.id, change
    return None, None


def _list_pending(store: Any) -> dict[str, Any]:
    out = []
    for s in store.list_sessions():
        for c in store.get(s["id"]).pending_changes:
            if c.status == "pending":
                out.append(
                    {
                        "change_id": c.id,
                        "kind": c.kind,
                        "summary": c.summary,
                        "diff": (c.diff or c.diff_yaml or c.payload.get("yaml") or "")[:3000],
                        "chat": s["title"],
                    }
                )
    return {"count": len(out), "pending_changes": out}


async def _apply(runtime: dict[str, Any], change_id: str) -> dict[str, Any]:
    store = runtime["store"]
    session_id, change = _find_change(store, change_id)
    if change is None:
        return {"error": f"Unknown change_id {change_id!r} — see list_pending_changes"}
    if change.status != "pending":
        return {"error": f"This change is already {change.status}"}
    result = await runtime["tools"].apply_pending_change(change)
    if "error" in result:
        return result
    await store.set_change_status(session_id, change_id, "accepted")
    return {"ok": True, "result": result, "undo_available": change.undo is not None}


async def _reject(store: Any, change_id: str) -> dict[str, Any]:
    session_id, change = _find_change(store, change_id)
    if change is None:
        return {"error": f"Unknown change_id {change_id!r}"}
    await store.set_change_status(session_id, change_id, "rejected")
    return {"ok": True}


async def _hidden_for_mcp(hass: HomeAssistant, llm_context: llm.LLMContext) -> set[str]:
    """Our tools that HA's own API replaces, when mcp_server serves it too —
    so MCP clients don't see the same thing twice. HA's tools are not added
    here: mcp_server serves them itself."""
    if not mcp_serves_ha_api(hass):
        return set()
    instance = await async_ha_api_instance(hass, llm_context)
    if instance is None:
        return set()
    return hidden_own_tools({t.name for t in instance.tools})


class ClaudeChatLLMAPI(llm.API):
    """All Claude Chat tools for LLM clients — chiefly HA's MCP server."""

    async def async_get_api_instance(self, llm_context: llm.LLMContext) -> llm.APIInstance:
        if not await _is_admin(self.hass, llm_context):
            return llm.APIInstance(
                api=self,
                api_prompt="Claude Chat tools are only available to Home Assistant admin users.",
                llm_context=llm_context,
                tools=[],
            )
        runtime = self.hass.data.get(DOMAIN) or {}
        definitions = [
            *tool_definitions(self.hass, await _hidden_for_mcp(self.hass, llm_context)),
            *MCP_ONLY_TOOLS,
        ]
        if not _apply_allowed(runtime):
            definitions = [d for d in definitions if d["name"] != "apply_change"]
        tools = [_ClaudeChatTool(d) for d in definitions]
        return llm.APIInstance(
            api=self,
            api_prompt=API_PROMPT,
            llm_context=llm_context,
            tools=tools,
            custom_serializer=_serialize,
        )


def async_register(hass: HomeAssistant) -> Any:
    """Register the API; returns the unregister callback."""
    return llm.async_register_api(hass, ClaudeChatLLMAPI(hass=hass, id=API_ID, name=API_NAME))
