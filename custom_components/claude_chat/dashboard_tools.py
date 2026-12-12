"""Create, rename and delete Lovelace dashboards (storage mode).

Mixed into ToolRegistry like registry_tools.py. Dashboards are items of
lovelace's DashboardsCollection — the same path the HA UI's "Add dashboard"
uses: creating an item registers its panel, deleting it removes the panel
and its stored config. The collection is a local variable in lovelace's
async_setup, so it's recovered from its `lovelace/dashboards/create`
websocket handler (ToolRegistry._helper_collection). Filling a dashboard's
views stays with propose_dashboard_update / _view_update.
"""
from __future__ import annotations

import uuid
from typing import Any

from homeassistant.components.frontend import async_panel_exists
from homeassistant.components.lovelace.const import ConfigNotFound
from homeassistant.util import slugify

from .change_summary import highlight, whole_yaml_diff
from .change_summary import present as _present
from .storage import PendingChange

DASHBOARD_KINDS = ("dashboard_create", "dashboard_meta_update", "dashboard_delete")
DASHBOARD_UNDO_TYPES = ("dashboard_item",)
META_FIELDS = ("title", "icon", "show_in_sidebar", "require_admin")
DEFAULT_DASHBOARD = "lovelace"


def dashboard_target_key(change: PendingChange) -> str | None:
    """Supersede key for the kinds in this module (None → not ours).

    Separate from dashboard_update's "dashboard:<url_path>" so a pending
    rename and a pending content change of one dashboard don't replace
    each other. A dashboard that's only being created can't get a
    dashboard_update yet (it doesn't exist) — its initial views go into
    propose_dashboard_create's `config`.
    """
    if change.kind in DASHBOARD_KINDS:
        return f"dashboard_meta:{(change.payload or {}).get('url_path', '')}"
    return None


_META_PROPS: dict[str, Any] = {
    "title": {"type": "string", "description": "Name shown in the sidebar"},
    "icon": {"type": "string", "description": "mdi icon, e.g. mdi:sofa"},
    "show_in_sidebar": {"type": "boolean"},
    "require_admin": {"type": "boolean", "description": "Only admins can open it"},
}

DASHBOARD_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "propose_dashboard_create",
        "description": (
            "Propose creating a new Lovelace dashboard (storage mode). Pass "
            "its views directly as `config` ({\"views\": [...]}) so creating "
            "and filling it is one approval. url_path must contain a hyphen "
            "(e.g. 'energy-overview'). Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url_path": {"type": "string", "description": "Lowercase slug with a hyphen, e.g. 'living-room'"},
                **_META_PROPS,
                "config": {"type": "object", "description": "Optional initial dashboard config, e.g. {\"views\": [...]}"},
                "summary": {"type": "string"},
            },
            "required": ["url_path", "title", "summary"],
        },
    },
    {
        "name": "propose_dashboard_meta_update",
        "description": (
            "Propose changing a dashboard's title, icon, show_in_sidebar or "
            "require_admin (not its url_path or views). Pass only the fields "
            "to change. Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"url_path": {"type": "string"}, **_META_PROPS, "summary": {"type": "string"}},
            "required": ["url_path", "summary"],
        },
    },
    {
        "name": "propose_dashboard_delete",
        "description": (
            "Propose deleting a storage-mode dashboard with all its views "
            "(never the default one). Undo restores it. Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"url_path": {"type": "string"}, "summary": {"type": "string"}},
            "required": ["url_path", "summary"],
        },
    },
]


def _url_path_error(url_path: Any) -> str | None:
    if not isinstance(url_path, str) or not url_path:
        return "url_path is required"
    if "-" not in url_path:
        return f"url_path must contain a hyphen (-), e.g. '{slugify(url_path, separator='-')}-dashboard'"
    slug = slugify(url_path, separator="-")
    if slug != url_path:
        return f"Invalid url_path {url_path!r} — use lowercase letters, digits and hyphens (try {slug!r})"
    return None


def _meta_value(item: dict[str, Any], key: str) -> Any:
    defaults = {"show_in_sidebar": True, "require_admin": False}
    return item.get(key, defaults.get(key))


class DashboardToolsMixin:
    """Dashboard collection tools. Needs self.hass, self._stage,
    self._helper_collection and self._lovelace_dashboards."""

    hass: Any

    def _dashboards_collection(self) -> Any | None:
        return self._helper_collection("lovelace/dashboards")

    def _dashboard_item(self, url_path: str) -> tuple[Any, dict[str, Any]] | dict[str, Any]:
        """url_path → (collection, stored item), or an error dict."""
        if not url_path or url_path not in self._lovelace_dashboards():
            return {"error": f"Dashboard not found: {url_path} — see list_dashboards"}
        coll = self._dashboards_collection()
        item = None
        if coll is not None:
            item = next((i for i in coll.async_items() if i.get("url_path") == url_path), None)
        if item is None:
            return {
                "error": (
                    f"Dashboard '{url_path}' is defined in YAML (configuration.yaml) "
                    "and can't be changed here — edit its YAML instead."
                )
            }
        return coll, item

    # --- staged ------------------------------------------------------------

    async def _tool_propose_dashboard_create(self, args, session_id, tool_use_id=None):
        url_path = args.get("url_path")
        if error := _url_path_error(url_path):
            return {"error": error}
        if url_path in self._lovelace_dashboards() or async_panel_exists(self.hass, url_path):
            return {"error": f"url_path '{url_path}' is already used by a dashboard or panel"}
        if self._dashboards_collection() is None:
            return {"error": "Lovelace dashboards collection is not available"}
        title = (args.get("title") or "").strip()
        if not title:
            return {"error": "title is required"}
        config = args.get("config")
        if config is not None and not isinstance(config, dict):
            return {"error": "config must be an object like {\"views\": [...]}"}
        fields: dict[str, Any] = {
            "title": title,
            "show_in_sidebar": bool(args.get("show_in_sidebar", True)),
            "require_admin": bool(args.get("require_admin", False)),
        }
        if args.get("icon"):
            fields["icon"] = args["icon"]
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="dashboard_create",
            summary=args["summary"],
            payload={"url_path": url_path, "fields": fields, "config": config},
            source_tool_use_id=tool_use_id,
        )
        items = [highlight("New dashboard", after=f"/{url_path}")]
        items += [highlight(k, after=v) for k, v in fields.items() if k != "title"]
        if config:
            items.append(highlight("views", after=len(config.get("views") or [])))
        _present(change, title, items=items)
        if config:
            change.diff_yaml = whole_yaml_diff(config, added=True)
        return await self._stage(session_id, change)

    async def _tool_propose_dashboard_meta_update(self, args, session_id, tool_use_id=None):
        url_path = args.get("url_path", "")
        resolved = self._dashboard_item(url_path)
        if isinstance(resolved, dict):
            return resolved
        _, item = resolved
        changes: dict[str, Any] = {}
        for key in META_FIELDS:
            if key not in args:
                continue
            value = args[key]
            if key == "icon":
                value = value or None  # "" removes the icon
            elif key == "title":
                if not str(value or "").strip():
                    return {"error": "title can't be empty"}
                value = str(value).strip()
            else:
                value = bool(value)
            if value != _meta_value(item, key):
                changes[key] = value
        if not changes:
            return {"error": "Nothing to change — pass title, icon, show_in_sidebar and/or require_admin with new values"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="dashboard_meta_update",
            summary=args["summary"],
            payload={"url_path": url_path, "changes": changes,
                     "before": {k: _meta_value(item, k) for k in changes}},
            source_tool_use_id=tool_use_id,
        )
        _present(change, item.get("title") or url_path,
                 items=[highlight(k, _meta_value(item, k), v) for k, v in changes.items()])
        return await self._stage(session_id, change)

    async def _tool_propose_dashboard_delete(self, args, session_id, tool_use_id=None):
        url_path = args.get("url_path", "")
        if url_path == DEFAULT_DASHBOARD:
            return {"error": "The default dashboard can't be deleted"}
        resolved = self._dashboard_item(url_path)
        if isinstance(resolved, dict):
            return resolved
        _, item = resolved
        config = await self._stored_dashboard_config(url_path)
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="dashboard_delete",
            summary=args["summary"],
            payload={"url_path": url_path, "title": item.get("title")},
            source_tool_use_id=tool_use_id,
        )
        items = [highlight("Delete dashboard", before=f"/{url_path}")]
        if config:
            items.append(highlight("views", before=len(config.get("views") or [])))
        _present(change, item.get("title") or url_path, items=items)
        if config:
            change.diff_yaml = whole_yaml_diff(config, added=False)
        return await self._stage(session_id, change)

    # --- apply / revert ----------------------------------------------------

    async def _stored_dashboard_config(self, url_path: str) -> dict[str, Any] | None:
        info = self._lovelace_dashboards().get(url_path)
        if not info:
            return None
        try:
            return await info["store"].async_load(force=True)
        except ConfigNotFound:
            return None

    async def _create_dashboard(
        self, url_path: str, fields: dict[str, Any], config: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Create the collection item (registers the panel), then save the
        config into the new dashboard's store. Returns an error dict or None."""
        coll = self._dashboards_collection()
        if coll is None:
            return {"error": "Lovelace dashboards collection is not available"}
        data = {"url_path": url_path, "mode": "storage",
                **{k: v for k, v in fields.items() if k in META_FIELDS and v is not None}}
        if "-" not in url_path:
            data["allow_single_word"] = True  # only when restoring e.g. "map"
        try:
            item = await coll.async_create_item(data)
        except Exception as err:  # noqa: BLE001
            return {"error": f"Could not create dashboard: {err}"}
        if config is not None:
            info = self._lovelace_dashboards().get(url_path)
            try:
                if not info:
                    raise RuntimeError("dashboard did not register")
                await info["store"].async_save(config)
            except Exception as err:  # noqa: BLE001
                await coll.async_delete_item(item["id"])
                return {"error": f"Could not save the dashboard config: {err}"}
        return None

    async def _apply_dashboard_change(self, change: PendingChange) -> dict[str, Any]:
        p = change.payload
        url_path = p["url_path"]
        if change.kind == "dashboard_create":
            if url_path in self._lovelace_dashboards() or async_panel_exists(self.hass, url_path):
                return {"error": f"url_path '{url_path}' is already in use"}
            if error := await self._create_dashboard(url_path, p["fields"], p.get("config")):
                return error
            return {"ok": True, "url_path": url_path, "url": f"/{url_path}",
                    "_undo": {"type": "dashboard_item", "op": "delete", "url_path": url_path}}

        resolved = self._dashboard_item(url_path)
        if isinstance(resolved, dict):
            return resolved
        coll, item = resolved
        if change.kind == "dashboard_meta_update":
            before = {k: _meta_value(item, k) for k in p["changes"]}
            try:
                await coll.async_update_item(item["id"], p["changes"])
            except Exception as err:  # noqa: BLE001
                return {"error": f"Could not update dashboard: {err}"}
            return {"ok": True, "url_path": url_path,
                    "_undo": {"type": "dashboard_item", "op": "update",
                              "url_path": url_path, "changes": before}}

        # dashboard_delete — capture meta + config first: deleting the item
        # also removes its stored config.
        if url_path == DEFAULT_DASHBOARD:
            return {"error": "The default dashboard can't be deleted"}
        config = await self._stored_dashboard_config(url_path)
        fields = {k: item[k] for k in META_FIELDS if k in item}
        await coll.async_delete_item(item["id"])
        return {"ok": True, "url_path": url_path,
                "_undo": {"type": "dashboard_item", "op": "recreate", "url_path": url_path,
                          "fields": fields, "config": config}}

    async def _revert_dashboard(self, u: dict[str, Any]) -> dict[str, Any] | None:
        url_path = u["url_path"]
        if u["op"] == "recreate":
            if url_path in self._lovelace_dashboards():
                return {"error": f"url_path '{url_path}' is in use again"}
            return await self._create_dashboard(url_path, u["fields"], u.get("config"))
        resolved = self._dashboard_item(url_path)
        if isinstance(resolved, dict):
            return resolved
        coll, item = resolved
        if u["op"] == "delete":
            await coll.async_delete_item(item["id"])
        else:
            await coll.async_update_item(item["id"], u["changes"])
        return None
