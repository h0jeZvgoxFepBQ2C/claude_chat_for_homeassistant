"""Read-only tools from Home Assistant's own "Home Assistant" LLM API.

Since HA 2026.12 core registers a second LLM API (id "homeassistant") whose
tools come from each integration's llm.py platform (system log, traces,
long-term statistics, template rendering, action search, …). The panel chat
offers an explicit allowlist of those tools to Claude — only ones HA marks
read_only, never write tools such as homeassistant__call_action, which would
bypass the approval step. Where an HA tool replaces a weaker one of ours, ours
is hidden (`hidden_own_tools`); on older HA nothing changes.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm

from .const import DOMAIN
from .tools import _cap_json

_LOGGER = logging.getLogger(__name__)

HA_API_ID: str = getattr(llm, "LLM_API_HOME_ASSISTANT", "homeassistant")

# Read-only HA tools offered in the panel. HA tools that duplicate one of ours
# that we keep (automation__/script__/scene__ config getters, repairs__,
# config__get_*_settings, hassio__get_apps, …) are left out on purpose.
HA_READ_TOOLS: frozenset[str] = frozenset(
    {
        "blueprint__get_blueprint",
        "blueprint__list_blueprints",
        "config__get_core_config",
        "config__get_flows_in_progress",
        "config__search_integrations",
        "energy__get_preferences",
        "hassio__get_logs",
        "history__get_history",
        "history__search_statistics",
        "homeassistant__render_template",
        "homeassistant__search_actions",
        "search__search",
        "system_health__get_system_info",
        "system_log__get_entries",
        "system_log__get_logs",
        "trace__get_trace",
        "trace__list_traces",
    }
)

# Our tool -> the HA tools that replace it. Ours is hidden only when all of
# them are available.
REPLACED_BY_HA: dict[str, frozenset[str]] = {
    "get_error_log": frozenset({"system_log__get_entries"}),
    "list_automation_traces": frozenset({"trace__list_traces", "trace__get_trace"}),
    "get_automation_trace": frozenset({"trace__list_traces", "trace__get_trace"}),
    "list_services": frozenset({"homeassistant__search_actions"}),
    "get_service": frozenset({"homeassistant__search_actions"}),
}

RESULT_MAX_CHARS = 40_000

try:  # HA ≥ 2026.x
    from probatio import to_openapi as _to_openapi

    def _convert(schema: Any, serializer: Any) -> dict[str, Any]:
        return _to_openapi(schema, custom_serializer=serializer, openapi_version="3.1.0")

except ImportError:  # older HA
    from voluptuous_openapi import convert as _vo_convert

    def _convert(schema: Any, serializer: Any) -> dict[str, Any]:
        return _vo_convert(schema, custom_serializer=serializer)


def ha_api_registered(hass: HomeAssistant) -> bool:
    return any(api.id == HA_API_ID for api in llm.async_get_apis(hass))


def hidden_own_tools(ha_tool_names: set[str] | frozenset[str]) -> set[str]:
    """Our tools whose HA replacements are all present."""
    return {own for own, repl in REPLACED_BY_HA.items() if repl <= ha_tool_names}


def _offered(tool: llm.Tool) -> bool:
    annotations = getattr(tool, "annotations", None)
    return tool.name in HA_READ_TOOLS and bool(getattr(annotations, "read_only", False))


def _tool_param(tool: llm.Tool, serializer: Any) -> dict[str, Any]:
    """Anthropic tool definition, built like HA's own anthropic integration."""
    schema = _convert(tool.parameters, serializer)
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": schema.get("properties") or {},
    }
    if required := schema.get("required"):
        input_schema["required"] = required
    return {
        "name": tool.name,
        "description": tool.description or "",
        "input_schema": input_schema,
    }


async def async_ha_api_instance(
    hass: HomeAssistant, llm_context: llm.LLMContext
) -> llm.APIInstance | None:
    if not ha_api_registered(hass):
        return None
    try:
        return await llm.async_get_api(hass, HA_API_ID, llm_context)
    except Exception:  # noqa: BLE001 — never break the chat over this
        _LOGGER.warning("Home Assistant LLM API unavailable", exc_info=True)
        return None


class HAReadTools:
    """The allowlisted read-only HA tools for one panel request."""

    def __init__(self, instance: llm.APIInstance | None) -> None:
        self._instance = instance
        tools = [t for t in (instance.tools if instance else []) if _offered(t)]
        self._names = {t.name for t in tools}
        self.definitions: list[dict[str, Any]] = []
        for tool in sorted(tools, key=lambda t: t.name):  # stable for caching
            try:
                self.definitions.append(_tool_param(tool, instance.custom_serializer))
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Skipping HA tool %s: schema not convertible", tool.name, exc_info=True)
                self._names.discard(tool.name)
        if instance is not None:
            _LOGGER.debug("Home Assistant LLM API: offering %s", sorted(self._names))

    @classmethod
    async def async_create(
        cls, hass: HomeAssistant, user_id: str | None, language: str | None = None
    ) -> HAReadTools:
        if not user_id:
            return cls(None)
        llm_context = llm.LLMContext(
            platform=DOMAIN,
            context=Context(user_id=user_id),
            language=language,
            assistant=DOMAIN,
            device_id=None,
        )
        return cls(await async_ha_api_instance(hass, llm_context))

    @property
    def names(self) -> set[str]:
        return set(self._names)

    def handles(self, name: str) -> bool:
        return name in self._names

    async def async_call(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Run an HA tool; returns (result, is_error). Never raises."""
        if self._instance is None or name not in self._names:
            return {"error": f"Unknown tool: {name}"}, True
        try:
            response = await self._instance.async_call_tool(
                llm.ToolInput(tool_name=name, tool_args=dict(args or {}))
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("HA tool %s failed", name, exc_info=True)
            return {"error": str(err) or type(err).__name__}, True
        data = getattr(response, "data", response)
        is_error = bool(getattr(response, "error", False))
        if not isinstance(data, dict):
            data = {"result": data}
        return _cap_result(data), is_error


def _cap_result(data: dict[str, Any]) -> dict[str, Any]:
    text = json.dumps(data, default=str, ensure_ascii=False)
    if len(text) <= RESULT_MAX_CHARS:
        return data
    capped = _cap_json(data, max_str=4_000, max_items=200)
    text = json.dumps(capped, default=str, ensure_ascii=False)
    if len(text) <= RESULT_MAX_CHARS:
        return capped
    return {
        "truncated": True,
        "result": text[:RESULT_MAX_CHARS]
        + f"… [{len(text) - RESULT_MAX_CHARS} more chars — narrow the query]",
    }


def mcp_serves_ha_api(hass: HomeAssistant) -> bool:
    """Whether HA's mcp_server serves the "Home Assistant" API too.

    mcp_server stores its choice in the config entry data: `all_llm_apis`
    (HA ≥ 2026.12) or the `llm_hass_api` list (older entries: one string).
    """
    if not ha_api_registered(hass):
        return False
    for entry in hass.config_entries.async_entries("mcp_server"):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        if entry.data.get("all_llm_apis"):
            return True
        api_ids = entry.data.get("llm_hass_api") or []
        if isinstance(api_ids, str):
            api_ids = [api_ids]
        if HA_API_ID in api_ids:
            return True
    return False
