"""Constants for the Claude Chat integration."""
from __future__ import annotations

DOMAIN = "claude_chat"

CONF_API_KEY = "api_key"
CONF_MODEL = "model"
# Serve our tools as an HA LLM API, so HA's MCP Server integration can hand
# them to claude.ai / Claude Desktop (subscription instead of API key).
CONF_MCP_ENABLED = "mcp_enabled"
# Whether MCP clients may apply staged changes themselves (apply_change).
# Off by default: then changes from claude.ai are only applied in the panel,
# out of reach of the model — content Claude reads (files, logs, entity
# names) could otherwise talk it into applying something.
CONF_MCP_ALLOW_APPLY = "mcp_allow_apply"

DEFAULT_MODEL = "claude-opus-5-5"

PANEL_URL_PATH = "claude-chat"
PANEL_TITLE = "Claude Chat"
PANEL_ICON = "mdi:message-text"

FRONTEND_URL = "/claude_chat_static"
FRONTEND_SCRIPT = "claude-chat-panel.js"

STORAGE_KEY = f"{DOMAIN}.sessions"
STORAGE_VERSION = 1

MAX_TURNS_PER_REQUEST = 16
# Current models always think, and thinking counts against max_tokens — 8192
# truncated longer turns. Only tokens actually generated are billed.
DEFAULT_MAX_TOKENS = 32000
