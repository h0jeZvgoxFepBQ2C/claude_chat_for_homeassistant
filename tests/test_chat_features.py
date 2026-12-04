"""Cost tracking, effort, retry/edit of the last message, stream re-attach."""
from __future__ import annotations

from custom_components.claude_chat.const import DOMAIN
from custom_components.claude_chat.pricing import cost_usd
from custom_components.claude_chat.websocket_api import _StreamState

from .fake_anthropic import text_event


async def _send(client, sid, **extra):
    await client.send_json_auto_id(
        {"type": "claude_chat/send_message", "session_id": sid, "text": "", **extra}
    )
    ack = await client.receive_json()
    assert ack["success"], ack
    while True:
        ev = (await client.receive_json())["event"]
        if ev["type"] in ("done", "error"):
            return ev


async def _new_session(client):
    await client.send_json_auto_id({"type": "claude_chat/create_session"})
    return (await client.receive_json())["result"]["id"]


def _user_texts(session):
    return [
        b["text"]
        for m in session["messages"] if m["role"] == "user"
        for b in m["content"] if b["type"] == "text"
    ]


async def test_usage_and_cost_tracked_per_chat(hass, hass_ws_client, configured_entry, fake_anthropic):
    fake_anthropic.script(text_event("a"), text_event("b"))
    client = await hass_ws_client(hass)
    sid = await _new_session(client)
    await _send(client, sid, text="one", model="claude-opus-5-5")
    done = await _send(client, sid, text="two", model="claude-opus-5-5")

    usage = done["session"]["usage"]["claude-opus-5-5"]
    assert usage == {"input": 200, "output": 40, "cache_write": 0, "cache_read": 100}
    # 200×4 + 100×0.20 + 40×20 per million
    assert done["session"]["cost_usd"] == round((800 + 20 + 800) / 1e6, 4)

    await client.send_json_auto_id({"type": "claude_chat/list_sessions"})
    listed = (await client.receive_json())["result"]["sessions"]
    assert next(s for s in listed if s["id"] == sid)["cost_usd"] == done["session"]["cost_usd"]


def test_cost_unknown_model_is_none():
    assert cost_usd({"claude-future-9": {"input": 10}}) is None
    assert cost_usd({}) is None
    # dated ids resolve by prefix
    assert cost_usd({"claude-haiku-4-5-20251001": {"input": 1_000_000}}) == 1.0


async def test_effort_sent_only_when_model_supports_it(hass, hass_ws_client, configured_entry, fake_anthropic):
    fake_anthropic.script(text_event("a"), text_event("b"))
    claude = hass.data[DOMAIN]["client"]
    claude._models_cache = [
        {"id": "claude-opus-5-5", "name": "Opus", "efforts": ["low", "medium", "high"]},
        {"id": "claude-haiku-4-5", "name": "Haiku", "efforts": []},
    ]
    client = await hass_ws_client(hass)
    sid = await _new_session(client)
    await _send(client, sid, text="x", model="claude-opus-5-5", effort="low")
    assert fake_anthropic.calls[-1]["extra_body"] == {"output_config": {"effort": "low"}}
    await _send(client, sid, text="y", model="claude-haiku-4-5", effort="low")
    assert "extra_body" not in fake_anthropic.calls[-1]


async def test_retry_and_edit_replace_last_message(hass, hass_ws_client, configured_entry, fake_anthropic):
    fake_anthropic.script(text_event("first"), text_event("again"), text_event("edited"))
    client = await hass_ws_client(hass)
    sid = await _new_session(client)
    await _send(client, sid, text="hello")

    retried = await _send(client, sid, replace_last=True)
    assert _user_texts(retried["session"]) == ["hello"]
    assert [b["text"] for m in retried["session"]["messages"] if m["role"] == "assistant"
            for b in m["content"] if b["type"] == "text"] == ["again"]

    edited = await _send(client, sid, text="hello there", replace_last=True)
    assert _user_texts(edited["session"]) == ["hello there"]
    assert len(edited["session"]["messages"]) == 2


async def test_retry_without_messages_errors(hass, hass_ws_client, configured_entry):
    client = await hass_ws_client(hass)
    sid = await _new_session(client)
    await client.send_json_auto_id(
        {"type": "claude_chat/send_message", "session_id": sid, "text": "", "replace_last": True}
    )
    res = await client.receive_json()
    assert not res["success"] and res["error"]["code"] == "nothing_to_retry"


async def test_subscribe_stream_without_running_stream(hass, hass_ws_client, configured_entry):
    client = await hass_ws_client(hass)
    sid = await _new_session(client)
    await client.send_json_auto_id({"type": "claude_chat/subscribe_stream", "session_id": sid})
    res = await client.receive_json()
    assert res["success"] and res["result"] == {"streaming": False}


class _Conn:
    def __init__(self):
        self.sent = []
        self.subscriptions = {}

    def send_message(self, msg):
        self.sent.append(msg)


def test_stream_state_replays_and_unsubscribes():
    state = _StreamState()
    first = _Conn()
    state.add(first, 1)
    state.emit({"type": "text_delta", "text": "a"})

    late = _Conn()  # e.g. the panel after a reload
    state.add(late, 7, replay=True)
    assert [m["event"]["text"] for m in late.sent] == ["a"]

    first.subscriptions[1]()  # first subscriber leaves; the run continues
    state.emit({"type": "text_delta", "text": "b"})
    assert len(first.sent) == 1
    assert [m["event"]["text"] for m in late.sent] == ["a", "b"]
    assert late.sent[-1]["id"] == 7


async def test_server_side_fallback_only_for_supporting_models(hass, hass_ws_client, configured_entry, fake_anthropic):
    fake_anthropic.script(text_event("a"), text_event("b"))
    client = await hass_ws_client(hass)
    sid = await _new_session(client)
    await _send(client, sid, text="x", model="claude-opus-5-5")
    assert fake_anthropic.calls[-1]["fallbacks"] == "default"
    assert fake_anthropic.calls[-1]["betas"] == [
        "server-side-fallback-2026-07-01", "thinking-binding-controls-2026-08-01",
    ]
    assert fake_anthropic.calls[-1]["thinking"] == {
        "type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"},
    }
    await _send(client, sid, text="y", model="claude-haiku-4-5")
    for key in ("fallbacks", "betas", "thinking"):
        assert key not in fake_anthropic.calls[-1]


async def test_system_prompt_stable_and_state_note_frozen(
    hass, hass_ws_client, configured_entry, fake_anthropic
):
    """Newer models bind thinking blocks to the exact prefix (#9): the system
    prompt never changes within a chat, the proposal status travels as a
    note frozen on the user message it was sent with."""
    from custom_components.claude_chat.claude_client import _to_api_messages
    from custom_components.claude_chat.storage import PendingChange

    fake_anthropic.script(text_event("a"), text_event("b"), text_event("c"))
    client = await hass_ws_client(hass)
    sid = await _new_session(client)
    store = hass.data[DOMAIN]["store"]
    await _send(client, sid, text="one", model="claude-opus-5-5")
    await store.add_pending(
        sid, PendingChange(id="p1", kind="helper_create", summary="add toggle", payload={})
    )
    await _send(client, sid, text="two", model="claude-opus-5-5")
    await store.set_change_status(sid, "p1", "accepted")
    done = await _send(client, sid, text="three", model="claude-opus-5-5")

    calls = fake_anthropic.calls
    assert calls[0]["system"] == calls[1]["system"] == calls[2]["system"]
    assert not any("add toggle" in b["text"] for b in calls[2]["system"])

    session = store.get(sid)
    users = [m for m in session.messages if m.role == "user"]
    assert users[0].state_note is None
    assert "⏳ pending: add toggle" in users[1].state_note
    assert "✓ accepted: add toggle" in users[2].state_note
    assert "MUST still call the corresponding propose_* tool" in users[2].state_note

    api = _to_api_messages(session.messages, hass, sid)
    api_users = [m for m in api if m["role"] == "user"]
    assert api_users[1]["content"][0] == {"type": "text", "text": "two"}
    assert api_users[1]["content"][-1] == {"type": "text", "text": users[1].state_note}
    # The older note is unchanged after the status changed — same bytes as
    # in the request that created it.
    sent_two = [m for m in calls[2]["messages"] if m["role"] == "user"][1]["content"]
    assert sent_two[-1]["text"] == users[1].state_note
    assert "⏳ pending" in sent_two[-1]["text"]

    # The panel renders `content` only; the note is a separate key.
    for m in done["session"]["messages"]:
        assert not any("Session state" in b.get("text", "") for b in m["content"])


def test_after_fallback_drops_declined_thinking_and_tools():
    from custom_components.claude_chat.claude_client import _after_fallback

    blocks = [
        {"type": "thinking", "thinking": "", "signature": "s"},
        {"type": "text", "text": "partial"},
        {"type": "tool_use", "id": "t0", "name": "x", "input": {}},
        {"type": "fallback", "from": {"model": "a"}, "to": {"model": "b"}},
        {"type": "thinking", "thinking": "", "signature": "s2"},
        {"type": "tool_use", "id": "t1", "name": "x", "input": {}},
    ]
    assert [b["type"] for b in _after_fallback(blocks)] == ["text", "fallback", "thinking", "tool_use"]
    plain = [{"type": "text", "text": "x"}]
    assert _after_fallback(plain) is plain


async def test_title_uses_haiku_55_without_thinking_and_counts_cost(hass):
    from types import SimpleNamespace as N

    from custom_components.claude_chat.claude_client import ClaudeClient

    calls = []

    async def create(**kw):
        calls.append(kw)
        return N(
            content=[N(type="text", text="Licht im Wohnzimmer")],
            usage=N(input_tokens=40, output_tokens=6, cache_creation_input_tokens=0, cache_read_input_tokens=0),
        )

    client = ClaudeClient.__new__(ClaudeClient)
    client._client = N(messages=N(create=create))
    seen = []
    title = await client.summarize_title("mach das licht an", on_usage=lambda m, u: seen.append((m, u)))
    assert title == "Licht im Wohnzimmer"
    assert calls[0]["model"] == "claude-haiku-5-5"
    assert calls[0]["thinking"] == {"type": "disabled"}
    assert seen == [("claude-haiku-5-5", {"input": 40, "output": 6, "cache_write": 0, "cache_read": 0})]
