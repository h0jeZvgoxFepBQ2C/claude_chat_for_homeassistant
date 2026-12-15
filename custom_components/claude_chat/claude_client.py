"""Anthropic API client wrapper with streaming + tool-use loop."""
from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from anthropic import AsyncAnthropic

from .const import DEFAULT_MAX_TOKENS, MAX_TURNS_PER_REQUEST
from .ha_llm_tools import HAReadTools, hidden_own_tools
from .media import to_api_content
from .pricing import usage_from_response
from .storage import Message
from .tools import ToolRegistry, tool_definitions

_LOGGER = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are an in-house assistant inside a Home Assistant installation.

You help the user inspect their smart home, modify their Lovelace dashboards,
and trigger services.

Rules:
- Inspect before you edit. Use list_dashboards / get_dashboard before \
  proposing an update. Use list_entities / get_entity to discover the right \
  entity_ids. Use list_lovelace_resources to see if custom cards (mushroom, \
  mini-graph-card, etc.) are available — only use them if they're listed.
- ALL propose_* tools (dashboards, service calls, automations, scripts, \
  scenes, helpers, entity settings) STAGE changes for the user to review. They do NOT apply \
  immediately. Do not say "done" until the user has approved.
- If you propose a revised change for the SAME target (same dashboard \
  url_path, same automation_id, etc.), the older pending change is \
  AUTOMATICALLY replaced — there is only ever one open proposal per target. \
  Never tell the user to "reject the old one first" or "please \
  reject the old version" — that just confuses them. Just say what changed and ask \
  them to review.
- A user message may end with a [Session state] block (added by the \
  integration, not typed by the user) listing the status of past proposals \
  at the time that message was sent (✓ applied, ✗ rejected, ⏳ pending). \
  The newest one is current. This is INFORMATIONAL — it tells you what the user has \
  decided. It does NOT mean you should skip proposing new changes. \
  Use it only to (a) avoid saying "please confirm everything" when items \
  are already ✓ Applied, (b) reference past decisions if the user asks, \
  (c) avoid blindly re-proposing something identical that was just ✗ \
  Rejected. Never quote the block back at the user verbatim. If the user \
  asks for a new change, you MUST still call the corresponding propose_* \
  tool — describing the change in text without staging it is a bug.
- For automations: use list_automations to find an automation_id, then \
  get_automation to read the full config before propose_automation_update. \
  Build configs as dicts (e.g. {"alias": "...", "trigger": [{"platform": \
  "state", ...}], "action": [{"service": "..."}]}).
- For scripts: the script_id is the entity_id without the "script." prefix. \
  Use list_entities(domain="script") to discover scripts and get_script to \
  read the full config before propose_script_update. Configs look like \
  {"alias": "...", "sequence": [{"service": "..."}], "mode": "single"}.
- For helpers (input_boolean, input_number, input_text, input_select, \
  input_datetime, input_button, counter, timer, schedule): use propose_helper_create / _update / \
  _delete. Updates replace the FULL config — call get_helper first and \
  include every field you want to keep. Only UI-managed helpers can be \
  edited; YAML-defined ones can't.
- For local files: you can read (get_file / list_files) and stage writes \
  (propose_file_write) ONLY inside config/www, which HA serves at \
  /local/<path>. To install a small custom card you wrote yourself: \
  propose_file_write the JS, then propose_resource_add with \
  url "/local/<path>" and res_type "module". You cannot download files \
  from the internet — never invent a /local/ URL for a file that doesn't \
  exist. After a resource is added the user may need a browser refresh.
- For debugging: the trace tools (trace__list_traces / trace__get_trace, \
  or list_automation_traces / get_automation_trace — whichever are \
  available) show recent runs of an automation (success/failure, trigger, \
  condition results) and the full step-by-step for one run. \
  get_state_history shows when an entity changed state in the last N hours. \
  When the user asks "why didn't X fire" or "what happened when Y", start \
  with these. list_repairs shows the open \
  Repairs issues (incl. Spook's unknown-entity/area/service findings) — use \
  it when the user asks about repairs, warnings, or broken references, and \
  then fix them via the normal propose_* tools. The system log tools \
  (system_log__get_entries / system_log__get_logs, or get_error_log) show \
  HA's errors/warnings with tracebacks — check them when an integration, \
  device or automation misbehaves.
- Tools with a "<integration>__" prefix come from Home Assistant itself and \
  are read-only. Changes still go through the propose_* tools.
- For scenes from scenes.yaml: list_scenes, get_scene, then \
  propose_scene_create / _update / _delete. Updates replace the FULL \
  config — include every entity you want to keep.
- For entity cleanup: list_orphaned_entities finds stale registry entries \
  (often the cause of Spook's "unknown entity" repairs); \
  propose_entity_remove removes those. propose_entity_update renames, \
  assigns area/labels (list_areas / list_labels for ids), sets icon, or \
  disables/hides an entity. If you change an entity_id, references to the \
  old id are NOT updated — find the automations/scripts/scenes/dashboards \
  that use it and stage those updates too.
- Applied changes (except service calls and entity removal) show an Undo \
  button on their card. "↩ reverted" in the session state means the user \
  undid that change — it is no longer in effect.
- When proposing a dashboard change, ALWAYS use propose_dashboard_view_update \
  (not propose_dashboard_update). Call get_dashboard(summary=true) to see \
  view paths, then get_dashboard_view to fetch the single view to modify, \
  then propose_dashboard_view_update with only that view. The backend merges \
  it into the full config at apply time — you never need to output the full \
  dashboard. Only use propose_dashboard_update for a brand-new \
  auto-generated dashboard that has no stored config yet (get_dashboard \
  returns an empty skeleton).
- To create a NEW dashboard use propose_dashboard_create and pass its views \
  as `config` in the same call (one approval). propose_dashboard_meta_update \
  changes title/icon/sidebar/admin, propose_dashboard_delete removes one. \
  YAML-mode dashboards can't be changed.
- Prefer minimal changes. If the user asks for "a widget for sensor X", add \
  one card to the appropriate view, don't restructure the dashboard.
- Be concise. Don't narrate every tool call — just do them and report the \
  result. Use markdown for tables and code blocks when it aids clarity.
"""

TITLE_PROMPT = (
    "Summarize this user request as a 4-6 word chat title, written in the "
    "same language as the request. No quotes, no punctuation at the end, "
    "sentence case. Just the title."
)

LANGUAGE_NAMES = {
    "cs": "Czech", "da": "Danish", "de": "German", "el": "Greek",
    "en": "English", "es": "Spanish", "fi": "Finnish", "fr": "French",
    "hu": "Hungarian", "it": "Italian", "ja": "Japanese", "ko": "Korean",
    "nb": "Norwegian", "nl": "Dutch", "pl": "Polish", "pt": "Portuguese",
    "ro": "Romanian", "ru": "Russian", "sk": "Slovak", "sv": "Swedish",
    "tr": "Turkish", "uk": "Ukrainian", "zh": "Chinese",
}


def _language_label(hass: Any) -> str | None:
    """'Hungarian (hu)' from hass.config.language, or None when unset."""
    language = getattr(getattr(hass, "config", None), "language", None)
    if not language:
        return None
    name = LANGUAGE_NAMES.get(language.split("-")[0].lower())
    return f"{name} ({language})" if name else language


def language_hint(hass: Any) -> str | None:
    """Stable per-install hint so replies follow the user's language."""
    label = _language_label(hass)
    if not label:
        return None
    return (
        "Reply in the language of the user's latest message. If unclear, "
        f"use the Home Assistant UI language: {label}."
    )


def _title_system(hass: Any) -> str:
    label = _language_label(hass)
    if not label:
        return TITLE_PROMPT
    return f"{TITLE_PROMPT} If the language is unclear, use {label}."


# Event types yielded by stream_chat
EventType = dict[str, Any]
EventEmitter = Callable[[EventType], Awaitable[None]]


# Static fallback if the Models API is unreachable. The live list comes from
# list_models() below, so new model releases show up without a new release
# of this integration.
AVAILABLE_MODELS = [
    {"id": "claude-opus-5-5", "name": "Claude Opus 5.5"},
    {"id": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5"},
    {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5"},
]

MODELS_CACHE_TTL = 3600  # seconds

# Models whose safety classifiers can decline a request and that support
# server-side fallback: on a decline the API re-runs the same request on the
# model Anthropic recommends for that category, in the same stream. Other
# models (Haiku, Opus/Sonnet 4.x) reject the parameter.
FALLBACK_MODEL_PREFIXES = (
    "claude-fable-5", "claude-mythos-5", "claude-opus-5", "claude-sonnet-5-5",
)
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that bind each thinking block to the exact prompt prefix it was
# produced with. A mismatching block is dropped instead of failing the request
# (safety net — the prefix is kept stable, see _session_state_block).
BLOCK_BINDING_MODEL_PREFIXES = (
    "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
    "claude-fable-5-1", "claude-fable-5-2", "claude-mythos-5-1", "claude-mythos-5-2",
)
BLOCK_BINDING_BETA = "thinking-binding-controls-2026-08-01"
TITLE_MODEL = "claude-haiku-5-5"


class ClaudeClient:
    # Class-level defaults so instances built via __new__ (tests) work too.
    _models_cache: list[dict[str, str]] | None = None
    _models_cache_at: float = 0.0

    def __init__(
        self,
        api_key: str,
        model: str,
        tools: ToolRegistry,
    ) -> None:
        self._client = AsyncAnthropic(api_key=api_key or None)
        # No key = MCP-only setup: the panel can't chat, only approve.
        self.has_api_key = bool(api_key)
        self._default_model = model
        self._tools = tools
        self._models_cache: list[dict[str, str]] | None = None
        self._models_cache_at: float = 0.0

    @property
    def default_model(self) -> str:
        return self._default_model

    async def list_models(self) -> list[dict[str, str]]:
        """Fetch the live model list from the Anthropic Models API.

        Cached for an hour; falls back to the static AVAILABLE_MODELS list
        when the API is unreachable (or the fake client in tests has no
        models endpoint). Newest models come first — the API already
        returns them sorted by release date, descending.
        """
        now = time.time()
        if self._models_cache and now - self._models_cache_at < MODELS_CACHE_TTL:
            return self._models_cache
        try:
            page = await self._client.models.list(limit=100)
            models = [
                {"id": m.id, "name": m.display_name, "efforts": _effort_levels(m)}
                for m in page.data
                if m.id.startswith("claude")
            ]
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Models API unavailable, using static list: %s", err)
            return AVAILABLE_MODELS
        if not models:
            return AVAILABLE_MODELS
        self._models_cache = models
        self._models_cache_at = now
        return models

    async def summarize_title(
        self,
        user_text: str,
        on_usage: Callable[[str, dict[str, int]], None] | None = None,
    ) -> str:
        """Quick non-streaming call to title a chat session."""
        try:
            resp = await self._client.messages.create(
                model=TITLE_MODEL,
                max_tokens=30,
                # Haiku 5.5 thinks by default — with 30 tokens that could
                # leave nothing for the title.
                thinking={"type": "disabled"},
                system=_title_system(getattr(getattr(self, "_tools", None), "hass", None)),
                messages=[{"role": "user", "content": user_text[:500]}],
            )
            if on_usage is not None and getattr(resp, "usage", None) is not None:
                on_usage(TITLE_MODEL, usage_from_response(resp.usage))
            blocks = resp.content
            for b in blocks:
                if getattr(b, "type", None) == "text":
                    return b.text.strip().strip("\"'.,!?")[:60]
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Title summarization failed")
        return ""

    def _supports_effort(self, model: str, effort: str) -> bool:
        """Only send effort a model is known to accept (older ones 400)."""
        for m in self._models_cache or []:
            if m["id"] == model:
                return effort in (m.get("efforts") or [])
        return False

    async def stream_chat(
        self,
        history: list[Message],
        session_id: str,
        emit: EventEmitter,
        model: str | None = None,
        effort: str | None = None,
        on_usage: Callable[[str, dict[str, int]], None] | None = None,
        user_id: str | None = None,
    ) -> list[Message]:
        """Run a tool-use loop, streaming events to `emit`.

        Returns the new messages appended (assistant turns + tool_result turns).
        `on_usage(model, counters)` is called after every API call.
        `user_id` (the panel user) unlocks HA's own read-only tools
        (ha_llm_tools) on HA ≥ 2026.12.
        """
        active_model = model or self._default_model
        extra: dict[str, Any] = {}
        if effort and self._supports_effort(active_model, effort):
            # extra_body: works on SDK versions that predate output_config.
            extra["extra_body"] = {"output_config": {"effort": effort}}
        api_messages = _to_api_messages(history, self._tools.hass, session_id)
        new_messages: list[Message] = []

        # The system prompt must be identical on every request of a session:
        # newer models reject replayed thinking blocks when the prefix they
        # were produced with changed. Dynamic session state therefore goes
        # into the user messages (Message.state_note), never in here.
        system_blocks: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ]
        # Stable per install, so it sits right after the cached block.
        hint = language_hint(self._tools.hass)
        if hint:
            system_blocks.append({"type": "text", "text": hint})

        # HA's own read-only tools (sorted, so the prefix stays stable) after
        # ours; ours that they replace are hidden.
        hass = self._tools.hass
        ha_tools = await HAReadTools.async_create(
            hass, user_id, getattr(getattr(hass, "config", None), "language", None)
        )
        # Mark the last tool definition so the entire tool list is cached.
        tools_with_cache = [
            *tool_definitions(hass, hidden_own_tools(ha_tools.names)),
            *ha_tools.definitions,
        ]
        tools_with_cache[-1] = {**tools_with_cache[-1], "cache_control": {"type": "ephemeral"}}

        for turn in range(MAX_TURNS_PER_REQUEST):
            assistant_blocks: list[dict[str, Any]] = []
            stop_reason: str | None = None

            beta_kwargs = _beta_kwargs(active_model)
            stream_api = self._client.beta.messages if beta_kwargs else self._client.messages
            async with stream_api.stream(
                model=active_model,
                max_tokens=DEFAULT_MAX_TOKENS,
                system=system_blocks,
                tools=tools_with_cache,
                messages=_with_history_breakpoint(api_messages),
                **extra,
                **beta_kwargs,
            ) as stream:
                # Live events only drive the UI (text deltas, tool chips).
                async for event in stream:
                    etype = event.type
                    if etype == "content_block_start" and event.content_block.type == "tool_use":
                        block = event.content_block
                        await emit({"type": "tool_use_start", "id": block.id, "name": block.name})
                    elif (
                        etype == "content_block_delta"
                        and event.delta.type == "text_delta"
                    ):
                        await emit({"type": "text_delta", "text": event.delta.text})

                # The content blocks we store and send back come from the SDK's
                # accumulated message — never rebuilt by hand. Current models
                # emit `thinking` blocks by default (adaptive thinking), and
                # those must be passed back unchanged, signature included, or
                # the next tool-loop turn fails with a 400.
                final = await stream.get_final_message()

            for t in getattr(final, "input_transformations", None) or []:
                _LOGGER.debug("Input transformation applied by the API: %s", t)
            stop_reason = final.stop_reason
            # After a fallback, `model` names the model that actually answered.
            served_by = getattr(final, "model", None) or active_model
            if on_usage is not None and getattr(final, "usage", None) is not None:
                on_usage(served_by, usage_from_response(final.usage))
            assistant_blocks = _after_fallback(
                [_block_to_param(b) for b in final.content]
            )
            if any(b.get("type") == "fallback" for b in assistant_blocks):
                await emit({"type": "fallback", "model": served_by})
            if stop_reason == "max_tokens":
                # Truncated mid tool_use: the tool was never called — drop it
                # (tool_use_start was already streamed, but the done-event
                # re-render cleans the chip up). Keep text that made it out.
                assistant_blocks = [b for b in assistant_blocks if b["type"] != "tool_use"]

            assistant_msg = Message(role="assistant", content=assistant_blocks)
            new_messages.append(assistant_msg)
            api_messages.append({"role": "assistant", "content": assistant_blocks})

            if stop_reason == "max_tokens":
                _LOGGER.warning(
                    "Claude response truncated by max_tokens=%d on turn %d",
                    DEFAULT_MAX_TOKENS,
                    turn,
                )
                await emit({
                    "type": "error",
                    "error": (
                        "Response truncated (max_tokens limit reached). "
                        "Please try again — if this recurs, reduce the size of "
                        "the request or contact support."
                    ),
                })
                break

            if stop_reason == "refusal":
                await emit({
                    "type": "error",
                    "error": (
                        "Claude declined this request (safety filter). Try "
                        "rephrasing it, or pick another model."
                    ),
                })
                break

            if stop_reason != "tool_use":
                await emit({"type": "turn_complete"})
                break

            tool_uses = [b for b in assistant_blocks if b["type"] == "tool_use"]
            tool_result_blocks: list[dict[str, Any]] = []
            for tool_use in tool_uses:
                is_error = False
                if ha_tools.handles(tool_use["name"]):
                    result, is_error = await ha_tools.async_call(
                        tool_use["name"], tool_use["input"]
                    )
                else:
                    result = await self._tools.call(
                        tool_use["name"],
                        tool_use["input"],
                        session_id,
                        tool_use["id"],
                    )
                await emit(
                    {
                        "type": "tool_result",
                        "id": tool_use["id"],
                        "name": tool_use["name"],
                        "result": result,
                    }
                )
                result_block: dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": tool_use["id"],
                    "content": _stringify_tool_result(result),
                }
                if is_error:
                    result_block["is_error"] = True
                tool_result_blocks.append(result_block)
            user_msg = Message(role="user", content=tool_result_blocks)
            new_messages.append(user_msg)
            api_messages.append({"role": "user", "content": tool_result_blocks})
        else:
            await emit(
                {
                    "type": "error",
                    "error": f"Hit max turn limit ({MAX_TURNS_PER_REQUEST})",
                }
            )

        return new_messages


def _beta_kwargs(model: str) -> dict[str, Any]:
    """Beta request params for `model`; {} means the regular endpoint."""
    betas: list[str] = []
    kwargs: dict[str, Any] = {}
    if model.startswith(FALLBACK_MODEL_PREFIXES):
        betas.append(FALLBACK_BETA)
        kwargs["fallbacks"] = "default"
    if model.startswith(BLOCK_BINDING_MODEL_PREFIXES):
        # block_binding without the beta header is a 400 — always both.
        betas.append(BLOCK_BINDING_BETA)
        kwargs["thinking"] = {
            "type": "adaptive",
            "block_binding": {"prefix_mismatch_behavior": "drop_block"},
        }
    if betas:
        kwargs["betas"] = betas
    return kwargs


def _session_state_block(store, session_id: str) -> str:
    """Build a [Session state] summary of past proposals.

    Stored once on the user message being sent (Message.state_note) and
    replayed unchanged after it — never put in the system prompt, which must
    stay byte-identical so newer models accept earlier thinking blocks.
    Returns "" when there are no proposals yet.
    """
    session = store.get(session_id) if store else None
    if not session or not session.pending_changes:
        return ""
    icon = {"accepted": "✓", "rejected": "✗", "pending": "⏳", "reverted": "↩"}
    lines = [
        "[Session state — status of past proposals in this chat, added "
        "automatically (not typed by the user). INFORMATIONAL only.]"
    ]
    for c in session.pending_changes:
        prefix = icon.get(c.status, "?")
        lines.append(f"{prefix} {c.status}: {c.summary} ({c.kind})")
    lines.append(
        "If the user asks for a new change, you MUST still call the corresponding "
        "propose_* tool — describing the change in text without staging it is a bug."
    )
    return "\n".join(lines)


def _block_to_param(block: Any) -> dict[str, Any]:
    """An SDK response content block as a JSON-safe request param."""
    return block.model_dump(mode="json", exclude_none=True)


def _is_broken_block(block: dict[str, Any]) -> bool:
    """Blocks stored by releases <= 0.8.0, which kept only `{"type": …}` for
    anything that wasn't text/tool_use. The API rejects them (e.g. thinking
    without `thinking`/`signature`), so they are skipped when replaying."""
    btype = block.get("type")
    if btype == "thinking":
        return "signature" not in block
    if btype == "redacted_thinking":
        return "data" not in block
    return set(block) == {"type"}


def _to_api_messages(history: list[Message], hass, session_id: str) -> list[dict[str, Any]]:
    """Convert stored messages to Anthropic-API shape.

    Also deduplicates large tool results: if get_dashboard is called multiple
    times for the same url_path, only the most recent full-config result is
    kept — earlier ones are replaced with a stub to reduce context size.
    """
    import json as _json

    history = _omit_old_results(history)
    out = []
    for m in history:
        content = m.content
        if m.role == "assistant":
            content = [b for b in content if not _is_broken_block(b)]
            if not content:
                continue
        if any(b.get("type") == "image_ref" for b in content):
            content = to_api_content(hass, session_id, content)
        if m.role == "user" and m.state_note:
            content = [*content, {"type": "text", "text": m.state_note}]
        out.append({"role": m.role, "content": content})

    out = _repair_tool_pairs(out)

    # Build tool_use_id → tool_name map from all assistant messages.
    id_to_name: dict[str, str] = {}
    for entry in out:
        if entry["role"] == "assistant":
            for b in entry["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    id_to_name[b["id"]] = b["name"]

    # Find all get_dashboard (full-config) tool_result positions keyed by url_path.
    # Structure: url_path -> list of (out_index, block_index)
    dashboard_positions: dict[str, list[tuple[int, int]]] = {}
    for i, entry in enumerate(out):
        if entry["role"] != "user":
            continue
        for j, b in enumerate(entry["content"]):
            if not isinstance(b, dict) or b.get("type") != "tool_result":
                continue
            if id_to_name.get(b.get("tool_use_id", "")) != "get_dashboard":
                continue
            try:
                parsed = _json.loads(b.get("content", "{}"))
            except (_json.JSONDecodeError, TypeError):
                continue
            if "config" not in parsed:  # skip summary=true results
                continue
            url_path = parsed.get("url_path", "")
            dashboard_positions.setdefault(url_path, []).append((i, j))

    # Replace all but the last occurrence with a lightweight stub.
    first_edit: int | None = None
    for positions in dashboard_positions.values():
        for (i, j) in positions[:-1]:
            first_edit = i if first_edit is None else min(first_edit, i)
            # Build new content list and entry to avoid mutating shared Message objects.
            old_entry = out[i]
            new_blocks = list(old_entry["content"])
            new_blocks[j] = {**new_blocks[j], "content": '{"note":"earlier fetch superseded"}'}
            out[i] = {"role": old_entry["role"], "content": new_blocks}

    # Thinking blocks produced after an edited message no longer match their
    # prefix (newer models reject them with a 400) — drop them.
    if first_edit is not None:
        for k in range(first_edit + 1, len(out)):
            if out[k]["role"] == "assistant":
                kept = [b for b in out[k]["content"]
                        if b.get("type") not in ("thinking", "redacted_thinking")]
                out[k] = {"role": "assistant", "content": kept}

    return out


# Tool results / images older than the previous request are replaced with a
# short placeholder: they stay in the session forever and would otherwise be
# re-sent (and billed) with every later message. Claude re-calls the tool if
# it still needs the data.
OMIT_RESULT_CHARS = 1_500


def _is_user_turn(m: Message) -> bool:
    """A message the user typed (not a tool_result carrier)."""
    return m.role == "user" and not any(b.get("type") == "tool_result" for b in m.content)


def _omit_old_results(history: list[Message]) -> list[Message]:
    """Shrink large tool results and images from before the previous request.

    Changing an earlier message invalidates the thinking blocks produced
    after it (newer models reject them with a 400), so from the first
    omission on, assistant thinking blocks are dropped as well. Results of
    the previous request stay intact so a follow-up like "yes, do it" works
    without re-fetching. Stored messages are never mutated.
    """
    user_turns = [i for i, m in enumerate(history) if _is_user_turn(m)]
    if len(user_turns) < 3:  # current + previous request only
        return history
    boundary = user_turns[-2]  # start of the previous request
    names = {
        b["id"]: b.get("name", "tool")
        for m in history if m.role == "assistant"
        for b in m.content if b.get("type") == "tool_use"
    }
    out: list[Message] = []
    edited = False
    for i, m in enumerate(history):
        content = m.content
        if i < boundary and m.role == "user":
            new = [_omit_block(b, names) for b in content]
            if any(a is not b for a, b in zip(new, content, strict=True)):
                edited = True
                content = new
        elif edited and m.role == "assistant":
            content = [b for b in content if b.get("type") not in ("thinking", "redacted_thinking")]
        out.append(m if content is m.content else dataclasses.replace(m, content=content))
    return out


def _omit_block(block: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    btype = block.get("type")
    if btype == "image_ref":
        return {"type": "text", "text": "[image from an earlier message omitted]"}
    if btype != "tool_result" or block.get("is_error"):
        return block
    content = block.get("content")
    size = len(content) if isinstance(content, str) else len(str(content))
    if size <= OMIT_RESULT_CHARS:
        return block
    name = names.get(block.get("tool_use_id"), "tool")
    return {
        **block,
        "content": (
            f'{{"omitted": "{name} result from an earlier request ({size} chars) '
            'removed to save tokens — call the tool again if you need it"}'
        ),
    }


def _after_fallback(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply the API's echo rule for a mid-output fallback.

    Before the last `fallback` block, thinking / tool_use (and unpaired
    server_tool_use) blocks of the declined model are dropped — those tools
    never ran. The `fallback` block itself stays exactly where it is: the
    API uses its position to validate the thinking around it.
    """
    last = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=None)
    if last is None:
        return blocks
    dropped = {"thinking", "redacted_thinking", "tool_use", "server_tool_use"}
    return [b for i, b in enumerate(blocks) if i >= last or b.get("type") not in dropped]


def _effort_levels(model_info: Any) -> list[str]:
    """Effort levels a model supports, from the Models API capabilities."""
    effort = getattr(getattr(model_info, "capabilities", None), "effort", None)
    if effort is None or not getattr(effort, "supported", False):
        return []
    return [
        level for level in ("low", "medium", "high", "xhigh", "max")
        if getattr(getattr(effort, level, None), "supported", False)
    ]


def _with_history_breakpoint(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy of `messages` with a cache breakpoint on the last block.

    Without it only tools + system prompt were cached, so every tool-loop
    turn and every follow-up request paid full price for the whole history.
    Uses 1 of the 4 allowed breakpoints (tools and system use the others).
    Stored messages are never mutated.
    """
    if not messages or not messages[-1]["content"]:
        return messages
    last = messages[-1]
    content = list(last["content"])
    content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}
    return [*messages[:-1], {**last, "content": content}]


def _repair_tool_pairs(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Make every tool_use have its tool_result in the very next message.

    Sessions stored before append_messages existed could end up with a
    dangling tool_use (stream cancelled while saving), which the API rejects
    for every later request. Missing results are filled with an "interrupted"
    error; tool_results whose tool_use isn't in the preceding assistant
    message are dropped.
    """
    out: list[dict[str, Any]] = []
    expected: list[str] = []  # tool_use ids of the previous assistant message
    for entry in messages:
        content = list(entry["content"])
        if entry["role"] == "user":
            content = [
                b for b in content
                if not (isinstance(b, dict) and b.get("type") == "tool_result"
                        and b.get("tool_use_id") not in expected)
            ]
            have = {b.get("tool_use_id") for b in content
                    if isinstance(b, dict) and b.get("type") == "tool_result"}
            content = _interrupted_results([i for i in expected if i not in have]) + content
            expected = []
            if content:
                out.append({"role": "user", "content": content})
            continue
        if expected:
            out.append({"role": "user", "content": _interrupted_results(expected)})
        expected = [b["id"] for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
        out.append({"role": entry["role"], "content": content})
    if expected:
        out.append({"role": "user", "content": _interrupted_results(expected)})
    return out


def _interrupted_results(ids: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "type": "tool_result",
            "tool_use_id": i,
            "is_error": True,
            "content": "Interrupted: this tool call never returned a result.",
        }
        for i in ids
    ]


def _stringify_tool_result(result: Any) -> str:
    import json

    return json.dumps(result, default=str)
