"""HACS: list, add custom repositories and download them.

HACS has no public Python API. We call the same websocket commands its own
panel uses (`hacs/repositories/list`, `hacs/repositories/add`,
`hacs/repository/download`, …) — the most stable contract HACS has, since
its frontend depends on it. The registered handler is unwrapped (the
`functools.wraps` chain of require_admin / async_response) and awaited with
a small capturing connection. Anything unexpected becomes a clear
"HACS API changed" error instead of a crash.

Mixed into ToolRegistry; only offered when HACS is loaded (`hacs_available`).
"""
from __future__ import annotations

import inspect
import re
import uuid
from typing import Any

from homeassistant.components.websocket_api import messages as ws_messages
from homeassistant.components.websocket_api.const import DOMAIN as WS_DOMAIN
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .change_summary import highlight
from .change_summary import present as _present
from .storage import PendingChange

HACS_KINDS = ("hacs_repository_add", "hacs_download")
HACS_UNDO_TYPES = ("hacs",)
HACS_LIST_LIMIT = 30
HACS_CATEGORIES = ("integration", "plugin", "theme", "template", "python_script", "appdaemon")
_CATEGORY_ALIASES = {"dashboard": "plugin", "lovelace": "plugin", "card": "plugin"}
_HACS_ERROR_SIGNAL = "hacs_dispatch_error"
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
RESTART_NOTE = "Integrations need a Home Assistant restart before they can be set up."

_SECURITY_NOTE = (
    "HACS repositories are third-party code with full access to Home "
    "Assistant — only for repositories the user explicitly asked for."
)


def hacs_available(hass) -> bool:
    return "hacs" in hass.config.components


def hacs_target_key(change: PendingChange) -> str | None:
    """Supersede key for the kinds in this module (None → not ours)."""
    repo = str((change.payload or {}).get("repository", "")).lower()
    if change.kind == "hacs_repository_add":
        return f"hacs_repository:{repo}"
    if change.kind == "hacs_download":
        return f"hacs_download:{repo}"
    return None


HACS_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_hacs_repositories",
        "description": (
            "List HACS repositories (id, full_name, category, installed, "
            "installed_version, available_version, custom). Filter by "
            "search, category and installed."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "search": {"type": "string"},
                "category": {"type": "string", "enum": list(HACS_CATEGORIES)},
                "installed": {"type": "boolean"},
                "limit": {"type": "integer", "default": HACS_LIST_LIMIT},
            },
        },
    },
    {
        "name": "propose_hacs_repository_add",
        "description": (
            "Propose adding a GitHub repository ('owner/name') to HACS as a "
            "custom repository. category: integration, plugin (dashboard "
            "cards), theme, template, python_script, appdaemon. "
            + _SECURITY_NOTE + " Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "repository": {"type": "string"},
                "category": {"type": "string", "enum": list(HACS_CATEGORIES)},
                "summary": {"type": "string"},
            },
            "required": ["repository", "category", "summary"],
        },
    },
    {
        "name": "propose_hacs_download",
        "description": (
            "Propose downloading (installing/updating) a HACS repository "
            "('owner/name'), optionally a specific version. For a repository "
            "not in HACS yet pass category to add it as custom repository in "
            "the same step. Integrations need an HA restart afterwards (not "
            "done automatically). " + _SECURITY_NOTE + " Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "repository": {"type": "string"},
                "version": {"type": "string"},
                "category": {"type": "string", "enum": list(HACS_CATEGORIES)},
                "summary": {"type": "string"},
            },
            "required": ["repository", "summary"],
        },
    },
]


class HacsApiError(Exception):
    """HACS isn't there or its websocket API no longer looks as expected."""


class _CaptureConnection:
    """Just enough of ActiveConnection for HACS's websocket handlers."""

    user = None

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def send_message(self, message: Any) -> None:
        self.messages.append(message)

    def send_result(self, msg_id: int, result: Any = None) -> None:
        self.messages.append(ws_messages.result_message(msg_id, result))

    def send_error(self, msg_id: int, code: str, message: str, *args, **kwargs) -> None:
        self.messages.append(ws_messages.error_message(msg_id, code, message))


def _normalize_repo(value: str) -> str:
    repo = (value or "").strip().rstrip("/")
    repo = re.sub(r"^(https?://)?(www\.)?github\.com/", "", repo, flags=re.IGNORECASE)
    return repo.removesuffix(".git")


def _category(value: str | None) -> str | None:
    if not value:
        return None
    value = value.lower()
    return _CATEGORY_ALIASES.get(value, value)


class HacsToolsMixin:
    """HACS tools. Needs self.hass and self._stage."""

    hass: Any

    def _hacs_version(self) -> str:
        return str(getattr(self.hass.data.get("hacs"), "version", None) or "unknown")

    def _hacs_api_error(self, detail: Any) -> dict[str, Any]:
        return {"error": f"HACS API changed or not available (HACS version {self._hacs_version()}): {detail}"}

    async def _hacs_ws(self, command: str, **fields: Any) -> Any:
        """Run a HACS websocket command; returns its result or raises."""
        if not hacs_available(self.hass):
            raise HacsApiError("HACS is not loaded")
        entry = (self.hass.data.get(WS_DOMAIN) or {}).get(command)
        if not entry:
            raise HacsApiError(f"websocket command {command} not found")
        func = inspect.unwrap(entry[0])
        if not inspect.iscoroutinefunction(func):
            raise HacsApiError(f"unexpected handler for {command}")
        conn = _CaptureConnection()
        await func(self.hass, conn, {"id": 1, "type": command, **fields})
        reply = next((m for m in reversed(conn.messages) if isinstance(m, dict) and m.get("type") == "result"), None)
        if reply is None:
            raise HacsApiError(f"no reply from {command}")
        if not reply.get("success"):
            raise RuntimeError((reply.get("error") or {}).get("message") or f"{command} failed")
        return reply.get("result")

    async def _hacs_repos(self) -> list[dict[str, Any]]:
        result = await self._hacs_ws("hacs/repositories/list")
        if not isinstance(result, list) or not all(isinstance(r, dict) and "full_name" in r for r in result):
            raise HacsApiError("unexpected hacs/repositories/list result")
        return result

    async def _hacs_find(self, repository: str) -> dict[str, Any] | None:
        want = _normalize_repo(repository).lower()
        return next(
            (r for r in await self._hacs_repos()
             if str(r.get("full_name", "")).lower() == want or str(r.get("id")) == want),
            None,
        )

    async def _hacs_call(self, coro_fn, *args) -> dict[str, Any]:
        """Run a tool body, turning API drift into the clear error."""
        if not hacs_available(self.hass):
            return {"error": "HACS is not installed / loaded"}
        try:
            return await coro_fn(*args)
        except (HacsApiError, AttributeError, KeyError, TypeError) as err:
            return self._hacs_api_error(err)

    # --- read-only ---------------------------------------------------------

    async def _tool_list_hacs_repositories(self, args, session_id, tool_use_id=None):
        return await self._hacs_call(self._list_hacs, args)

    async def _list_hacs(self, args) -> dict[str, Any]:
        search = (args.get("search") or "").lower()
        category = _category(args.get("category"))
        installed = args.get("installed")
        limit = int(args.get("limit") or HACS_LIST_LIMIT)
        out = []
        for r in await self._hacs_repos():
            if category and r.get("category") != category:
                continue
            if installed is not None and bool(r.get("installed")) != bool(installed):
                continue
            hay = f"{r.get('full_name')} {r.get('name')} {r.get('description') or ''}".lower()
            if search and search not in hay:
                continue
            out.append(r)
        out.sort(key=lambda r: (not r.get("installed"), -(r.get("stars") or 0)))
        items = [
            {
                "id": str(r.get("id")),
                "full_name": r.get("full_name"),
                "name": r.get("name"),
                "category": r.get("category"),
                "description": (r.get("description") or "")[:200],
                "installed": r.get("installed"),
                "installed_version": r.get("installed_version"),
                "available_version": r.get("available_version"),
                "pending_upgrade": r.get("pending_upgrade"),
                "custom": r.get("custom"),
                "stars": r.get("stars"),
            }
            for r in out[:limit]
        ]
        return {"count": len(out), "repositories": items, "truncated": len(out) > limit}

    # --- staged ------------------------------------------------------------

    async def _tool_propose_hacs_repository_add(self, args, session_id, tool_use_id=None):
        return await self._hacs_call(self._propose_hacs_add, args, session_id, tool_use_id)

    async def _propose_hacs_add(self, args, session_id, tool_use_id) -> dict[str, Any]:
        repo = _normalize_repo(args["repository"])
        if not _REPO_RE.match(repo):
            return {"error": "repository must be a GitHub repository like 'owner/name'"}
        category = _category(args.get("category"))
        if category not in HACS_CATEGORIES:
            return {"error": f"category must be one of {list(HACS_CATEGORIES)}"}
        existing = await self._hacs_find(repo)
        if existing is not None:
            return {"error": f"{existing['full_name']} is already in HACS ({existing.get('category')}) — use propose_hacs_download"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="hacs_repository_add",
            summary=args["summary"],
            payload={"repository": repo, "category": category},
            source_tool_use_id=tool_use_id,
        )
        _present(change, repo, items=[highlight(f"Add HACS custom repository ({category})", after=repo)])
        return await self._stage(session_id, change)

    async def _tool_propose_hacs_download(self, args, session_id, tool_use_id=None):
        return await self._hacs_call(self._propose_hacs_download, args, session_id, tool_use_id)

    async def _propose_hacs_download(self, args, session_id, tool_use_id) -> dict[str, Any]:
        repo = _normalize_repo(args["repository"])
        version = args.get("version") or None
        category = _category(args.get("category"))
        found = await self._hacs_find(repo)
        if found is None:
            if not _REPO_RE.match(repo):
                return {"error": "repository must be 'owner/name' — see list_hacs_repositories"}
            if category not in HACS_CATEGORIES:
                return {"error": f"{repo} is not in HACS — pass category ({', '.join(HACS_CATEGORIES)}) to add it as custom repository"}
        else:
            repo = found["full_name"]
            category = found.get("category")
            if found.get("installed") and not version and not found.get("pending_upgrade"):
                return {"error": f"{repo} is already installed ({found.get('installed_version')}) and up to date"}
        installed_version = found.get("installed_version") if found and found.get("installed") else None
        target = version or (found or {}).get("available_version") or "latest"
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="hacs_download",
            summary=args["summary"],
            payload={
                "repository": repo,
                "repository_id": str(found["id"]) if found else None,
                "category": category,
                "version": version,
                "installed_version": installed_version,
                "add_repository": found is None,
            },
            source_tool_use_id=tool_use_id,
        )
        items = []
        if found is None:
            items.append(highlight(f"Add HACS custom repository ({category})", after=repo))
        items.append(highlight(f"Download ({category})", installed_version, target))
        if category == "integration":
            items.append(highlight("Restart Home Assistant afterwards"))
        _present(change, repo, items=items)
        result = await self._stage(session_id, change)
        if category == "integration":
            result["note"] = RESTART_NOTE
        return result

    # --- apply / revert ----------------------------------------------------

    async def _apply_hacs_change(self, change: PendingChange) -> dict[str, Any]:
        try:
            result = await self._hacs_call(self._apply_hacs, change)
        except Exception as err:  # noqa: BLE001
            return {"error": f"HACS: {err}"}
        return result

    async def _hacs_add(self, repo: str, category: str) -> dict[str, Any]:
        """Add a custom repository; returns its list entry. HACS's own
        handler reports failures only through its error dispatcher."""
        errors: list[str] = []
        unsub = async_dispatcher_connect(
            self.hass, _HACS_ERROR_SIGNAL,
            lambda data: errors.append(str((data or {}).get("message") or data)),
        )
        try:
            await self._hacs_ws("hacs/repositories/add", repository=repo, category=category)
        finally:
            unsub()
        found = await self._hacs_find(repo)
        if found is None:
            raise RuntimeError(errors[-1] if errors else f"HACS did not add {repo} (not a valid {category} repository?)")
        return found

    async def _apply_hacs(self, change: PendingChange) -> dict[str, Any]:
        p = change.payload
        if change.kind == "hacs_repository_add":
            found = await self._hacs_add(p["repository"], p["category"])
            return {
                "ok": True,
                "repository_id": str(found["id"]),
                "_undo": {"type": "hacs", "op": "remove_repository", "repository_id": str(found["id"])},
            }
        found = await self._hacs_find(p.get("repository_id") or p["repository"])
        if found is None and p.get("repository_id"):
            found = await self._hacs_find(p["repository"])
        if found is None:
            if not p.get("add_repository"):
                return {"error": f"{p['repository']} is no longer in HACS"}
            found = await self._hacs_add(p["repository"], p["category"])
        repo_id = str(found["id"])
        was_installed = bool(found.get("installed"))
        try:  # what HACS's download dialog does first: refresh the info
            await self._hacs_ws("hacs/repository/info", repository_id=repo_id)
        except RuntimeError:
            pass
        fields = {"repository": repo_id}
        if p.get("version"):
            fields["version"] = p["version"]
        await self._hacs_ws("hacs/repository/download", **fields)
        after = await self._hacs_find(repo_id)
        result: dict[str, Any] = {
            "ok": True,
            "repository": found["full_name"],
            "installed_version": (after or {}).get("installed_version"),
        }
        if found.get("category") == "integration":
            result["restart_required"] = True
            result["note"] = RESTART_NOTE
        if not was_installed:
            result["_undo"] = {"type": "hacs", "op": "remove_download", "repository_id": repo_id}
        return result

    async def _revert_hacs(self, u: dict[str, Any]) -> dict[str, Any] | None:
        async def run() -> dict[str, Any]:
            found = await self._hacs_find(u["repository_id"])
            if found is None:
                return {"error": "Repository is no longer in HACS"}
            if u["op"] == "remove_download":
                await self._hacs_ws("hacs/repository/remove", repository=u["repository_id"])
            else:
                if found.get("installed"):
                    return {"error": f"{found['full_name']} is downloaded — remove the download in HACS first"}
                await self._hacs_ws("hacs/repositories/remove", repository=u["repository_id"])
            return {}

        result = await self._hacs_call(run)
        return result or None
