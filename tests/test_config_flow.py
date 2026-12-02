"""Config-flow tests."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from anthropic import AuthenticationError
from homeassistant.data_entry_flow import FlowResultType

from custom_components.claude_chat.const import CONF_API_KEY, CONF_MCP_ENABLED, CONF_MODEL, DOMAIN


async def test_config_flow_happy_path(hass):
    fake_client = SimpleNamespace(
        messages=SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(id="ok")))
    )
    with patch(
        "custom_components.claude_chat.config_flow.AsyncAnthropic",
        return_value=fake_client,
    ), patch(
        "custom_components.claude_chat.claude_client.AsyncAnthropic",
        return_value=fake_client,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        assert result["type"] == FlowResultType.FORM

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_API_KEY: "sk-test", CONF_MODEL: "claude-haiku-4-5-20251001"},
        )
        await hass.async_block_till_done()

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_API_KEY] == "sk-test"
    assert result["options"][CONF_MODEL] == "claude-haiku-4-5-20251001"


async def test_config_flow_invalid_auth(hass):
    fake_response = httpx.Response(
        401, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    )
    bad_client = SimpleNamespace(
        messages=SimpleNamespace(
            create=AsyncMock(
                side_effect=AuthenticationError(
                    message="bad key", response=fake_response, body=None
                )
            )
        )
    )
    with patch(
        "custom_components.claude_chat.config_flow.AsyncAnthropic",
        return_value=bad_client,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_API_KEY: "wrong", CONF_MODEL: "claude-haiku-4-5-20251001"},
        )

    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_config_flow_needs_key_or_mcp(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "", CONF_MCP_ENABLED: False}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "key_or_mcp"}

    with patch("custom_components.claude_chat.claude_client.AsyncAnthropic"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "", CONF_MCP_ENABLED: True}
        )
        await hass.async_block_till_done()
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_API_KEY] == ""
    assert result["options"][CONF_MCP_ENABLED] is True


async def test_options_flow_toggles_mcp_without_revalidating_key(hass):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_API_KEY: "sk-old"}, options={CONF_MODEL: "m"}, title="Claude Chat & Extended MCP"
    )
    entry.add_to_hass(hass)
    validate = AsyncMock()
    with patch("custom_components.claude_chat.config_flow._validate_api_key", validate), patch(
        "custom_components.claude_chat.claude_client.AsyncAnthropic"
    ):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] == FlowResultType.FORM
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_API_KEY: "sk-old", CONF_MODEL: "m", CONF_MCP_ENABLED: True}
        )
        await hass.async_block_till_done()
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_MCP_ENABLED] is True
    validate.assert_not_called()  # unchanged key isn't re-checked


async def test_validate_api_key_builds_client_in_executor(hass):
    """The SDK reads config files on construction — never on the event loop."""
    import threading

    from custom_components.claude_chat.config_flow import _validate_api_key

    built_on: list[threading.Thread] = []

    def build(**kwargs):
        built_on.append(threading.current_thread())
        return SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))

    with patch("custom_components.claude_chat.config_flow.AsyncAnthropic", side_effect=build):
        await _validate_api_key(hass, "sk-test")

    assert built_on == [built_on[0]]
    assert built_on[0] is not threading.current_thread()  # not the loop thread


async def test_unexpected_validation_error_is_logged(hass, caplog):
    broken = SimpleNamespace(
        messages=SimpleNamespace(create=AsyncMock(side_effect=RuntimeError("proxy down")))
    )
    with patch("custom_components.claude_chat.config_flow.AsyncAnthropic", return_value=broken):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "sk-test", CONF_MODEL: "m"}
        )
    assert result["errors"] == {"base": "cannot_connect"}
    assert "proxy down" in caplog.text
