"""Staged write tools for HA's registries and config entries.

Devices, areas, floors, labels, integrations (config entries) and repairs.
Mixed into ToolRegistry; each propose_* stages a PendingChange exactly like
the tools in tools.py, and `_apply_registry_change` / `_revert_registry`
are dispatched from ToolRegistry._apply / revert_change.
"""
from __future__ import annotations

import uuid
from typing import Any

from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import label_registry as lr

from .change_summary import highlight
from .change_summary import present as _present
from .storage import PendingChange

# registry → editable fields (JSON name → registry kwarg is identical).
# Set-typed fields are stored as sorted lists in payloads.
_REGISTRY_FIELDS: dict[str, tuple[str, ...]] = {
    "area": ("name", "icon", "floor_id", "aliases", "labels", "picture",
             "temperature_entity_id", "humidity_entity_id"),
    "floor": ("name", "icon", "level", "aliases"),
    "label": ("name", "icon", "color", "description"),
}
_SET_FIELDS = {"aliases", "labels"}

REGISTRY_KINDS = tuple(
    f"{reg}_{op}" for reg in _REGISTRY_FIELDS for op in ("create", "update", "delete")
) + ("device_update", "config_entry_action", "repair_ignore")

REGISTRY_UNDO_TYPES = ("registry", "device", "config_entry", "repair")


def registry_target_key(change: PendingChange) -> str | None:
    """Supersede key for the kinds in this module (None → not ours)."""
    p = change.payload or {}
    kind = change.kind
    for reg in _REGISTRY_FIELDS:
        if kind == f"{reg}_create":
            return f"{reg}_create:{(p.get('fields') or {}).get('name', change.id)}"
        if kind in (f"{reg}_update", f"{reg}_delete"):
            return f"{reg}:{p.get('item_id', '')}"
    if kind == "device_update":
        return f"device:{p.get('device_id', '')}"
    if kind == "config_entry_action":
        return f"config_entry:{p.get('entry_id', '')}"
    if kind == "repair_ignore":
        return f"repair:{p.get('domain', '')}:{p.get('issue_id', '')}"
    return None


REGISTRY_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_devices",
        "description": (
            "List devices from the device registry (device_id, name, "
            "manufacturer, model, area_id, labels, disabled, integration "
            "domains, entity_ids). Filter by area_id and/or a keyword search "
            "on name/manufacturer/model."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "area_id": {"type": "string"},
                "search": {"type": "string"},
                "limit": {"type": "integer", "default": 100},
            },
        },
    },
    {
        "name": "list_floors",
        "description": "List floors (floor_id, name, level, icon) and the area_ids on each.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "propose_device_update",
        "description": (
            "Propose changing a device's settings, like the device page in "
            "HA. Pass only fields to change: name (user-set name; null "
            "resets to the integration's name), area_id (null clears; "
            "entities without their own area follow the device), labels "
            "(full list of label_ids), disabled (bool — disables all its "
            "entities). Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "device_id": {"type": "string"},
                "name": {"type": ["string", "null"]},
                "area_id": {"type": ["string", "null"]},
                "labels": {"type": "array", "items": {"type": "string"}},
                "disabled": {"type": "boolean"},
                "summary": {"type": "string"},
            },
            "required": ["device_id", "summary"],
        },
    },
    {
        "name": "propose_registry_item",
        "description": (
            "Propose creating, updating or deleting an area, floor or label. "
            "Fields — area: name, icon, floor_id, aliases (list), labels "
            "(list of label_ids), picture, temperature_entity_id, "
            "humidity_entity_id. floor: name, icon, level (int), aliases. "
            "label: name, icon, color, description. create needs `name`; "
            "update/delete need item_id (area_id / floor_id / label_id from "
            "list_areas / list_floors / list_labels); update takes only the "
            "fields to change. Deleting clears the reference on every "
            "entity/device/area using it and can't be undone. Stages for "
            "user approval; applies live."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "registry": {"type": "string", "enum": list(_REGISTRY_FIELDS)},
                "action": {"type": "string", "enum": ["create", "update", "delete"]},
                "item_id": {"type": "string"},
                "fields": {"type": "object"},
                "summary": {"type": "string"},
            },
            "required": ["registry", "action", "summary"],
        },
    },
    {
        "name": "list_config_entries",
        "description": (
            "List integration config entries (entry_id, domain, title, "
            "state, disabled, reason for failures). Filter by domain."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"domain": {"type": "string"}},
        },
    },
    {
        "name": "propose_config_entry_action",
        "description": (
            "Propose reloading, disabling or enabling an integration's "
            "config entry (see list_config_entries). Reload is the usual fix "
            "for an integration in setup_retry / failed state. Stages for "
            "user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "entry_id": {"type": "string"},
                "action": {"type": "string", "enum": ["reload", "disable", "enable"]},
                "summary": {"type": "string"},
            },
            "required": ["entry_id", "action", "summary"],
        },
    },
    {
        "name": "propose_repair_ignore",
        "description": (
            "Propose ignoring (or un-ignoring with ignore=false) a repair "
            "issue from list_repairs. Use only when the issue is a known "
            "false alarm or the user asked; prefer fixing the cause. Stages "
            "for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "issue_id": {"type": "string"},
                "ignore": {"type": "boolean", "default": True},
                "summary": {"type": "string"},
            },
            "required": ["domain", "issue_id", "summary"],
        },
    },
]


def _registry(hass, name: str) -> Any:
    return {"area": ar, "floor": fr, "label": lr}[name].async_get(hass)


def _get_item(reg: Any, name: str, item_id: str) -> Any:
    return {
        "area": lambda: reg.async_get_area(item_id),
        "floor": lambda: reg.async_get_floor(item_id),
        "label": lambda: reg.async_get_label(item_id),
    }[name]()


def _item_id(name: str, item: Any) -> str:
    return item.id if name == "area" else getattr(item, f"{name}_id")


def _item_fields(name: str, item: Any, keys) -> dict[str, Any]:
    out = {}
    for k in keys:
        v = getattr(item, k)
        out[k] = sorted(v) if k in _SET_FIELDS else v
    return out


def _to_kwargs(fields: dict[str, Any]) -> dict[str, Any]:
    return {k: set(v) if k in _SET_FIELDS else v for k, v in fields.items()}


def _device_snapshot(device: dr.DeviceEntry, keys) -> dict[str, Any]:
    current = {
        "name_by_user": device.name_by_user,
        "area_id": device.area_id,
        "labels": sorted(device.labels),
        "disabled_by": device.disabled_by.value if device.disabled_by else None,
    }
    return {k: current[k] for k in keys}


def _device_kwargs(changes: dict[str, Any]) -> dict[str, Any]:
    kwargs = dict(changes)
    if "labels" in kwargs:
        kwargs["labels"] = set(kwargs["labels"])
    if "disabled_by" in kwargs:
        v = kwargs["disabled_by"]
        kwargs["disabled_by"] = dr.DeviceEntryDisabler(v) if v else None
    return kwargs


class RegistryToolsMixin:
    """Registry / config-entry / repairs tools. Needs self.hass and self._stage."""

    hass: Any

    # --- read-only ---------------------------------------------------------

    async def _tool_list_devices(self, args, session_id, tool_use_id=None):
        from homeassistant.helpers import entity_registry as er

        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        area_filter = args.get("area_id")
        search = (args.get("search") or "").lower()
        limit = int(args.get("limit") or 100)
        result = []
        for d in dev_reg.devices.values():
            if area_filter and d.area_id != area_filter:
                continue
            name = d.name_by_user or d.name or ""
            hay = f"{name} {d.manufacturer or ''} {d.model or ''}".lower()
            if search and search not in hay:
                continue
            domains = sorted(
                {e.domain for e in (self.hass.config_entries.async_get_entry(c) for c in d.config_entries) if e}
            )
            result.append(
                {
                    "device_id": d.id,
                    "name": name,
                    "name_by_user": d.name_by_user,
                    "manufacturer": d.manufacturer,
                    "model": d.model,
                    "area_id": d.area_id,
                    "labels": sorted(d.labels),
                    "disabled": d.disabled_by is not None,
                    "integrations": domains,
                    "entity_ids": [
                        e.entity_id for e in er.async_entries_for_device(ent_reg, d.id, True)
                    ],
                }
            )
        return {"count": len(result), "devices": result[:limit], "truncated": len(result) > limit}

    async def _tool_list_floors(self, args, session_id, tool_use_id=None):
        areas = ar.async_get(self.hass).async_list_areas()
        return {
            "floors": [
                {
                    "floor_id": f.floor_id,
                    "name": f.name,
                    "level": f.level,
                    "icon": f.icon,
                    "area_ids": [a.id for a in areas if a.floor_id == f.floor_id],
                }
                for f in fr.async_get(self.hass).async_list_floors()
            ]
        }

    async def _tool_list_config_entries(self, args, session_id, tool_use_id=None):
        entries = self.hass.config_entries.async_entries(args.get("domain") or None)
        return {
            "entries": [
                {
                    "entry_id": e.entry_id,
                    "domain": e.domain,
                    "title": e.title,
                    "state": e.state.value,
                    "reason": e.reason,
                    "disabled": e.disabled_by is not None,
                    "source": e.source,
                }
                for e in entries
            ]
        }

    # --- staged ------------------------------------------------------------

    async def _tool_propose_device_update(self, args, session_id, tool_use_id=None):
        from .tools import _format_diff

        device_id = args["device_id"]
        device = dr.async_get(self.hass).async_get(device_id)
        if device is None:
            return {"error": f"Unknown device_id {device_id!r} — see list_devices"}
        changes: dict[str, Any] = {}
        if "name" in args:
            changes["name_by_user"] = args["name"] or None
        if "area_id" in args:
            area_id = args["area_id"] or None
            if area_id and ar.async_get(self.hass).async_get_area(area_id) is None:
                return {"error": f"Unknown area_id {area_id!r} — see list_areas"}
            changes["area_id"] = area_id
        if "labels" in args:
            label_reg = lr.async_get(self.hass)
            unknown = [x for x in args["labels"] if label_reg.async_get_label(x) is None]
            if unknown:
                return {"error": f"Unknown label_ids {unknown} — see list_labels"}
            changes["labels"] = sorted(set(args["labels"]))
        if "disabled" in args:
            changes["disabled_by"] = dr.DeviceEntryDisabler.USER.value if args["disabled"] else None
        previous = _device_snapshot(device, changes)
        if changes == previous:
            return {"error": "Nothing to change — the device already has these settings"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="device_update",
            summary=args["summary"],
            payload={
                "device_id": device_id,
                "device_name": device.name_by_user or device.name,
                "changes": changes,
            },
            diff=_format_diff(previous, changes),
            source_tool_use_id=tool_use_id,
        )
        _present(change, device.name_by_user or device.name or device_id, old=previous, new=changes)
        return await self._stage(session_id, change)

    async def _tool_propose_registry_item(self, args, session_id, tool_use_id=None):
        from .tools import _format_diff, _yaml_dump

        name, action = args["registry"], args["action"]
        if name not in _REGISTRY_FIELDS:
            return {"error": f"Unknown registry {name!r}"}
        allowed = _REGISTRY_FIELDS[name]
        fields = dict(args.get("fields") or {})
        bad = sorted(set(fields) - set(allowed))
        if bad:
            return {"error": f"Unsupported {name} fields {bad}; allowed: {list(allowed)}"}
        for k in _SET_FIELDS & set(fields):
            fields[k] = sorted(set(fields[k] or []))
        reg = _registry(self.hass, name)
        payload: dict[str, Any] = {"registry": name, "fields": fields}
        diff = None
        previous: dict[str, Any] | None = None
        if action == "create":
            if not fields.get("name"):
                return {"error": "create needs fields.name"}
            payload["yaml"] = _yaml_dump({name: fields})
        else:
            item_id = args.get("item_id")
            item = _get_item(reg, name, item_id) if item_id else None
            if item is None:
                return {"error": f"Unknown {name} {item_id!r} — see list_{name}s"}
            payload["item_id"] = item_id
            payload["item_name"] = item.name
            if action == "update":
                if not fields:
                    return {"error": "update needs at least one field"}
                previous = _item_fields(name, item, fields)
                if previous == fields:
                    return {"error": f"Nothing to change — the {name} already has these values"}
                diff = _format_diff(previous, fields)
            else:
                payload["yaml"] = _yaml_dump(
                    {name: _item_fields(name, item, allowed)}
                )
        if name == "area" and fields.get("floor_id"):
            if fr.async_get(self.hass).async_get_floor(fields["floor_id"]) is None:
                return {"error": f"Unknown floor_id {fields['floor_id']!r} — see list_floors"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind=f"{name}_{action}",
            summary=args["summary"],
            payload=payload,
            diff=diff,
            source_tool_use_id=tool_use_id,
        )
        item_name = str(payload.get("item_name") or fields.get("name") or name)
        if previous is not None:
            _present(change, item_name, old=previous, new=fields)
        else:
            verb = "New" if action == "create" else "Delete"
            _present(change, item_name, items=[highlight(f"{verb} {name} '{item_name}'")])
        return await self._stage(session_id, change)

    async def _tool_propose_config_entry_action(self, args, session_id, tool_use_id=None):
        entry = self.hass.config_entries.async_get_entry(args["entry_id"])
        if entry is None:
            return {"error": f"Unknown entry_id {args['entry_id']!r} — see list_config_entries"}
        action = args["action"]
        if action not in ("reload", "disable", "enable"):
            return {"error": f"Unknown action {action!r}"}
        if action == "disable" and entry.disabled_by is not None:
            return {"error": f"{entry.title} is already disabled"}
        if action == "enable" and entry.disabled_by is None:
            return {"error": f"{entry.title} is already enabled"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="config_entry_action",
            summary=args["summary"],
            payload={
                "entry_id": entry.entry_id,
                "domain": entry.domain,
                "title": entry.title,
                "action": action,
            },
            source_tool_use_id=tool_use_id,
        )
        _present(change, entry.title, items=[highlight(f"{action.capitalize()} integration '{entry.title}'")])
        return await self._stage(session_id, change)

    async def _tool_propose_repair_ignore(self, args, session_id, tool_use_id=None):
        issue = ir.async_get(self.hass).async_get_issue(args["domain"], args["issue_id"])
        if issue is None:
            return {"error": "Unknown repair issue — see list_repairs"}
        ignore = bool(args.get("ignore", True))
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="repair_ignore",
            summary=args["summary"],
            payload={
                "domain": issue.domain,
                "issue_id": issue.issue_id,
                "ignore": ignore,
                "title": issue.translation_key or issue.issue_id,
            },
            source_tool_use_id=tool_use_id,
        )
        label = "Ignore repair" if ignore else "Stop ignoring repair"
        _present(change, f"Repair: {change.payload['title']}", items=[highlight(label)])
        return await self._stage(session_id, change)

    # --- apply / revert ----------------------------------------------------

    async def _apply_registry_change(self, change: PendingChange) -> dict[str, Any]:
        p = change.payload
        kind = change.kind
        try:
            if kind == "device_update":
                return self._apply_device(p)
            if kind == "config_entry_action":
                return await self._apply_config_entry(p)
            if kind == "repair_ignore":
                ir.async_get(self.hass).async_ignore(p["domain"], p["issue_id"], p["ignore"])
                return {
                    "ok": True,
                    "_undo": {"type": "repair", "domain": p["domain"],
                              "issue_id": p["issue_id"], "ignore": not p["ignore"]},
                }
            name, op = kind.rsplit("_", 1)
            reg = _registry(self.hass, name)
            if op == "create":
                fields = dict(p["fields"])
                item = reg.async_create(fields.pop("name"), **_to_kwargs(fields))
                item_id = _item_id(name, item)
                return {
                    "ok": True,
                    f"{name}_id": item_id,
                    "_undo": {"type": "registry", "registry": name, "op": "delete", "item_id": item_id},
                }
            item = _get_item(reg, name, p["item_id"])
            if item is None:
                return {"error": f"{name} no longer exists: {p['item_id']}"}
            if op == "update":
                previous = _item_fields(name, item, p["fields"])
                reg.async_update(p["item_id"], **_to_kwargs(p["fields"]))
                return {
                    "ok": True,
                    "_undo": {"type": "registry", "registry": name, "op": "update",
                              "item_id": p["item_id"], "fields": previous},
                }
            reg.async_delete(p["item_id"])
            return {"ok": True}
        except Exception as err:  # noqa: BLE001
            return {"error": f"Could not apply {kind}: {err}"}

    def _apply_device(self, p: dict[str, Any]) -> dict[str, Any]:
        dev_reg = dr.async_get(self.hass)
        device = dev_reg.async_get(p["device_id"])
        if device is None:
            return {"error": f"Device no longer exists: {p['device_id']}"}
        previous = _device_snapshot(device, p["changes"])
        dev_reg.async_update_device(p["device_id"], **_device_kwargs(p["changes"]))
        return {
            "ok": True,
            "device_id": p["device_id"],
            "_undo": {"type": "device", "device_id": p["device_id"], "changes": previous},
        }

    async def _apply_config_entry(self, p: dict[str, Any]) -> dict[str, Any]:
        entries = self.hass.config_entries
        entry = entries.async_get_entry(p["entry_id"])
        if entry is None:
            return {"error": f"Config entry no longer exists: {p['title']}"}
        action = p["action"]
        if action == "reload":
            ok = await entries.async_reload(entry.entry_id)
            if not ok:
                return {"error": f"Reload of {p['title']} failed (state: {entry.state.value}, {entry.reason or 'no reason given'})"}
            return {"ok": True, "state": entry.state.value}
        disable = action == "disable"
        await entries.async_set_disabled_by(
            entry.entry_id, ConfigEntryDisabler.USER if disable else None
        )
        return {
            "ok": True,
            "state": entry.state.value,
            "_undo": {"type": "config_entry", "entry_id": entry.entry_id, "disabled": not disable},
        }

    async def _revert_registry(self, u: dict[str, Any]) -> dict[str, Any] | None:
        """Undo one of this module's changes; returns an error dict or None."""
        kind = u["type"]
        if kind == "device":
            dev_reg = dr.async_get(self.hass)
            if dev_reg.async_get(u["device_id"]) is None:
                return {"error": "Device no longer exists"}
            dev_reg.async_update_device(u["device_id"], **_device_kwargs(u["changes"]))
        elif kind == "registry":
            name = u["registry"]
            reg = _registry(self.hass, name)
            if _get_item(reg, name, u["item_id"]) is None:
                return {"error": f"{name} no longer exists: {u['item_id']}"}
            if u["op"] == "delete":
                reg.async_delete(u["item_id"])
            else:
                reg.async_update(u["item_id"], **_to_kwargs(u["fields"]))
        elif kind == "config_entry":
            if self.hass.config_entries.async_get_entry(u["entry_id"]) is None:
                return {"error": "Config entry no longer exists"}
            await self.hass.config_entries.async_set_disabled_by(
                u["entry_id"], ConfigEntryDisabler.USER if u["disabled"] else None
            )
        elif kind == "repair":
            ir.async_get(self.hass).async_ignore(u["domain"], u["issue_id"], u["ignore"])
        return None
