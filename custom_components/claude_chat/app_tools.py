"""Home Assistant Apps (formerly add-ons) through the Supervisor.

Mixed into ToolRegistry like registry_tools.py. Uses the aiohasupervisor
client HA core's hassio integration provides. The tools are only offered
when hassio is loaded (supervised installs / HA OS); see `apps_available`.
"""
from __future__ import annotations

import uuid
from typing import Any

from .change_summary import highlight
from .change_summary import present as _present
from .storage import PendingChange

APP_KINDS = ("app_repository_add", "app_install", "app_action")
APP_UNDO_TYPES = ("app",)
APP_ACTIONS = ("start", "stop", "restart", "update", "uninstall")
APP_LIST_LIMIT = 30

_SECURITY_NOTE = (
    "Apps run third-party code with broad access to the system — only for "
    "repositories/apps the user explicitly asked for."
)


def apps_available(hass) -> bool:
    return "hassio" in hass.config.components


def app_target_key(change: PendingChange) -> str | None:
    """Supersede key for the kinds in this module (None → not ours)."""
    p = change.payload or {}
    if change.kind == "app_repository_add":
        return f"app_repository:{_norm_url(p.get('url', ''))}"
    if change.kind in ("app_install", "app_action"):
        return f"app:{p.get('slug', '')}"
    return None


APP_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_apps",
        "description": (
            "List Home Assistant Apps (formerly add-ons): every installed app "
            "(slug, name, state, version, update_available) and store apps "
            "matching `search` and/or `repository` (repository slug from "
            "list_app_repositories)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "search": {"type": "string"},
                "repository": {"type": "string"},
                "limit": {"type": "integer", "default": APP_LIST_LIMIT},
            },
        },
    },
    {
        "name": "list_app_repositories",
        "description": "List the app store repositories (slug, name, url, maintainer).",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "propose_app_repository_add",
        "description": (
            "Propose adding an app store repository (git URL). Its apps show "
            "up in list_apps afterwards. " + _SECURITY_NOTE + " Stages for "
            "user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string"}, "summary": {"type": "string"}},
            "required": ["url", "summary"],
        },
    },
    {
        "name": "propose_app_install",
        "description": (
            "Propose installing an app from the store (slug from list_apps). "
            + _SECURITY_NOTE + " Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"slug": {"type": "string"}, "summary": {"type": "string"}},
            "required": ["slug", "summary"],
        },
    },
    {
        "name": "propose_app_action",
        "description": (
            "Propose starting, stopping, restarting, updating or uninstalling "
            "an installed app. Uninstall removes its data and can't be undone. "
            "Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "slug": {"type": "string"},
                "action": {"type": "string", "enum": list(APP_ACTIONS)},
                "summary": {"type": "string"},
            },
            "required": ["slug", "action", "summary"],
        },
    },
]


def _supervisor_client(hass) -> Any:
    from homeassistant.components.hassio import get_supervisor_client

    return get_supervisor_client(hass)


def _norm_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    return url[:-4] if url.endswith(".git") else url


def _val(value: Any) -> Any:
    return getattr(value, "value", value)


def _repo_dict(r: Any) -> dict[str, Any]:
    return {"slug": r.slug, "name": r.name, "url": r.url or r.source,
            "source": r.source, "maintainer": r.maintainer}


def _find_repo(repos: list[Any], url: str) -> Any:
    want = _norm_url(url).lower()
    return next(
        (r for r in repos if want in (_norm_url(r.source).lower(), _norm_url(r.url).lower())),
        None,
    )


class AppToolsMixin:
    """Supervisor app tools. Needs self.hass and self._stage."""

    hass: Any

    def _apps_client(self) -> tuple[Any, dict[str, Any] | None]:
        if not apps_available(self.hass):
            return None, {"error": "Apps need a Home Assistant OS / Supervised install (hassio is not loaded)"}
        return _supervisor_client(self.hass), None

    async def _installed_apps(self, client) -> dict[str, Any]:
        return {a.slug: a for a in await client.addons.list()}

    # --- read-only ---------------------------------------------------------

    async def _tool_list_apps(self, args, session_id, tool_use_id=None):
        client, error = self._apps_client()
        if error:
            return error
        search = (args.get("search") or "").lower()
        repo = args.get("repository")
        limit = int(args.get("limit") or APP_LIST_LIMIT)

        def match(a) -> bool:
            if repo and a.repository != repo:
                return False
            return not search or search in f"{a.slug} {a.name} {a.description}".lower()

        installed = [
            {"slug": a.slug, "name": a.name, "state": _val(a.state), "version": a.version,
             "version_latest": a.version_latest, "update_available": a.update_available,
             "repository": a.repository}
            for a in (await self._installed_apps(client)).values()
            if match(a)
        ]
        result: dict[str, Any] = {"installed": installed}
        if search or repo:
            store = [
                {"slug": a.slug, "name": a.name, "description": a.description,
                 "version": a.version_latest, "repository": a.repository,
                 "available": a.available}
                for a in await client.store.addons_list()
                if not a.installed and match(a)
            ]
            result.update(store=store[:limit], store_total=len(store), truncated=len(store) > limit)
        else:
            result["hint"] = "Pass search or repository to list store apps."
        return result

    async def _tool_list_app_repositories(self, args, session_id, tool_use_id=None):
        client, error = self._apps_client()
        if error:
            return error
        return {"repositories": [_repo_dict(r) for r in await client.store.repositories_list()]}

    # --- staged ------------------------------------------------------------

    async def _tool_propose_app_repository_add(self, args, session_id, tool_use_id=None):
        client, error = self._apps_client()
        if error:
            return error
        url = _norm_url(args["url"])
        if not url.startswith(("https://", "http://", "git@")):
            return {"error": "url must be a git URL like https://github.com/owner/repo"}
        existing = _find_repo(await client.store.repositories_list(), url)
        if existing is not None:
            return {"error": f"Repository already added: {existing.name} (slug {existing.slug})"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="app_repository_add",
            summary=args["summary"],
            payload={"url": url},
            source_tool_use_id=tool_use_id,
        )
        _present(change, url.removeprefix("https://"),
                 items=[highlight("Add app repository", after=url)])
        return await self._stage(session_id, change)

    async def _tool_propose_app_install(self, args, session_id, tool_use_id=None):
        client, error = self._apps_client()
        if error:
            return error
        slug = args["slug"]
        app = next((a for a in await client.store.addons_list() if a.slug == slug), None)
        if app is None:
            return {"error": f"Unknown app {slug!r} — see list_apps (add its repository first)"}
        if app.installed:
            return {"error": f"{app.name} is already installed"}
        if not app.available:
            return {"error": f"{app.name} can't be installed on this system (architecture / HA version)"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="app_install",
            summary=args["summary"],
            payload={"slug": slug, "name": app.name, "version": app.version_latest,
                     "repository": app.repository},
            source_tool_use_id=tool_use_id,
        )
        _present(change, app.name, items=[highlight(f"Install app '{app.name}'", after=app.version_latest)])
        return await self._stage(session_id, change)

    async def _tool_propose_app_action(self, args, session_id, tool_use_id=None):
        client, error = self._apps_client()
        if error:
            return error
        slug, action = args["slug"], args["action"]
        if action not in APP_ACTIONS:
            return {"error": f"Unknown action {action!r}; allowed: {list(APP_ACTIONS)}"}
        app = (await self._installed_apps(client)).get(slug)
        if app is None:
            return {"error": f"App {slug!r} is not installed — see list_apps"}
        state = _val(app.state)
        if action == "start" and state == "started":
            return {"error": f"{app.name} is already running"}
        if action == "stop" and state != "started":
            return {"error": f"{app.name} is not running"}
        if action == "update" and not app.update_available:
            return {"error": f"{app.name} is up to date ({app.version})"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="app_action",
            summary=args["summary"],
            payload={"slug": slug, "name": app.name, "action": action, "state": state,
                     "version": app.version, "version_latest": app.version_latest},
            source_tool_use_id=tool_use_id,
        )
        if action == "update":
            item = highlight(f"Update app '{app.name}'", app.version, app.version_latest)
        else:
            item = highlight(f"{action.capitalize()} app '{app.name}'")
        _present(change, app.name, items=[item])
        return await self._stage(session_id, change)

    # --- apply / revert ----------------------------------------------------

    async def _apply_app_change(self, change: PendingChange) -> dict[str, Any]:
        client, error = self._apps_client()
        if error:
            return error
        p = change.payload
        try:
            if change.kind == "app_repository_add":
                from aiohasupervisor.models import StoreAddRepository

                await client.store.add_repository(StoreAddRepository(repository=p["url"]))
                repo = _find_repo(await client.store.repositories_list(), p["url"])
                undo = {"type": "app", "op": "remove_repository", "slug": repo.slug} if repo else None
                return {"ok": True, "repository": repo.slug if repo else None, "_undo": undo}
            slug = p["slug"]
            if change.kind == "app_install":
                await client.store.install_addon(slug)
                return {"ok": True, "slug": slug,
                        "_undo": {"type": "app", "op": "uninstall", "slug": slug}}
            action = p["action"]
            if action == "update":
                await client.store.update_addon(slug)
                return {"ok": True, "slug": slug}
            if action == "uninstall":
                await client.addons.uninstall_addon(slug)
                return {"ok": True, "slug": slug}
            await getattr(client.addons, f"{action}_addon")(slug)
            opposite = {"start": "stop", "stop": "start"}.get(action)
            undo = {"type": "app", "op": opposite, "slug": slug} if opposite else None
            return {"ok": True, "slug": slug, "_undo": undo}
        except Exception as err:  # noqa: BLE001
            return {"error": f"Supervisor: {err}"}

    async def _revert_app(self, u: dict[str, Any]) -> dict[str, Any] | None:
        client, error = self._apps_client()
        if error:
            return error
        op = u["op"]
        if op == "remove_repository":
            await client.store.remove_repository(u["slug"])
        elif op == "uninstall":
            await client.addons.uninstall_addon(u["slug"])
        else:
            await getattr(client.addons, f"{op}_addon")(u["slug"])
        return None
