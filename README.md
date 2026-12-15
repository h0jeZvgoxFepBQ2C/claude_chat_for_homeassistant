# Claude Chat & Extended MCP for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)

*A Claude chat panel in your Home Assistant sidebar, plus the same tools for claude.ai and Claude Desktop over MCP.*

- Ask, debug and change your Home Assistant in plain language: dashboards, automations, scripts, scenes, helpers, devices and more.
- Every change is a reviewable diff. Nothing is saved until you approve it, and most changes have Undo.
- Use it in the HA sidebar (with an Anthropic API key) or from claude.ai / Claude Desktop with your Claude subscription (MCP).

## Screenshots

**Ask about your home: Claude reads what it needs and answers.**
![answer](screenshots/01_answer.png)

**Changes wait in the sidebar: what changes and the YAML diff. Apply or Reject.**
![changes sidebar](screenshots/02_changes_sidebar.png)

**Model and effort per chat.**
![chat menu](screenshots/03_chat_menu.png)

**On the phone: chips in the chat, changes in a bottom sheet.**

<img src="screenshots/04_mobile_chat.png" width="300" alt="chat with change chips on a phone"> <img src="screenshots/05_mobile_changes.png" width="300" alt="changes bottom sheet on a phone">

## Comparison: HA API, HA MCP, Claude Chat & Extended MCP

How this compares to Home Assistant's own interfaces: HA's **built-in MCP server** (since 2026.12 with the *Assist* and *Home Assistant* APIs) and the **HA API** (the REST / WebSocket API the HA frontend and apps use):

| | HA MCP<br><sub>built-in, 2026.12</sub> | HA API<br><sub>REST / WebSocket</sub> | **Claude Chat &<br>Extended MCP** |
|---|:-:|:-:|:-:|
| **Basics: all three** | | | |
| Control devices, call any action | ✅ | ✅ | ✅ |
| States, history, logs, automation traces | ✅ | ✅ | ✅ |
| Entity / device / area / floor / label registry | ✅ | ✅ | ✅ |
| Reload integrations | ✅ | ✅ | ✅ |
| Repairs | 🟡 read, fix | ✅ | 🟡 read, ignore |
| **Claude changes your configuration** | | | |
| Usable from Claude (chat panel, claude.ai, Desktop) | ✅ | ❌ | ✅ |
| Write automations, scripts, scenes | ❌ read only | ✅ | ✅ |
| Create & edit dashboards | ❌ | ✅ | ✅ |
| Helpers (toggles, numbers, timers, schedules, zones, persons …) | ❌ | ✅ | ✅ |
| Disable / enable integrations | ❌ | ✅ | ✅ |
| Install apps (add-ons), add app repositories | ❌ list only | ✅ | ✅ |
| HACS: add repositories, download | ❌ | ✅ | ✅ |
| Lovelace resources | ❌ | ✅ | ✅ |
| `www` files | ❌ | ❌ | ✅ |
| **Safety: only here** | | | |
| Every change shown as a diff before it's saved | ❌ | ❌ | ✅ |
| You approve, Claude can't change things on its own | ❌ | ❌ | ✅ |
| Undo | ❌ | ❌ | ✅ |
| Change history per chat | ❌ | ❌ | ✅ |
| **Already in HA MCP: select both APIs** | | | |
| Add integrations & config-flow helpers (template, group …) | ✅ | ✅ | ➕ via HA MCP |
| Blueprints, energy settings, core config | ✅ | ✅ | ➕ via HA MCP |

In short: HA's MCP lets Claude use your home and edit the registry. The HA API can do almost everything, but it's for programs, not for an assistant. This integration lets Claude **change your configuration**, always with a review step. You can select HA's APIs and this one together in the **Model Context Protocol Server** integration; changes through HA's own MCP tools apply immediately, without the review step.

**Setup:**

1. Claude Chat & Extended MCP → **Configure** → turn on **Offer the tools over MCP**.
2. In Home Assistant's **Model Context Protocol Server** integration, select **Claude Chat (full access)** (or "All LLM APIs").
3. In claude.ai or Claude Desktop, add (or reuse) the Home Assistant connector at `https://<your-home-assistant>/api/mcp` and log in with an admin account. The URL must be reachable from the internet, e.g. via Home Assistant Cloud.

When HA's *Home Assistant* API is served too, this API leaves out its own error-log, trace and service-list tools, so Claude doesn't see them twice. Changes made over MCP are only staged; you approve them in the panel's Changes sidebar (MCP changes appear in a chat per day, named after what you're working on or the first change). The option **Let MCP clients apply changes themselves** is off by default, because content Claude reads (files, logs, entity names) could try to talk it into applying something.

## Installation

1. HACS → Integrations → ⋮ → Custom repositories → add this repo as "Integration".
2. Install **Claude Chat & Extended MCP** and restart Home Assistant.
3. Settings → Devices & Services → **Add Integration** → "Claude Chat & Extended MCP".
4. Paste an Anthropic API key from [console.anthropic.com](https://console.anthropic.com). It's optional if you only use MCP; the panel is then for approving changes.

## What Claude can do

| Area | Read | Propose (needs your approval) |
|---|---|---|
| Entities & devices | details, state history, orphans | rename, area, labels, disable/hide, Assist exposure; remove stale entities |
| Areas, floors, labels | list | create, update, delete |
| Dashboards | list, config, single views | create (with views), edit (shown as a diff), rename / icon / sidebar, delete |
| Automations | list, config, traces | create, update, delete |
| Scripts & scenes | config | create, update, delete |
| Helpers (incl. zones, persons) | config | create, update, delete |
| Services | list | call a service |
| Integrations | config entries | reload, disable, enable |
| Troubleshooting | error log, repairs | ignore a repair |
| HA's own read tools (HA 2026.12+) | system log, traces, long-term statistics, templates, action search, blueprints, energy settings, core config, system health | — |
| `www` files, Lovelace resources | list, read | write a file, add a resource |
| Apps (formerly add-ons; HA OS / Supervised only) | installed apps, store, repositories | add a repository, install; start, stop, restart, update, uninstall |
| HACS (when installed) | repositories | add a custom repository, download (integrations need a restart afterwards) |

Try: *"Why didn't my bathroom-light automation fire last night?"*, *"Add a card with the living-room temperature to my test dashboard"*, *"Create an automation that notifies me when the front door opens."*

## Limitations

- YAML-mode dashboards are read-only. New dashboards need a `url_path` with a hyphen (HA rule).
- Automations, scripts and scenes are written to `automations.yaml` / `scripts.yaml` / `scenes.yaml`, which need the default `!include` lines in `configuration.yaml`.
- Apps and HACS repositories are third-party code with full access to your system; only approve ones you asked for. HACS has no official API: the tools use the same websocket commands as the HACS panel and report a clear error if a HACS update changes them.
- Helpers created through a config flow (template, group, utility meter, …), new integrations, blueprints and energy settings aren't duplicated here: over MCP, select HA's built-in *Home Assistant* API alongside this one. The panel chat can read them (on HA 2026.12+ it uses HA's built-in read-only tools — never HA's write tools, so every change still goes through your approval), but not change them.

## Privacy

Prompts and tool results go to Anthropic's API (over MCP: to your MCP client). Claude only sees what its tools fetch. Chats are stored locally in `.storage/claude_chat.sessions`.

## Costs

The panel is billed per use on your API key; each chat shows its approximate cost. Prompt caching and shortened old tool results keep it down. Over MCP, usage counts against your Claude subscription.

## Development

```bash
make setup   # .venv with HA core + test deps
make test    # pytest with a mocked Anthropic API
make lint    # ruff
make ha-up   # local HA in Docker at http://localhost:8123
```

See [dev/README.md](dev/README.md) for the dev container.

## License

See [LICENSE](LICENSE).

*Unofficial community integration, not affiliated with or endorsed by Anthropic. "Claude" is a trademark of Anthropic, used to name the supported model.*
