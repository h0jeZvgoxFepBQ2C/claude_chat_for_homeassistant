# Claude Chat & Extended MCP for Home Assistant

A sidebar chat panel powered by Anthropic's Claude that can inspect and change your Home Assistant — and the same tools for claude.ai and Claude Desktop over MCP.

## Features

- **Sidebar panel** — "Claude Chat" appears in the HA sidebar, with a chat UI and persistent sessions.
- **Tool use** — Claude can list entities/areas and read your Lovelace dashboards.
- **Diff + approve** — when Claude proposes a dashboard change, you see a diff and click Apply or Reject. Nothing changes without your OK.
- **Streaming** — responses stream live over Home Assistant's websocket.

## Setup

1. Install via HACS.
2. Restart Home Assistant.
3. Settings → Devices & Services → Add Integration → "Claude Chat & Extended MCP".
4. Paste your Anthropic API key.
