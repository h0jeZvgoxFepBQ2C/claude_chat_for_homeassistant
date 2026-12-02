"""Config flow for Claude Chat."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from anthropic import AsyncAnthropic, AuthenticationError
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_API_KEY,
    CONF_MCP_ALLOW_APPLY,
    CONF_MCP_ENABLED,
    CONF_MODEL,
    DEFAULT_MODEL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _schema(api_key: str, model: str, mcp_enabled: bool, allow_apply: bool) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(CONF_API_KEY, default=api_key): _PASSWORD,
            vol.Optional(CONF_MODEL, default=model): str,
            vol.Optional(CONF_MCP_ENABLED, default=mcp_enabled): BooleanSelector(),
            vol.Optional(CONF_MCP_ALLOW_APPLY, default=allow_apply): BooleanSelector(),
        }
    )


async def _validate_api_key(hass: HomeAssistant, api_key: str) -> None:
    # The SDK reads config files and SSL certs at construction time, which
    # would block the event loop — build it in the executor.
    client = await hass.async_add_executor_job(lambda: AsyncAnthropic(api_key=api_key))
    # Cheapest possible call to verify auth.
    await client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=1,
        messages=[{"role": "user", "content": "hi"}],
    )


async def _check(
    hass: HomeAssistant, user_input: dict[str, Any], previous_key: str | None = None
) -> dict[str, str]:
    """Errors for the form: need a working key, or MCP as the only way in."""
    api_key = (user_input.get(CONF_API_KEY) or "").strip()
    if not api_key:
        return {} if user_input.get(CONF_MCP_ENABLED) else {"base": "key_or_mcp"}
    if api_key == previous_key:
        return {}
    try:
        await _validate_api_key(hass, api_key)
    except AuthenticationError:
        return {"base": "invalid_auth"}
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Could not reach the Anthropic API")
        return {"base": "cannot_connect"}
    return {}


class ClaudeChatConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _check(self.hass, user_input)
            if not errors:
                return self.async_create_entry(
                    title="Claude Chat & Extended MCP",
                    data={CONF_API_KEY: (user_input.get(CONF_API_KEY) or "").strip()},
                    options={
                        CONF_MODEL: user_input.get(CONF_MODEL, DEFAULT_MODEL),
                        CONF_MCP_ENABLED: bool(user_input.get(CONF_MCP_ENABLED)),
                        CONF_MCP_ALLOW_APPLY: bool(user_input.get(CONF_MCP_ALLOW_APPLY)),
                    },
                )

        defaults = user_input or {}
        return self.async_show_form(
            step_id="user",
            data_schema=_schema(
                defaults.get(CONF_API_KEY, ""),
                defaults.get(CONF_MODEL, DEFAULT_MODEL),
                bool(defaults.get(CONF_MCP_ENABLED, False)),
                bool(defaults.get(CONF_MCP_ALLOW_APPLY, False)),
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return ClaudeChatOptionsFlow(config_entry)


def current_api_key(entry) -> str:
    """The key from the options (changed later) or the initial setup."""
    return entry.options.get(CONF_API_KEY, entry.data.get(CONF_API_KEY, "")) or ""


class ClaudeChatOptionsFlow(OptionsFlow):
    def __init__(self, config_entry) -> None:
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        previous_key = current_api_key(self._entry)
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _check(self.hass, user_input, previous_key)
            if not errors:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_API_KEY: (user_input.get(CONF_API_KEY) or "").strip(),
                        CONF_MODEL: user_input.get(CONF_MODEL, DEFAULT_MODEL),
                        CONF_MCP_ENABLED: bool(user_input.get(CONF_MCP_ENABLED)),
                        CONF_MCP_ALLOW_APPLY: bool(user_input.get(CONF_MCP_ALLOW_APPLY)),
                    },
                )

        opts = self._entry.options
        defaults = user_input or {}
        return self.async_show_form(
            step_id="init",
            data_schema=_schema(
                defaults.get(CONF_API_KEY, previous_key),
                defaults.get(CONF_MODEL, opts.get(CONF_MODEL, DEFAULT_MODEL)),
                bool(defaults.get(CONF_MCP_ENABLED, opts.get(CONF_MCP_ENABLED, False))),
                bool(defaults.get(CONF_MCP_ALLOW_APPLY, opts.get(CONF_MCP_ALLOW_APPLY, False))),
            ),
            errors=errors,
        )
