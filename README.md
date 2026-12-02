# Claude Chat & Extended MCP for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)

*A chat panel for Home Assistant — and full-access MCP tools for claude.ai and Claude Desktop.*

> ⚠ **Alpha — usable, feedback welcome.** This is a new integration; please run it on a non-critical instance for now and open issues for anything unexpected. End-to-end flows are covered by tests and live verification, but it hasn't yet had time to soak in the community.
>
> *Unofficial community integration. Not affiliated with or endorsed by Anthropic. "Claude" is a trademark of Anthropic, used here descriptively to identify the supported model.*

A sidebar chat panel powered by Anthropic's Claude. Ask Claude to inspect your Home Assistant, debug automations, or change dashboards, automations, helpers, devices and more in plain English. Every change is staged and shown as a diff so you can approve or reject it before anything is saved. Also usable from claude.ai / Claude Desktop over MCP with a Claude subscription.

## Screenshots

**On the desktop the chat list sits next to the open chat. Ask about your home — Claude calls read-only tools (collapsible) and answers in plain language. Model, effort and the chat's cost sit in the header.**
![answer](screenshots/01_answer.png)

**Changes are only proposed. Open approvals are pinned above the message box, each with a preview of what changes; the chat list shows how many are open and what each chat cost. Click a card to review the full diff in a side panel next to the chat.**
![approvals tray](screenshots/02_approvals_tray.png)

**Click a card to review the full diff in a side panel next to the chat — Apply / Reject, or step through all open changes. Nothing is saved before that.**
![change preview](screenshots/03_change_preview.png)

**Model and effort in the chat's ⋮ menu**
![chat menu](screenshots/04_chat_menu.png)

**On the phone the list and the chat are separate pages, with a back button to the list**

<img src="screenshots/06_mobile_list.png" width="300" alt="chat list on a phone"> <img src="screenshots/07_mobile_chat.png" width="300" alt="chat on a phone">

## What it does

- Adds a **Claude Chat** entry to the HA sidebar.
- Multiple persistent chat sessions, auto-titled after the first message (like ChatGPT). On the desktop the chat list and the open chat sit side by side; on the phone they are separate pages with a back button. Each chat has its own URL, and the latest chat opens when you enter the panel.
- Streaming responses over HA's websocket — markdown, code blocks, and tables render live as Claude types.
- Model and effort picker in the chat's ⋮ menu (live list from Anthropic's Models API, default Claude Opus 5.5); the choice is remembered. If the model's safety filter declines a request, the API automatically answers with a fallback model (server-side fallback, on models that support it).
- Approximate cost per chat (from the token usage the API reports), retry / edit of your last message, and chats keep streaming when you reload or leave the page.
- Chats can be deleted from the list (trash icon), empty ones in one go from the list's ⋮ menu.
- **Stop** button to cancel a streaming response mid-flight.
- Claude has a small, scoped set of HA tools:
  - `list_entities`, `get_entity`, `list_areas`
  - `list_dashboards`, `get_dashboard`, `list_lovelace_resources`
  - `list_automations`, `get_automation`, `list_services`
  - `list_scenes`, `get_scene`, `list_labels`, `list_orphaned_entities`
  - `list_devices`, `list_floors`, `list_config_entries`
  - **Debugging**: `get_error_log` (HA system log), `list_automation_traces`, `get_automation_trace`, `get_state_history`, `list_repairs` (Settings → Repairs, incl. Spook) — ask *"why didn't my X automation fire yesterday"* and Claude pulls the trace, reads the conditions/triggers, and explains
  - `propose_dashboard_update`, `propose_service_call`,
    `propose_automation_create`, `propose_automation_update`,
    `propose_automation_delete`, `propose_scene_*`, `propose_script_*`,
    `propose_helper_*` (incl. zones and persons), `propose_entity_update`
    (rename incl. entity_id, area, labels, disable/hide, Assist aliases and
    exposure), `propose_entity_remove` (stale entities only),
    `propose_device_update` (name, area, labels, disable),
    `propose_registry_item` (create/update/delete areas, floors, labels),
    `propose_config_entry_action` (reload/disable/enable an integration),
    `propose_repair_ignore` — all **stage** changes for your approval
- Dashboard edits show a unified diff. Service calls show the payload. Automations show the YAML. Nothing is applied without you clicking **Apply**.
- Applied changes get an **Undo** button that restores the state from right before the change (not available for service calls, entity removal, integration reloads and deleting areas/floors/labels).
- Open approvals are pinned above the message box as small cards with a diff preview — click one for the full change, or apply/reject straight from the card.

## Examples

- *"What temperature sensors do I have?"*
- *"Add a card to the test dashboard with my living-room temperature."*
- *"Make a stack of 3 gauge cards for the upstairs sensors."*
- *"Turn off all the lights in the bedroom."* (proposes a `light.turn_off` service call for approval)
- *"Create an automation that notifies me when the front door opens."* (proposes new YAML for `automations.yaml`)
- *"Why didn't my bathroom-light automation trigger last night?"* (reads the recent traces, finds the failing condition, explains)
- *"Show me when the front door sensor changed in the last 24 hours."*

## Installation (HACS)

1. HACS → Integrations → ⋮ → Custom repositories → add this repo, category "Integration".
2. Install **Claude Chat & Extended MCP**.
3. Restart Home Assistant.
4. Settings → Devices & Services → **Add Integration** → search "Claude Chat & Extended MCP".
5. Paste your Anthropic API key (get one at [console.anthropic.com](https://console.anthropic.com)) — or leave it empty and turn on MCP (next section) to use Claude through your Claude subscription.

## Use it from claude.ai or Claude Desktop (MCP, with your Claude subscription)

The panel chat calls Anthropic's API and needs an API key (billed per use). A Claude subscription (Pro, Max, Team, Enterprise) can't be used for that — but claude.ai and Claude Desktop can use this integration's tools over MCP:

1. Claude Chat & Extended MCP → **Configure** → turn on **Offer the tools over MCP**. (The API key is optional then; without it the panel is for approving changes only.)
2. Add Home Assistant's built-in **Model Context Protocol Server** integration and select **Claude Chat (full access)** (or "All LLM APIs"). Only admin users can use it.
3. In claude.ai → Settings → Connectors, add your Home Assistant MCP URL (`https://<your-home-assistant>/api/mcp`, must be reachable from the internet, e.g. via Home Assistant Cloud) and log in with your HA account.

Claude then has the same tools as in the panel. Changes are only staged — you approve them in the panel, where they show up in a "claude.ai · ‹date›" chat. Optionally, **Let MCP clients apply changes themselves** lets Claude apply them after asking you (`apply_change`). It's off by default: content Claude reads (files, logs, entity names) could try to talk it into applying something, so if you turn it on, keep claude.ai asking before every `apply_change`.

## Limitations / not yet supported

- YAML-mode dashboards are read-only (HA can't edit YAML files programmatically from a running integration).
- Auto-generated default dashboards work — they're materialised in storage on first save.
- **Automations**: create / update / delete is supported — Claude writes to `automations.yaml` and triggers `automation.reload`. Requires the default `automation: !include automations.yaml` line in `configuration.yaml`. Storage-mode-only automations (created in the UI without a YAML backing) are not yet supported for editing.
- No support yet for: helpers created through a config flow (template, group, utility meter, …), energy config. See TODO.md.
- Live HA state changes don't stream into the chat (Claude only sees what tools fetch when called).
- Single integration instance only.

## Privacy

The integration sends prompts and the **result of any tool calls Claude makes** (entity lists, dashboard configs, etc.) to Anthropic's API over HTTPS. Over MCP, tool results go to the MCP client you connected (claude.ai, Claude Desktop). It does not stream your full HA state — only what tools fetch. Sessions are stored locally in HA's `.storage/claude_chat.sessions`.

## Development

```bash
make setup           # creates .venv with HA core + test deps
make test            # runs pytest (mocked Anthropic API, no tokens spent)
make ha-up           # local HA in Docker at http://localhost:8123
make ha-logs
```

See [dev/README.md](dev/README.md) for details on the dev container (auth bypass, pre-seeded sensors, hot-reload). End-to-end UI tests via Playwright: `.venv/bin/python dev/scripts/screenshots.py`.

## License

See [LICENSE](LICENSE).
