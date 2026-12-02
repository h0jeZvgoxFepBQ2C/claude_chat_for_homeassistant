# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Home Assistant custom integration (`custom_components/claude_chat/`) that adds a sidebar chat panel powered by Anthropic's API. The Python backend exposes scoped HA tools to Claude; a vanilla-JS custom element renders the chat UI and streams responses over HA's websocket. Distributed via HACS — see `manifest.json` for the version.

## Common commands

All driven by the Makefile (creates `.venv` on demand):

```bash
make setup            # create venv + install requirements-test.txt
make test             # run pytest (uses pytest-homeassistant-custom-component + FakeAsyncAnthropic)
make lint             # ruff check custom_components tests
make format           # ruff format custom_components tests

make ha-up            # docker compose up — local HA at http://localhost:8123
make ha-restart       # restart HA after Python integration changes (frontend JS hot-reloads)
make ha-logs          # tail HA container logs
make ha-clean         # wipe dev/config (keeps configuration.yaml) for a fresh slate
```

Run a single test: `.venv/bin/pytest tests/test_tools.py::test_propose_dashboard_supersedes_older -q`

Frontend JS changes: hard-refresh the panel tab (`⌘⇧R`). No bundler. The integration computes a SHA-256 prefix of `claude-chat-panel.js` at setup and appends it as `?v=<hash>` to the panel module URL — when you restart HA the URL changes and browsers/the HA companion WebView fetch the new file even through aggressive caches.

End-to-end screenshots via Playwright: `.venv/bin/python dev/scripts/screenshots.py` (requires `make ha-up` running and the integration configured).

## Architecture

### Boot flow (`__init__.py`)
`async_setup_entry` wires up the four singletons and stores them in `hass.data[DOMAIN]`:
- `SessionStore` — HA `Store` helper persisting `Session`/`Message`/`PendingChange` to `.storage/claude_chat.sessions`.
- `ToolRegistry` — dispatch table for Claude's tool calls; holds a reference to the store so `propose_*` can stage `PendingChange`s.
- `ClaudeClient` — Anthropic SDK wrapper. Built in an executor because the SDK loads SSL certs at construction time (would block the event loop otherwise).
- Built-in panel registered with the cache-busted `module_url`.

Every websocket command is `@websocket_api.require_admin` (the panel is admin-only; without it any logged-in user could call them directly). Websocket commands are global to the HA instance, registered exactly once (guarded by a `_ws_registered` flag) so reloading the entry doesn't re-register and crash.

### Request lifecycle
1. Frontend's `_sendMessage` calls `connection.subscribeMessage` against `claude_chat/send_message`. This is a long-lived subscription, not a one-shot.
2. `ws_send_message` saves the user message, then calls `ClaudeClient.stream_chat`, passing an `emit` callback that forwards each event back to the subscription.
3. `stream_chat` runs the tool-use loop (up to `MAX_TURNS_PER_REQUEST=16`): for each turn it streams the Anthropic API response, emits `text_delta` / `tool_use_start` / `tool_result` events to the frontend, executes any tools, and appends the assistant + tool_result messages to history. Loop exits when `stop_reason != "tool_use"`.
4. After the loop, the first user message in a session triggers a Haiku-powered `summarize_title` to rename the session.
5. A final `done` event ships the fully-refreshed session back so the UI re-renders from authoritative state.

### MCP (claude.ai / Claude Desktop via subscription)
`mcp_api.py` registers all tools (plus MCP-only `list_pending_changes`, `apply_change`, `reject_change`) as an HA LLM API `claude_chat`, only when the `mcp_enabled` option is on. HA's built-in `mcp_server` integration serves selected LLM APIs at `/api/mcp` (admin users only for non-Assist APIs). Our tool schemas are JSON schema already: each property is wrapped in `_JsonSchema` and the API's `custom_serializer` hands it to `to_openapi` unchanged (must return `UNSUPPORTED` for other nodes). MCP calls have no chat session, so proposals go into a per-day session titled `claude.ai · <date>`. `apply_change` is only offered (and only works) with the `mcp_allow_apply` option — off by default, so changes from MCP are approved in the panel, out of reach of prompt injection. Admin-only is enforced by the API itself (`_is_admin`: no tools for non-admin/anonymous contexts, and every call re-checks) — any HA conversation agent can select a registered LLM API, including for voice satellites without a user, so don't rely on mcp_server's own admin check. The API key is optional when MCP is on (`client.has_api_key`; the panel then hides the composer and only approves). Tests call `tool.async_call` directly — `APIInstance.async_call_tool` imports `conversation`, which needs hassil (not in the test env).

### Streams, retry, cost, effort
- A running answer is a `_StreamState` in `websocket_api._streams` (buffered events + subscribers). `send_message` subscribes its caller; `subscribe_stream` lets a reloaded/returning panel re-attach (events replayed, then live). Unsubscribing never cancels the run — only `abort` does. `_serialize_session` exposes `streaming`. The frontend detaches when you open another chat and re-attaches via `_resumeStream`.
- `send_message` with `replace_last: true` = retry (empty text, original resent) or edit (new text, original images kept): `store.truncate_from` drops the last user message and everything after it, plus still-pending changes those turns proposed.
- `stream_chat(on_usage=…)` reports `final.usage` per API call; `store.add_usage` accumulates per model on `Session.usage`; `pricing.py` turns that into `cost_usd` (price table needs updating when models ship — unknown models show no cost).
- Server-side fallback: for `FALLBACK_MODEL_PREFIXES` (Fable 5.x, Mythos 5.x, Opus 5.x, Sonnet 5.5) `stream_chat` uses `client.beta.messages.stream` with `betas=[FALLBACK_BETA], fallbacks="default"`; other models reject the parameter. `_after_fallback` applies the echo rule (drop thinking/tool_use before the last `fallback` block, keep the block in place); `final.model` names the model that answered, and usage is booked on it. The fake client maps `beta.messages` to the same scripted responses.
- Chat titles come from Haiku 5.5 with thinking disabled (30-token budget); their usage counts toward the chat's cost.
- `effort` goes out as `extra_body={"output_config": {"effort": …}}` (works on SDKs predating `output_config`) and only when the Models API capabilities say the model supports that level (`list_models` → `efforts`); older models 400 on it.

### Session-state block (system prompt, per-turn)
`_session_state_block` builds a `[Session state — status of past proposals in this chat]` summary from `session.pending_changes` (✓ accepted / ✗ rejected / ⏳ pending) and appends it to the system prompt on every API call. The prompt explicitly labels it INFORMATIONAL because past iterations of Claude misread it as "everything's handled" and skipped calling `propose_*` for new user requests — a known failure mode. If you're touching the prompt, preserve the explicit rule: *"If the user asks for a new change, you MUST still call the corresponding propose_* tool — describing the change in text without staging it is a bug."*

### Tools (`tools.py`)
- **Read-only**: `list_entities`, `get_entity`, `list_areas`, `list_labels`, `list_scenes`, `get_scene`, `list_orphaned_entities`, `get_error_log`, `list_repairs`, `list_dashboards`, `get_dashboard`, `list_lovelace_resources`, `list_automations`, `get_automation`, `get_script`, `get_helper`, `list_files`, `get_file`, `list_services`, `list_automation_traces`, `get_automation_trace`, `get_state_history`.
- **Staged**: `propose_dashboard_update`, `propose_service_call`, `propose_automation_*`, `propose_script_*`, `propose_scene_*`, `propose_helper_*` (create/update/delete each), `propose_entity_update` / `propose_entity_remove` (entity registry; remove only for entries `_orphan_status` marks removable), `propose_file_write` (config/www only — `_resolve_www_path` rejects anything that escapes it), `propose_resource_add` (Lovelace resource storage collection, storage mode only). Registry tools live in `registry_tools.py` (a mixin on `ToolRegistry`): `list_devices`, `list_floors`, `list_config_entries`, `propose_device_update`, `propose_registry_item` (area/floor/label create/update/delete → kinds `area_create` …), `propose_config_entry_action`, `propose_repair_ignore`. `registry_target_key` there is the supersede key for those kinds. These never mutate HA; they create a `PendingChange` (with `source_tool_use_id` so the frontend can render the card inline next to the tool chip that produced it) and return `awaiting_user_approval`.
- Each `propose_*` runs through `_add_pending_supersede`: any *still-pending* change with the same `_target_key` is dropped before adding the new one. Accepted/rejected changes are kept as history. **`_target_key` (Python) and `targetKeyFor` (frontend JS, ~line 1295) must stay in sync** — they define what counts as "the same target" (same dashboard url_path, same automation_id, same `domain.service` + target dict, etc.).
- `apply_pending_change` runs from `ws_approve_change` only. Automations, scripts and scenes share `_set_yaml_item` (`_YAML_COLLECTIONS` maps domain → file + list/dict shape): it edits the file atomically (tmp + `os.replace`), calls `<domain>.reload`, then *verifies* the item actually loaded — if not, it surfaces the "your `configuration.yaml` is missing `automation: !include automations.yaml`" error. Scripts work the same way against `scripts.yaml` (a dict keyed by script_id, unlike the automations list) with `script: !include scripts.yaml`.
- Helpers (`input_boolean`, `input_number`, `input_text`, `input_select`, `input_datetime`, `input_button`, `counter`, `timer`, `schedule`) are created/updated/deleted through the domains' storage collections — the same path the HA Helpers UI uses, so changes apply live without a reload. The collection instance is a local variable in each component's `async_setup`, so `_helper_collection` recovers it by unwrapping the registered `<domain>/create` websocket handler (`functools.wraps` chain → bound method → `StorageCollectionWebsocket.storage_collection`). Only storage-backed (UI-created) helpers are editable; YAML-defined ones are rejected with a clear error. `zone` and `person` go through the same path; their entity_ids don't match the item id, so `_helper_item` resolves the item via the entity registry's unique_id.

### Undo
`apply_pending_change` stores on `PendingChange.undo` how to revert the change, captured at apply time and item-level (the previous config of that one automation/scene/helper/dashboard/file/entity, not a whole-file snapshot), so undoing doesn't clobber later unrelated edits. `ws_revert_change` → `ToolRegistry.revert_change` → status `reverted`. `undo` is `None` for service calls and entity removal (not revertible); the frontend only shows the Undo button when it's set.

### Thinking blocks
Current models think by default. `stream_chat` emits live deltas for the UI but stores the content blocks from `stream.get_final_message()` — thinking blocks must go back to the API unchanged (signature included). Don't rebuild blocks by hand from stream events. `_is_broken_block` drops the bare `{"type": "thinking"}` blocks that releases ≤ 0.8.0 stored.

### Storage shape
`Message.content` mirrors Anthropic's API content-block shape (`{type: "text"|"tool_use"|"tool_result"|"image"|"image_ref", ...}`). The custom `image_ref` block points at a file under `<config>/claude_chat_media/<session_id>/<uuid>.<ext>`; `media.py::to_api_content` inlines those as base64 `image` blocks just before the API call so disk-stored attachments never bloat the persisted JSON.

`PendingChange.status` is `pending` → `accepted`/`rejected` (set on apply/reject), and `accepted` → `reverted` on Undo; never deleted. Older pending entries for the same target get *removed* by supersede; resolved ones stay so the chat transcript and the system-prompt session-state block remain coherent.

### History hygiene (`claude_client.py`)
- `_repair_tool_pairs` runs on every request: a stored `tool_use` without its `tool_result` gets an "interrupted" error result, orphan `tool_result`s are dropped. Sessions corrupted by a cancelled stream otherwise 400 on every later message. New messages from one stream are persisted with `store.append_messages` in a single synchronous step so a cancel can't split a tool_use from its result.
- `_omit_old_results`: tool results > `OMIT_RESULT_CHARS` and images from before the *previous* request are replaced by a short "call the tool again" placeholder (copies only; storage untouched). Editing an earlier message invalidates the thinking blocks produced after it (newer models 400 on them), so assistant thinking blocks after the first omission are dropped too — keep that coupling if you touch it.
- Read-tool caps in `tools.py` (`ENTITY_LIST_LIMIT`, `HISTORY_LIMIT`, `FILE_CHUNK_CHARS`, `_cap_json`) apply only to read-only views. Never cap config getters (`get_dashboard`, `get_automation`, `get_script`, …): Claude writes changes based on them and a truncated config would lose data.
- Prompt caching uses 3 of 4 breakpoints: last tool definition, static system prompt, and `_with_history_breakpoint` (last block of the last message, added to a copy — never stored).

### Frontend (`frontend/claude-chat-panel.js`, ~2400 lines, single file, no build)
URLs: the chat list at `/claude-chat` and a chat at `/claude-chat/<id>`. Layout depends on HA's `narrow` property (mirrored as host attribute `narrow`): on the desktop the list (320px pane: ☰ fires `hass-toggle-menu`, search, "New chat" FAB) sits next to the chat, no back button, the open chat highlighted (`.session-row.active`); on the phone list and chat are separate pages and the chat has a ← back button. The chat header has a ⋮ menu with model / rename / delete. `_maybeOpenLatest` opens the most recent chat on the list URL — on the desktop always, on the phone only when entering the panel (`_entered`), so after tapping back the list stays. HA passes the URL through the `route` setter → `_applyRoute`; `_navigate` does `pushState` + `location-changed`, so browser back/forward work. `/claude-chat/new` shows an empty chat; the session is only created on the first message (`_createSession` then replaces the URL), so no empty sessions pile up. The model pick is stored in localStorage under `MODEL_STORAGE_KEY`.

Vanilla JS custom element registered as `claude-chat-panel`. Holds session list + active session in instance state; re-renders from `_activeSession.messages` + `_activeSession.pending_changes` on every change. The renderer matches `PendingChange.source_tool_use_id` against assistant `tool_use` blocks so each pending card appears directly under its originating tool call — orphans (no match) fall through to a bottom-of-thread fallback.

Open (pending, non-superseded) changes are also shown in `#pending-tray` above the composer (`_renderPendingTray`): cards with a diff preview, quick apply/reject and "Apply all". Clicking a card (or "Review in side panel" on an inline card) opens the review side panel `#review` (`_openReview` / `_closeReview` / `_renderReview`, state `_reviewId` + `_reviewIndex`, host attribute `data-review`): on the desktop a third column (480px, max 45%) next to the chat — the chat list hides while it's open when the host is narrower than 1220px (container query) — on the phone a full-screen page with a ← back arrow; there `_openReview` pushes a history entry on the same URL (state `claudeChatReview`, no `location-changed`, so HA's router sees no change), the `popstate` listener closes the review on browser/hardware back, and `_renderReview` calls `history.back()` when it closes otherwise (←, Apply/Reject of the last change) so no extra entry is left. The inline card button reads "Review" on the phone, "Review in side panel" on the desktop (`reviewLabel`). It shows kind + title, summary, the full body (`changeBodyHtml`, shared with `_renderPendingChange`) and a sticky footer: Apply / Reject / "Show in chat" (`_jumpToChange`) and a "‹ 1 of 3 ›" pager over `_openPendingChanges()`. After Apply/Reject the session reloads and `_renderReview` shows the change that moved into the same index (closes when none remain). Esc and switching chats close it. Inline cards in the thread cap their body at 200px (`.messages .change-body`, fade via `.clipped` only when it overflows).

Streams: `_sendMessage` holds `_sending` across the `create_session` await so a double Enter can't send twice; `_subscribeStream` keeps exactly one subscription (`_streamToken` — events from older subscriptions are dropped, `_finishStreaming` bumps it).

Markdown is rendered via the bundled `marked.min.js`. Composer drafts are persisted to `localStorage` keyed by session id.

## Testing notes

- `tests/fake_anthropic.py` provides `FakeAsyncAnthropic` — script it with `text_event(...)` and `tool_use_event(...)` builders in the order you expect Claude to respond. Running out of scripted responses raises (so missing scripts surface as test errors, not silent hangs).
- `conftest.py` stubs out `hass_frontend` (the built JS bundle isn't installed in test envs) and provides a `configured_entry` fixture that sets up the integration with the fake API client.
- Tests assert on `fake_anthropic.calls` (kwargs of each `messages.stream` call) when you need to verify what was sent to the API — e.g. that the system prompt contained the right session-state block.

## Dev container caveats

`dev/config/configuration.yaml` enables `trusted_networks` for `0.0.0.0/0` and `allow_bypass_login: true` so you don't see a login screen. **Never copy this file to a real HA instance.** It only listens on localhost.
