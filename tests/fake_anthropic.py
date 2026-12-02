"""Scripted fake of the Anthropic streaming SDK for tests.

Each call to `messages.stream(...)` pops the next scripted response off the
queue. Each response is a list of event objects that mimic what the real SDK
yields. Use the helper builders below to construct them.
"""
from __future__ import annotations

import json
from types import SimpleNamespace as N
from typing import Any


def text_event(text: str, *, stop_reason: str = "end_turn") -> list[Any]:
    """One assistant turn that emits plain text and stops."""
    return [
        N(
            type="content_block_start",
            index=0,
            content_block=N(type="text", id=None, name=None),
        ),
        N(
            type="content_block_delta",
            index=0,
            delta=N(type="text_delta", text=text),
        ),
        N(type="content_block_stop", index=0),
        N(type="message_delta", delta=N(stop_reason=stop_reason)),
        N(type="message_stop"),
    ]


def tool_use_event(
    *,
    tool_id: str,
    name: str,
    input_obj: dict,
    preceding_text: str = "",
) -> list[Any]:
    """An assistant turn that calls one tool and stops with stop_reason=tool_use."""
    events: list[Any] = []
    if preceding_text:
        events += [
            N(
                type="content_block_start",
                index=0,
                content_block=N(type="text", id=None, name=None),
            ),
            N(
                type="content_block_delta",
                index=0,
                delta=N(type="text_delta", text=preceding_text),
            ),
            N(type="content_block_stop", index=0),
        ]
    json_str = json.dumps(input_obj)
    events += [
        N(
            type="content_block_start",
            index=1,
            content_block=N(type="tool_use", id=tool_id, name=name),
        ),
        N(
            type="content_block_delta",
            index=1,
            delta=N(type="input_json_delta", partial_json=json_str),
        ),
        N(type="content_block_stop", index=1),
        N(type="message_delta", delta=N(stop_reason="tool_use")),
        N(type="message_stop"),
    ]
    return events


def thinking_tool_use_event(
    *, tool_id: str, name: str, input_obj: dict, signature: str = "sig-abc"
) -> list[Any]:
    """A turn that thinks first (as current models do by default), then calls a tool."""
    return [
        N(type="content_block_start", index=0, content_block=N(type="thinking", id=None, name=None)),
        N(type="content_block_delta", index=0, delta=N(type="thinking_delta", thinking="")),
        N(type="content_block_delta", index=0, delta=N(type="signature_delta", signature=signature)),
        N(type="content_block_stop", index=0),
        *tool_use_event(tool_id=tool_id, name=name, input_obj=input_obj),
    ]


def truncated_text_event(text: str) -> list[Any]:
    """Simulates max_tokens hit after streaming text (no tool_use follows).

    Mirrors the real-world failure mode where Claude says 'I'll add the card:'
    then stops before calling propose_* because output budget is exhausted.
    content_block_stop may or may not fire; we test the no-stop case (worst).
    """
    return [
        N(
            type="content_block_start",
            index=0,
            content_block=N(type="text", id=None, name=None),
        ),
        N(
            type="content_block_delta",
            index=0,
            delta=N(type="text_delta", text=text),
        ),
        # Intentionally NO content_block_stop — max_tokens hit mid-stream.
        N(type="message_delta", delta=N(stop_reason="max_tokens")),
        N(type="message_stop"),
    ]


def truncated_mid_tool_use_event(
    *,
    preceding_text: str,
    tool_id: str,
    name: str,
    partial_json: str = '{"url_path": "lovelace", "new_conf',
) -> list[Any]:
    """Simulates max_tokens hit while streaming a tool_use input.

    The tool_use_start event fires (chip appears) but the block is never
    completed — verifies that the partial block is discarded gracefully.
    """
    events: list[Any] = []
    if preceding_text:
        events += [
            N(
                type="content_block_start",
                index=0,
                content_block=N(type="text", id=None, name=None),
            ),
            N(
                type="content_block_delta",
                index=0,
                delta=N(type="text_delta", text=preceding_text),
            ),
            N(type="content_block_stop", index=0),
        ]
    events += [
        N(
            type="content_block_start",
            index=1,
            content_block=N(type="tool_use", id=tool_id, name=name),
        ),
        N(
            type="content_block_delta",
            index=1,
            delta=N(type="input_json_delta", partial_json=partial_json),
        ),
        # No content_block_stop — truncated mid-JSON.
        N(type="message_delta", delta=N(stop_reason="max_tokens")),
        N(type="message_stop"),
    ]
    return events


class _FakeBlock:
    def __init__(self, data: dict) -> None:
        self.data = data
        self.type = data["type"]

    def model_dump(self, **_kwargs) -> dict:
        return dict(self.data)


class _FakeStreamCtx:
    def __init__(self, events: list[Any]) -> None:
        self._events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def __aiter__(self):
        for ev in self._events:
            yield ev

    async def get_final_message(self):
        """Accumulate the events into a final message, like the real SDK."""
        blocks: dict[int, dict] = {}
        json_buf: dict[int, str] = {}
        stop_reason = None
        for ev in self._events:
            if ev.type == "content_block_start":
                cb = ev.content_block
                if cb.type == "text":
                    blocks[ev.index] = {"type": "text", "text": ""}
                elif cb.type == "tool_use":
                    blocks[ev.index] = {"type": "tool_use", "id": cb.id, "name": cb.name, "input": {}}
                    json_buf[ev.index] = ""
                elif cb.type == "thinking":
                    blocks[ev.index] = {"type": "thinking", "thinking": "", "signature": ""}
            elif ev.type == "content_block_delta":
                block, d = blocks[ev.index], ev.delta
                if d.type == "text_delta":
                    block["text"] += d.text
                elif d.type == "input_json_delta":
                    json_buf[ev.index] += d.partial_json
                elif d.type == "thinking_delta":
                    block["thinking"] += d.thinking
                elif d.type == "signature_delta":
                    block["signature"] = d.signature
            elif ev.type == "message_delta":
                stop_reason = ev.delta.stop_reason
        for idx, raw in json_buf.items():
            try:
                blocks[idx]["input"] = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                pass  # truncated mid-JSON
        return N(
            content=[_FakeBlock(blocks[i]) for i in sorted(blocks)],
            stop_reason=stop_reason,
            usage=N(
                input_tokens=100,
                output_tokens=20,
                cache_creation_input_tokens=0,
                cache_read_input_tokens=50,
            ),
        )


class _FakeMessages:
    def __init__(self, parent: FakeAsyncAnthropic) -> None:
        self._parent = parent

    def stream(self, **kwargs):
        self._parent.calls.append(kwargs)
        if not self._parent._scripted:
            raise RuntimeError(
                "FakeAsyncAnthropic ran out of scripted responses — "
                "the test made more API calls than expected."
            )
        return _FakeStreamCtx(self._parent._scripted.pop(0))

    async def create(self, **kwargs):  # for the config_flow auth probe
        return N(id="msg_ok")


class FakeAsyncAnthropic:
    def __init__(self) -> None:
        self._scripted: list[list[Any]] = []
        self.calls: list[dict] = []
        self.messages = _FakeMessages(self)
        # Same scripted responses for the beta endpoint (server-side fallback).
        self.beta = N(messages=self.messages)

    def script(self, *responses: list[Any]) -> FakeAsyncAnthropic:
        self._scripted.extend(responses)
        return self
