"""Persistent session storage for Claude Chat."""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import STORAGE_KEY, STORAGE_VERSION
from .pricing import USAGE_FIELDS, cost_usd


@dataclass
class Message:
    role: str
    content: list[dict[str, Any]]
    created_at: float = field(default_factory=time.time)
    # Status of the chat's proposals when this user message was sent. Sent to
    # the API as a trailing text block of this message (never recomputed, so
    # the prompt prefix stays byte-identical for preserved thinking). Not
    # shown in the panel.
    state_note: str | None = None


@dataclass
class PendingChange:
    """A staged change. Stays in the session as history after the user acts.

    status:
      - "pending"  — awaiting Apply / Reject (initial state)
      - "accepted" — user clicked Apply and it succeeded
      - "rejected" — user clicked Reject
      - "reverted" — applied, then undone via the card's Undo button
    """

    id: str
    kind: str
    summary: str
    payload: dict[str, Any]
    diff: str | None = None
    # The Anthropic tool_use_id that produced this pending change. Used by
    # the frontend to render the card directly after the corresponding
    # tool_use block in the chat — so a new proposal lands at the bottom,
    # not at the top of the chat.
    source_tool_use_id: str | None = None
    status: str = "pending"
    # How to undo this change once applied — captured at apply time
    # (ToolRegistry.apply_pending_change), consumed by revert_change. None
    # for changes that can't be undone (service calls, entity removal).
    undo: dict[str, Any] | None = None
    # Readable presentation for the panel's Changes sidebar (change_summary.py).
    # None on changes stored by older releases.
    display_title: str | None = None
    # [{"label": str, "before": str | None, "after": str | None}, …]
    highlights: list[dict[str, Any]] | None = None
    # Unified diff of the YAML dumps of old vs new config.
    diff_yaml: str | None = None


@dataclass
class Session:
    id: str
    title: str
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    messages: list[Message] = field(default_factory=list)
    pending_changes: list[PendingChange] = field(default_factory=list)
    # model id → token counters (see pricing.USAGE_FIELDS)
    usage: dict[str, dict[str, int]] = field(default_factory=dict)
    # ISO date: this is the chat that collects that day's MCP changes.
    mcp_day: str | None = None


class SessionStore:
    """Wraps HA's Store helper for chat sessions."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._sessions: dict[str, Session] = {}
        self._loaded = False

    async def async_load(self) -> None:
        if self._loaded:
            return
        data = await self._store.async_load() or {}
        for raw in data.get("sessions", []):
            session = Session(
                id=raw["id"],
                title=raw["title"],
                created_at=raw.get("created_at", time.time()),
                updated_at=raw.get("updated_at", time.time()),
                messages=[Message(**m) for m in raw.get("messages", [])],
                pending_changes=[
                    PendingChange(**p) for p in raw.get("pending_changes", [])
                ],
                usage=raw.get("usage") or {},
                mcp_day=raw.get("mcp_day"),
            )
            self._sessions[session.id] = session
        self._loaded = True

    async def async_save(self) -> None:
        await self._store.async_save(
            {
                "sessions": [
                    {
                        "id": s.id,
                        "title": s.title,
                        "created_at": s.created_at,
                        "updated_at": s.updated_at,
                        "messages": [asdict(m) for m in s.messages],
                        "pending_changes": [asdict(p) for p in s.pending_changes],
                        "usage": s.usage,
                        "mcp_day": s.mcp_day,
                    }
                    for s in self._sessions.values()
                ]
            }
        )

    def list_sessions(self) -> list[dict[str, Any]]:
        sessions = sorted(
            self._sessions.values(), key=lambda s: s.updated_at, reverse=True
        )
        return [
            {
                "id": s.id,
                "title": s.title,
                "created_at": s.created_at,
                "updated_at": s.updated_at,
                "message_count": len(s.messages),
                "has_pending": any(c.status == "pending" for c in s.pending_changes),
                "pending_count": sum(c.status == "pending" for c in s.pending_changes),
                "cost_usd": cost_usd(s.usage),
            }
            for s in sessions
        ]

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    def get_or_raise(self, session_id: str) -> Session:
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(f"Unknown session: {session_id}")
        return session

    async def create(self, title: str = "New chat") -> Session:
        session = Session(id=uuid.uuid4().hex, title=title)
        self._sessions[session.id] = session
        await self.async_save()
        return session

    async def delete(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
        await self.async_save()

    async def rename(self, session_id: str, title: str) -> None:
        session = self.get_or_raise(session_id)
        session.title = title
        session.updated_at = time.time()
        await self.async_save()

    async def append_message(self, session_id: str, message: Message) -> None:
        session = self.get_or_raise(session_id)
        session.messages.append(message)
        session.updated_at = time.time()
        await self.async_save()

    async def append_messages(self, session_id: str, messages: list[Message]) -> None:
        """Append several messages in one synchronous step, then save.

        A tool_use and its tool_result must land together: appending them one
        await at a time let a cancelled stream persist a dangling tool_use,
        which makes every later API call in the session fail with a 400.
        """
        if not messages:
            return
        session = self.get_or_raise(session_id)
        session.messages.extend(messages)
        session.updated_at = time.time()
        await self.async_save()

    def add_usage(self, session_id: str, model: str, usage: dict[str, int]) -> None:
        """Accumulate token usage (saved with the next append/save)."""
        session = self.get(session_id)
        if session is None:
            return
        counters = session.usage.setdefault(model, dict.fromkeys(USAGE_FIELDS, 0))
        for key in USAGE_FIELDS:
            counters[key] = counters.get(key, 0) + usage.get(key, 0)

    async def truncate_from(self, session_id: str, index: int) -> None:
        """Drop messages[index:] (retry / edit of the last user message).

        Still-pending changes proposed by the dropped turns are removed too;
        resolved ones stay as history (they really happened).
        """
        session = self.get_or_raise(session_id)
        dropped_tool_ids = {
            b.get("id")
            for m in session.messages[index:]
            if m.role == "assistant"
            for b in m.content
            if b.get("type") == "tool_use"
        }
        del session.messages[index:]
        session.pending_changes = [
            c for c in session.pending_changes
            if not (c.status == "pending" and c.source_tool_use_id in dropped_tool_ids)
        ]
        session.updated_at = time.time()
        await self.async_save()

    async def add_pending(
        self, session_id: str, change: PendingChange
    ) -> None:
        session = self.get_or_raise(session_id)
        session.pending_changes.append(change)
        await self.async_save()

    async def remove_pending(self, session_id: str, change_id: str) -> PendingChange | None:
        session = self.get_or_raise(session_id)
        for i, change in enumerate(session.pending_changes):
            if change.id == change_id:
                removed = session.pending_changes.pop(i)
                await self.async_save()
                return removed
        return None

    async def set_change_status(
        self, session_id: str, change_id: str, status: str
    ) -> PendingChange | None:
        """Mark a change as accepted / rejected without removing it."""
        session = self.get_or_raise(session_id)
        for change in session.pending_changes:
            if change.id == change_id:
                change.status = status
                await self.async_save()
                return change
        return None
