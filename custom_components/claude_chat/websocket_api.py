"""WebSocket API for Claude Chat panel.

Commands:
  claude_chat/list_sessions
  claude_chat/get_session
  claude_chat/create_session
  claude_chat/delete_session
  claude_chat/rename_session
  claude_chat/send_message      (subscription — streams events)
  claude_chat/subscribe_stream  (re-attach to a running stream, e.g. after reload)
  claude_chat/abort             (cancel an in-progress stream)
  claude_chat/approve_change
  claude_chat/reject_change
  claude_chat/revert_change     (undo an applied change)
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .claude_client import ClaudeClient, _session_state_block
from .const import CONF_MCP_ENABLED, DOMAIN
from .media import delete_session_media, save_image
from .pricing import cost_usd
from .storage import Message, SessionStore
from .tools import ToolRegistry, automations_include_configured

_LOGGER = logging.getLogger(__name__)

# One in-flight asyncio.Task per session_id. A new send_message cancels any
# existing task for the same session before starting, preventing interleaved
# message appends when the user stops mid-stream and immediately retries.
_inflight: dict[str, asyncio.Task] = {}


class _StreamState:
    """Events of a running stream + who is listening.

    The stream task outlives any single websocket subscription: a reloaded
    panel re-attaches with subscribe_stream, gets the buffered events
    replayed, then follows live. Dropping a subscriber never cancels the run
    (only claude_chat/abort does).
    """

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.subscribers: dict[tuple[int, int], tuple[Any, int]] = {}

    def add(self, connection: Any, msg_id: int, replay: bool = False) -> None:
        key = (id(connection), msg_id)
        self.subscribers[key] = (connection, msg_id)
        if replay:
            for event in self.events:
                connection.send_message(websocket_api.event_message(msg_id, event))

        @callback
        def unsubscribe() -> None:
            self.subscribers.pop(key, None)

        connection.subscriptions[msg_id] = unsubscribe

    def emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        for connection, msg_id in list(self.subscribers.values()):
            connection.send_message(websocket_api.event_message(msg_id, event))


_streams: dict[str, _StreamState] = {}


async def _cancel_inflight(session_id: str) -> None:
    task = _inflight.pop(session_id, None)
    if task and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


# Every command is admin-only (require_admin): the panel is admin-only, but
# the commands could otherwise be called directly by any logged-in user —
# and they run tools with full access to the configuration.
def async_register_commands(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_list_sessions)
    websocket_api.async_register_command(hass, ws_get_session)
    websocket_api.async_register_command(hass, ws_create_session)
    websocket_api.async_register_command(hass, ws_delete_session)
    websocket_api.async_register_command(hass, ws_rename_session)
    websocket_api.async_register_command(hass, ws_send_message)
    websocket_api.async_register_command(hass, ws_subscribe_stream)
    websocket_api.async_register_command(hass, ws_abort)
    websocket_api.async_register_command(hass, ws_approve_change)
    websocket_api.async_register_command(hass, ws_reject_change)
    websocket_api.async_register_command(hass, ws_revert_change)
    websocket_api.async_register_command(hass, ws_list_models)
    websocket_api.async_register_command(hass, ws_diagnostics)


def _runtime(hass: HomeAssistant) -> dict[str, Any] | None:
    return hass.data.get(DOMAIN)


def _store(hass: HomeAssistant) -> SessionStore:
    return _runtime(hass)["store"]


def _client(hass: HomeAssistant) -> ClaudeClient:
    return _runtime(hass)["client"]


def _tools(hass: HomeAssistant) -> ToolRegistry:
    return _runtime(hass)["tools"]


def _serialize_session(session) -> dict[str, Any]:
    return {
        "id": session.id,
        "title": session.title,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "messages": [asdict(m) for m in session.messages],
        "pending_changes": [asdict(p) for p in session.pending_changes],
        "usage": session.usage,
        "cost_usd": cost_usd(session.usage),
        "streaming": session.id in _streams,
    }


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "claude_chat/list_sessions"})
@websocket_api.async_response
async def ws_list_sessions(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    if not _runtime(hass):
        connection.send_error(msg["id"], "not_configured", "Claude Chat not set up")
        return
    connection.send_result(msg["id"], {"sessions": _store(hass).list_sessions()})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/get_session",
        vol.Required("session_id"): str,
    }
)
@websocket_api.async_response
async def ws_get_session(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    session = _store(hass).get(msg["session_id"])
    if session is None:
        connection.send_error(msg["id"], "not_found", "Session not found")
        return
    connection.send_result(msg["id"], _serialize_session(session))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/create_session",
        vol.Optional("title", default="New chat"): str,
    }
)
@websocket_api.async_response
async def ws_create_session(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    session = await _store(hass).create(title=msg["title"])
    connection.send_result(msg["id"], _serialize_session(session))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/delete_session",
        vol.Required("session_id"): str,
    }
)
@websocket_api.async_response
async def ws_delete_session(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    # A still-running answer would otherwise try to save into the deleted chat.
    await _cancel_inflight(msg["session_id"])
    _streams.pop(msg["session_id"], None)
    await _store(hass).delete(msg["session_id"])
    await hass.async_add_executor_job(delete_session_media, hass, msg["session_id"])
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/rename_session",
        vol.Required("session_id"): str,
        vol.Required("title"): str,
    }
)
@websocket_api.async_response
async def ws_rename_session(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    await _store(hass).rename(msg["session_id"], msg["title"])
    connection.send_result(msg["id"], {"ok": True})


_IMAGE_SCHEMA = vol.Schema(
    {
        vol.Required("data"): str,  # base64 (no data: prefix)
        vol.Required("media_type"): str,  # e.g. image/jpeg
    },
    extra=vol.PREVENT_EXTRA,
)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/send_message",
        vol.Required("session_id"): str,
        vol.Required("text"): str,
        vol.Optional("model"): str,
        vol.Optional("effort"): vol.In(["low", "medium", "high", "xhigh", "max"]),
        vol.Optional("images", default=list): [_IMAGE_SCHEMA],
        # Retry / edit: replace the last user message (and everything after
        # it). Empty text = resend it unchanged; images of the original are
        # kept either way.
        vol.Optional("replace_last", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_send_message(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Stream-style command. Emits events back as `event` results until done."""
    runtime = _runtime(hass)
    if not runtime:
        connection.send_error(msg["id"], "not_configured", "Claude Chat not set up")
        return

    store = runtime["store"]
    client: ClaudeClient = runtime["client"]
    if not client.has_api_key:
        connection.send_error(
            msg["id"], "no_api_key",
            "No Anthropic API key configured — add one in the Claude Chat "
            "integration options to chat here, or use Claude via MCP.",
        )
        return
    session = store.get(msg["session_id"])
    if session is None:
        connection.send_error(msg["id"], "not_found", "Session not found")
        return

    user_text = msg["text"]
    images = msg.get("images") or []
    replace_index: int | None = None
    original_content: list[dict[str, Any]] = []
    if msg["replace_last"]:
        replace_index = next(
            (
                i for i in range(len(session.messages) - 1, -1, -1)
                if session.messages[i].role == "user"
                and not any(b.get("type") == "tool_result" for b in session.messages[i].content)
            ),
            None,
        )
        if replace_index is None:
            connection.send_error(msg["id"], "nothing_to_retry", "No message to retry")
            return
        original_content = session.messages[replace_index].content

    # Save attached images to disk and build image_ref content blocks.
    content_blocks: list[dict[str, Any]] = []
    for img in images:
        try:
            ref = await hass.async_add_executor_job(
                save_image, hass, session.id, img["media_type"], img["data"]
            )
        except ValueError as err:
            connection.send_error(msg["id"], "invalid_image", str(err))
            return
        content_blocks.append(ref)
    if replace_index is not None and not user_text and not content_blocks:
        # Retry: resend the original unchanged.
        content_blocks = list(original_content)
        user_text = next(
            (b["text"] for b in original_content if b.get("type") == "text"), ""
        )
    else:
        if replace_index is not None:  # edit: keep the original's images
            content_blocks = [
                b for b in original_content if b.get("type") == "image_ref"
            ] + content_blocks
        if user_text:
            content_blocks.append({"type": "text", "text": user_text})
    if not content_blocks:
        connection.send_error(msg["id"], "empty_message", "Provide text or an image")
        return

    # Cancel any stream already running for this session so its messages don't
    # interleave with ours in the store.
    await _cancel_inflight(session.id)
    if replace_index is not None:
        await store.truncate_from(session.id, replace_index)
    is_first_user_message = not any(m.role == "user" for m in session.messages)

    # Snapshot of the proposals' status, frozen on this message (see
    # _session_state_block) so earlier requests' prefixes never change.
    user_message = Message(
        role="user",
        content=content_blocks,
        state_note=_session_state_block(store, session.id) or None,
    )
    await store.append_message(session.id, user_message)
    connection.send_result(msg["id"], {"streaming": True})

    state = _StreamState()
    _streams[session.id] = state
    state.add(connection, msg["id"])

    async def emit(event: dict[str, Any]) -> None:
        state.emit(event)

    def on_usage(model: str, usage: dict[str, int]) -> None:
        store.add_usage(session.id, model, usage)

    async def _run() -> None:
        try:
            new_messages = await client.stream_chat(
                history=session.messages,
                session_id=session.id,
                emit=emit,
                model=msg.get("model"),
                effort=msg.get("effort"),
                on_usage=on_usage,
                user_id=connection.user.id if connection.user else None,
            )
            await store.append_messages(session.id, new_messages)

            if is_first_user_message:
                title = await client.summarize_title(user_text, on_usage=on_usage)
                if title:
                    await store.rename(session.id, title)

            refreshed = store.get_or_raise(session.id)
            await emit({"type": "done", "session": _serialize_session(refreshed)})
        except asyncio.CancelledError:
            # Stream was aborted — drop partial messages, don't corrupt store.
            _LOGGER.debug("Stream cancelled for session %s", session.id)
            raise
        except Exception as err:  # noqa: BLE001
            await emit({"type": "error", "error": str(err)})
        finally:
            _inflight.pop(session.id, None)
            if _streams.get(session.id) is state:
                del _streams[session.id]

    task = asyncio.ensure_future(_run())
    _inflight[session.id] = task


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/subscribe_stream",
        vol.Required("session_id"): str,
    }
)
@callback
def ws_subscribe_stream(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Re-attach to a running stream: replays its events, then follows it."""
    state = _streams.get(msg["session_id"])
    connection.send_result(msg["id"], {"streaming": state is not None})
    if state is not None:
        state.add(connection, msg["id"], replay=True)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "claude_chat/list_models"})
@websocket_api.async_response
async def ws_list_models(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    runtime = _runtime(hass)
    if not runtime:
        connection.send_result(msg["id"], {"models": [], "default": None})
        return
    client: ClaudeClient = runtime["client"]
    models = await client.list_models()
    connection.send_result(
        msg["id"], {"models": models, "default": client.default_model}
    )


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "claude_chat/diagnostics"})
@websocket_api.async_response
async def ws_diagnostics(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Front-end uses this to render hint banners (e.g. missing config lines)."""
    automation_supported = await hass.async_add_executor_job(
        automations_include_configured, hass
    )
    runtime = _runtime(hass) or {}
    client = runtime.get("client")
    entry = runtime.get("entry")
    connection.send_result(
        msg["id"],
        {
            "chat_enabled": bool(client and client.has_api_key),
            "mcp_enabled": bool(entry and entry.options.get(CONF_MCP_ENABLED)),
            "automation_create_supported": automation_supported,
            "automation_create_hint": (
                None
                if automation_supported
                else (
                    "Automation creation is disabled because your "
                    "configuration.yaml is missing this line:\n"
                    "    automation: !include automations.yaml\n"
                    "Add it and restart Home Assistant."
                )
            ),
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/abort",
        vol.Required("session_id"): str,
    }
)
@websocket_api.async_response
async def ws_abort(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    await _cancel_inflight(msg["session_id"])
    # Return the current session state so the frontend can re-render cleanly.
    session = _store(hass).get(msg["session_id"])
    result = _serialize_session(session) if session else {}
    connection.send_result(msg["id"], {"ok": True, "session": result})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/approve_change",
        vol.Required("session_id"): str,
        vol.Required("change_id"): str,
    }
)
@websocket_api.async_response
async def ws_approve_change(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    store = _store(hass)
    tools = _tools(hass)
    session = store.get(msg["session_id"])
    if session is None:
        connection.send_error(msg["id"], "not_found", "Session not found")
        return
    change = next(
        (c for c in session.pending_changes if c.id == msg["change_id"]), None
    )
    if change is None:
        connection.send_error(msg["id"], "not_found", "Change not found")
        return
    if change.status != "pending":
        connection.send_error(
            msg["id"], "already_resolved",
            f"This change is already {change.status}",
        )
        return
    result = await tools.apply_pending_change(change)
    if "error" in result:
        connection.send_error(msg["id"], "apply_failed", result["error"])
        return
    await store.set_change_status(msg["session_id"], msg["change_id"], "accepted")
    connection.send_result(msg["id"], {"ok": True, "result": result})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/reject_change",
        vol.Required("session_id"): str,
        vol.Required("change_id"): str,
    }
)
@websocket_api.async_response
async def ws_reject_change(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    await _store(hass).set_change_status(
        msg["session_id"], msg["change_id"], "rejected"
    )
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "claude_chat/revert_change",
        vol.Required("session_id"): str,
        vol.Required("change_id"): str,
    }
)
@websocket_api.async_response
async def ws_revert_change(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    store = _store(hass)
    session = store.get(msg["session_id"])
    change = next(
        (c for c in (session.pending_changes if session else []) if c.id == msg["change_id"]),
        None,
    )
    if change is None:
        connection.send_error(msg["id"], "not_found", "Change not found")
        return
    if change.status != "accepted" or not change.undo:
        connection.send_error(
            msg["id"], "not_revertible", "Only applied, undoable changes can be reverted"
        )
        return
    result = await _tools(hass).revert_change(change)
    if "error" in result:
        connection.send_error(msg["id"], "revert_failed", result["error"])
        return
    await store.set_change_status(msg["session_id"], msg["change_id"], "reverted")
    connection.send_result(msg["id"], {"ok": True})
