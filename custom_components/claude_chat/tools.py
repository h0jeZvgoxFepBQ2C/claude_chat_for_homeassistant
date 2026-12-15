"""Tools that Claude can call to inspect and modify Home Assistant.

Read-only tools return data directly; propose_* tools only stage a
PendingChange that the user approves in the UI (see apply_pending_change).
Registry / config-entry / repairs tools live in registry_tools.py, dashboard
create / rename / delete in dashboard_tools.py, Supervisor
apps in app_tools.py and HACS in hacs_tools.py.
"""
from __future__ import annotations

import copy
import difflib
import json
import logging
import os
import tempfile
import time
import uuid
from datetime import timedelta
from typing import Any

import yaml as yaml_lib
from homeassistant.components.lovelace.const import ConfigNotFound
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from . import change_summary
from .app_tools import (
    APP_KINDS,
    APP_TOOL_DEFINITIONS,
    APP_UNDO_TYPES,
    AppToolsMixin,
    app_target_key,
    apps_available,
)
from .change_summary import present as _present
from .dashboard_tools import (
    DASHBOARD_KINDS,
    DASHBOARD_TOOL_DEFINITIONS,
    DASHBOARD_UNDO_TYPES,
    DashboardToolsMixin,
    dashboard_target_key,
)
from .hacs_tools import (
    HACS_KINDS,
    HACS_TOOL_DEFINITIONS,
    HACS_UNDO_TYPES,
    HacsToolsMixin,
    hacs_available,
    hacs_target_key,
)
from .registry_tools import (
    REGISTRY_KINDS,
    REGISTRY_TOOL_DEFINITIONS,
    REGISTRY_UNDO_TYPES,
    RegistryToolsMixin,
    registry_target_key,
)
from .storage import PendingChange, SessionStore

_LOGGER = logging.getLogger(__name__)

# Helper domains manageable through their storage collections (the same
# mechanism the HA "Helpers" UI uses).
HELPER_DOMAINS = (
    "input_boolean",
    "input_number",
    "input_text",
    "input_select",
    "input_datetime",
    "input_button",
    "counter",
    "timer",
    "schedule",
    "zone",
    "person",
)


# Caps for read tools whose output can get huge. Tool results stay in the
# session history and are re-sent with every later request, so one oversized
# result keeps costing tokens for the rest of the chat. Config getters
# (get_dashboard, get_automation, …) are deliberately NOT capped: Claude edits
# based on them, and a truncated config would lose data on write.
ENTITY_LIST_LIMIT = 50
HISTORY_LIMIT = 200
FILE_CHUNK_CHARS = 40_000
MAX_STR_CHARS = 1_000
MAX_LIST_ITEMS = 50


def _target_key(change: PendingChange) -> str:
    """A stable key identifying *what resource* a pending change targets.

    Pending changes with the same target supersede each other — only the
    latest one is kept. Mirrors the frontend's targetKeyFor in
    claude-chat-panel.js so backend and UI agree.
    """
    p = change.payload or {}
    kind = change.kind
    for module_key in (
        registry_target_key, dashboard_target_key, app_target_key, hacs_target_key
    ):
        key = module_key(change)
        if key is not None:
            return key
    if kind == "dashboard_update":
        return f"dashboard:{p.get('url_path', '')}"
    if kind in ("automation_update", "automation_delete"):
        return f"automation:{p.get('automation_id', '')}"
    if kind == "automation_create":
        config = p.get("config") or {}
        return f"automation_create:{config.get('alias', change.id)}"
    if kind in ("script_create", "script_update", "script_delete"):
        return f"script:{p.get('script_id', '')}"
    if kind == "scene_create":
        config = p.get("config") or {}
        return f"scene_create:{config.get('name', change.id)}"
    if kind in ("scene_update", "scene_delete"):
        return f"scene:{p.get('scene_id', '')}"
    if kind in ("entity_update", "entity_remove"):
        return f"entity:{p.get('entity_id', '')}"
    if kind == "helper_create":
        config = p.get("config") or {}
        return f"helper_create:{p.get('domain')}:{config.get('name', change.id)}"
    if kind in ("helper_update", "helper_delete"):
        return f"helper:{p.get('entity_id', '')}"
    if kind == "file_write":
        return f"file:{p.get('path', '')}"
    if kind == "resource_add":
        return f"resource:{p.get('url', '')}"
    if kind == "service_call":
        target_json = json.dumps(p.get("target") or {}, sort_keys=True)
        return f"service:{p.get('domain')}.{p.get('service')}:{target_json}"
    return change.id


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_entities",
        "description": (
            "List Home Assistant entities. Filter by domain (one or a comma "
            "list like 'light,switch'), area, label, and/or search: every "
            "word must appear in the entity_id, friendly name or area name "
            "(e.g. 'küche temp'). Use filters to keep results small — "
            "unfiltered results can be hundreds of entities. "
            "`total` tells how many matched; if truncated, refine the filters "
            "rather than raising the limit."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "HA domain filter, comma-separated for several (e.g. 'sensor' or 'light,switch')"},
                "area": {"type": "string", "description": "Area name filter"},
                "label": {"type": "string", "description": "Filter by label (case-insensitive)"},
                "search": {"type": "string", "description": "Words that must all appear in entity_id, friendly name or area (case-insensitive)"},
                "limit": {"type": "integer", "default": ENTITY_LIST_LIMIT},
            },
        },
    },
    {
        "name": "get_entity",
        "description": "Get the full state and attributes for a single entity.",
        "input_schema": {
            "type": "object",
            "properties": {"entity_id": {"type": "string"}},
            "required": ["entity_id"],
        },
    },
    {
        "name": "list_areas",
        "description": "List Home Assistant areas with their IDs and names.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_dashboards",
        "description": (
            "List Lovelace dashboards: url_path, title, icon, mode, "
            "show_in_sidebar, require_admin, and whether it has a stored "
            "config. If has_stored_config is false the dashboard is "
            "auto-generated; you can still propose an update — the first save "
            "creates it. New dashboards: propose_dashboard_create."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_dashboard",
        "description": (
            "Fetch a Lovelace dashboard config by url_path. "
            "Use summary=true first to see view titles and card counts cheaply; "
            "only fetch the full config when you need to modify it. "
            "Use 'lovelace' for the default dashboard."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url_path": {"type": "string", "default": "lovelace"},
                "summary": {"type": "boolean", "default": False, "description": "Return only view titles and card counts instead of the full config"},
            },
        },
    },
    {
        "name": "get_dashboard_view",
        "description": (
            "Fetch a single view from a Lovelace dashboard by its path. "
            "Much cheaper than get_dashboard for large dashboards. "
            "Use get_dashboard(summary=true) first to discover view paths."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url_path": {"type": "string", "default": "lovelace"},
                "view_path": {"type": "string", "description": "Path of the view or its index as a string ('0', '1', …) — use the view_path from get_dashboard(summary=true)"},
            },
            "required": ["view_path"],
        },
    },
    {
        "name": "list_lovelace_resources",
        "description": (
            "List custom Lovelace cards/modules installed on this HA. "
            "Use this to discover whether you can use cards like "
            "mushroom-card, mini-graph-card, button-card, etc. Returns "
            "url, type, and id for each resource. If empty, only stock "
            "cards are available."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_automations",
        "description": (
            "List automations defined in HA. Returns entity_id, automation_id, "
            "name, state (on/off), area, and labels. "
            "Filter with `search` (name), `area` (area name), or `label`. "
            "Call get_automation for the full config of a specific automation."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "description": "Keyword to filter by automation name (case-insensitive)"},
                "area": {"type": "string", "description": "Filter by area name"},
                "label": {"type": "string", "description": "Filter by label (case-insensitive)"},
            },
        },
    },
    {
        "name": "list_automation_traces",
        "description": (
            "List recent execution traces of an automation. Each entry shows "
            "when it ran, whether it succeeded, the triggering event, and "
            "whether all conditions passed. Use get_automation_trace for "
            "the full step-by-step detail of a specific run."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "automation_id": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
            },
            "required": ["automation_id"],
        },
    },
    {
        "name": "get_automation_trace",
        "description": (
            "Get the step-by-step trace of one automation execution: "
            "triggers, conditions (pass/fail), actions (timing, outputs), "
            "and any errors. Use this to debug why an automation behaved a "
            "certain way. The automation config is omitted (use get_automation "
            "if you need it)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "automation_id": {"type": "string"},
                "run_id": {"type": "string"},
            },
            "required": ["automation_id", "run_id"],
        },
    },
    {
        "name": "list_repairs",
        "description": (
            "List open Repairs issues (Settings → Repairs), including those "
            "raised by Spook and other integrations: unknown entities/areas/"
            "services referenced in automations, scripts, scenes, dashboards "
            "and helpers, deprecations, config problems, etc. Each entry has "
            "the resolved title and description (with the concrete offending "
            "entity IDs etc.), severity, source domain and creation time. "
            "Ignored issues are skipped unless include_ignored=true."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "domain": {
                    "type": "string",
                    "description": "Only issues from this integration (e.g. 'spook')",
                },
                "include_ignored": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "list_scenes",
        "description": (
            "List scenes with their entity_id, scene_id (needed for "
            "get_scene / propose_scene_*), name and the entities they set. "
            "editable=false means the scene isn't from scenes.yaml (e.g. "
            "YAML package or integration-provided) and can't be changed here."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_scene",
        "description": (
            "Fetch a scene's full config from scenes.yaml by scene_id. Use "
            "before propose_scene_update so you don't drop entities."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"scene_id": {"type": "string"}},
            "required": ["scene_id"],
        },
    },
    {
        "name": "propose_scene_create",
        "description": (
            "Propose creating a scene. Stages a pending change for user "
            "approval; on approve it's added to scenes.yaml and scene.reload "
            "is called. Requires `scene: !include scenes.yaml` in "
            "configuration.yaml (the HA default). config: {name, icon?, "
            "entities: {<entity_id>: <state string> | {state: ..., "
            "<attribute>: ...}}} — e.g. {'light.sofa': {'state': 'on', "
            "'brightness': 120}, 'media_player.tv': 'off'}."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "config": {"type": "object"},
                "summary": {"type": "string"},
            },
            "required": ["config", "summary"],
        },
    },
    {
        "name": "propose_scene_update",
        "description": (
            "Propose replacing a scene's config by scene_id. Send the COMPLETE "
            "new config (fetch it with get_scene first) — omitted entities "
            "are removed from the scene. Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "scene_id": {"type": "string"},
                "config": {"type": "object"},
                "summary": {"type": "string"},
            },
            "required": ["scene_id", "config", "summary"],
        },
    },
    {
        "name": "propose_scene_delete",
        "description": "Propose deleting a scene from scenes.yaml by scene_id. Stages for user approval.",
        "input_schema": {
            "type": "object",
            "properties": {
                "scene_id": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["scene_id", "summary"],
        },
    },
    {
        "name": "get_error_log",
        "description": (
            "Read Home Assistant's system log (Settings → System → Logs): "
            "recent errors and warnings from integrations, automations and "
            "core, newest first, with logger name, message, occurrence count "
            "and the end of the traceback. Deduplicated and in-memory since "
            "the last HA start. Use it for 'why doesn't X work', devices "
            "dropping offline, failing integrations, etc."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "levels": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"]},
                    "description": "Default: CRITICAL, ERROR, WARNING",
                },
                "search": {
                    "type": "string",
                    "description": "Case-insensitive filter on logger, message, source and traceback (e.g. an integration domain or entity_id)",
                },
                "limit": {"type": "integer", "default": 30},
            },
        },
    },
    {
        "name": "list_labels",
        "description": "List label registry entries (label_id, name). Use the label_id with propose_entity_update.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_orphaned_entities",
        "description": (
            "Find entity registry entries that look stale: their integration "
            "or config entry was removed, or the integration no longer "
            "provides them (shown as 'restored'/unavailable in HA). Entities "
            "whose integration merely failed to load are listed with "
            "removable=false — fix the integration instead. Typical source "
            "of Spook's 'unknown entity' repairs."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "propose_entity_update",
        "description": (
            "Propose changing an entity's registry settings — the same "
            "fields as the entity settings dialog. Pass only the fields to "
            "change: name (display name; null resets to the integration's "
            "default), icon (null resets), area_id (null clears; see "
            "list_areas), labels (full list of label_ids; see list_labels), "
            "disabled (bool), hidden (bool), new_entity_id (same domain), "
            "aliases (full list of extra names for Assist/voice), "
            "assist_exposed (bool — expose to the Assist voice assistant). "
            "WARNING on new_entity_id: automations, scripts, scenes and "
            "dashboards referencing the old entity_id are NOT updated "
            "automatically — find them and stage the matching updates too. "
            "Only entities with a unique_id (in the entity registry) can be "
            "edited. Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string"},
                "name": {"type": ["string", "null"]},
                "icon": {"type": ["string", "null"]},
                "area_id": {"type": ["string", "null"]},
                "labels": {"type": "array", "items": {"type": "string"}},
                "disabled": {"type": "boolean"},
                "hidden": {"type": "boolean"},
                "new_entity_id": {"type": "string"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "assist_exposed": {"type": "boolean"},
                "summary": {"type": "string"},
            },
            "required": ["entity_id", "summary"],
        },
    },
    {
        "name": "propose_entity_remove",
        "description": (
            "Propose removing a stale entity from the entity registry. Only "
            "allowed for entities list_orphaned_entities reports as "
            "removable — for live entities propose_entity_update with "
            "disabled=true instead. Cannot be undone. Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["entity_id", "summary"],
        },
    },
    {
        "name": "get_state_history",
        "description": (
            "Get recent state changes for an entity (last N hours). Returns "
            "timestamps and states. Useful to see when sensors changed, "
            "when automations triggered, when devices went offline, etc. "
            "At most `limit` events are returned; busier entities are evenly "
            "sampled (first and last kept) plus min/max/avg for numeric "
            "states — narrow `hours` for full detail."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string"},
                "hours": {"type": "integer", "default": 24},
                "limit": {"type": "integer", "default": HISTORY_LIMIT},
            },
            "required": ["entity_id"],
        },
    },
    {
        "name": "list_services",
        "description": (
            "List HA services — returns domain, service name, and a one-line "
            "description only. Use `domain` and/or `search` to narrow results "
            "(without filters the result can be thousands of entries). "
            "Call get_service for the full parameter details of a specific service."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "description": "Filter by service domain"},
                "search": {"type": "string", "description": "Keyword to search in domain, service name, and description"},
                "limit": {"type": "integer", "default": 100, "description": "Max services to return"},
            },
        },
    },
    {
        "name": "get_service",
        "description": (
            "Get full details for a single HA service: description, all accepted "
            "fields with types, descriptions, and examples. Use this after "
            "list_services to understand exactly what parameters a service expects."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "service": {"type": "string"},
            },
            "required": ["domain", "service"],
        },
    },
    {
        "name": "propose_dashboard_update",
        "description": (
            "Propose a new full Lovelace dashboard config. This does NOT apply "
            "immediately — it stages a pending change that the user reviews "
            "and approves in the chat UI. Always fetch the current dashboard "
            "with get_dashboard first, then send the complete modified config. "
            "Pass the original config you fetched as `current_config` so the "
            "diff can be generated without an extra storage round-trip."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url_path": {"type": "string", "default": "lovelace"},
                "current_config": {"type": "object", "description": "The config you fetched with get_dashboard — used for diff generation, avoids a second fetch"},
                "new_config": {"type": "object"},
                "summary": {"type": "string"},
            },
            "required": ["new_config", "summary"],
        },
    },
    {
        "name": "propose_dashboard_view_update",
        "description": (
            "Propose updating a single view in a Lovelace dashboard. "
            "Use this instead of propose_dashboard_update when the dashboard "
            "is large — it only requires the new config for one view, not the "
            "whole dashboard (avoids output-token limits). "
            "Use get_dashboard(summary=true) to find view paths, then "
            "get_dashboard_view to fetch the current view before modifying it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url_path": {"type": "string", "default": "lovelace"},
                "view_path": {"type": "string", "description": "Path of the view (e.g. 'home') or its index as a string ('0', '1', …) for views with no explicit path — use the view_path from get_dashboard(summary=true)"},
                "new_view": {"type": "object", "description": "Complete new config for this single view"},
                "summary": {"type": "string"},
            },
            "required": ["view_path", "new_view", "summary"],
        },
    },
    {
        "name": "propose_automation_create",
        "description": (
            "Propose creating a new automation. Stages a pending change for "
            "user approval. On approve, the automation is appended to "
            "automations.yaml and automation.reload is called. Requires that "
            "the user's configuration.yaml has `automation: !include "
            "automations.yaml` (the HA default). Build `config` as a dict "
            "with keys: alias, description, trigger, condition, action, mode. "
            "Prefer entity-based triggers, conditions and actions (`state` / "
            "`numeric_state` triggers with `entity_id`, actions with "
            "`target: {entity_id: …}`) over `device` triggers/actions with a "
            "device_id; use device triggers only when no entity exists for "
            "it (e.g. some remote button events). Keep an existing item's "
            "device-based parts unless the user asks to change them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "config": {
                    "type": "object",
                    "description": "Automation config dict (alias, trigger, action, …)",
                },
                "summary": {"type": "string"},
            },
            "required": ["config", "summary"],
        },
    },
    {
        "name": "propose_automation_update",
        "description": (
            "Propose updating an existing automation by its automation_id "
            "(found via list_automations). Sends the complete new config — "
            "fetch the existing one first so you don't accidentally drop "
            "fields. Stages for user approval. "
            "Prefer entity-based triggers, conditions and actions (`state` / "
            "`numeric_state` triggers with `entity_id`, actions with "
            "`target: {entity_id: …}`) over `device` triggers/actions with a "
            "device_id; use device triggers only when no entity exists for "
            "it (e.g. some remote button events). Keep an existing item's "
            "device-based parts unless the user asks to change them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "automation_id": {"type": "string"},
                "config": {"type": "object"},
                "summary": {"type": "string"},
            },
            "required": ["automation_id", "config", "summary"],
        },
    },
    {
        "name": "propose_automation_delete",
        "description": (
            "Propose deleting an automation. Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "automation_id": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["automation_id", "summary"],
        },
    },
    {
        "name": "get_automation",
        "description": (
            "Fetch the full config of an automation by automation_id. Use "
            "before propose_automation_update to get the current state."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"automation_id": {"type": "string"}},
            "required": ["automation_id"],
        },
    },
    {
        "name": "get_script",
        "description": (
            "Fetch the full config of a script from scripts.yaml by its "
            "script_id (the part of the entity_id after 'script.'). Use "
            "before propose_script_update so you don't drop fields. "
            "Use list_entities(domain='script') to discover scripts."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"script_id": {"type": "string"}},
            "required": ["script_id"],
        },
    },
    {
        "name": "propose_script_create",
        "description": (
            "Propose creating a new script. Stages a pending change for user "
            "approval. On approve, the script is added to scripts.yaml and "
            "script.reload is called. Requires `script: !include scripts.yaml` "
            "in configuration.yaml (the HA default). Pick a short snake_case "
            "script_id (becomes entity_id script.<script_id>) and build "
            "`config` as a dict with keys like: alias, description, sequence, "
            "mode, icon. "
            "Prefer entity-based triggers, conditions and actions (`state` / "
            "`numeric_state` triggers with `entity_id`, actions with "
            "`target: {entity_id: …}`) over `device` triggers/actions with a "
            "device_id; use device triggers only when no entity exists for "
            "it (e.g. some remote button events). Keep an existing item's "
            "device-based parts unless the user asks to change them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "script_id": {"type": "string", "description": "snake_case id, becomes script.<script_id>"},
                "config": {"type": "object", "description": "Script config dict (alias, sequence, mode, …)"},
                "summary": {"type": "string"},
            },
            "required": ["script_id", "config", "summary"],
        },
    },
    {
        "name": "propose_script_update",
        "description": (
            "Propose replacing an existing script's config by script_id. "
            "Sends the complete new config — fetch the current one with "
            "get_script first so you don't accidentally drop fields. "
            "Stages for user approval. "
            "Prefer entity-based triggers, conditions and actions (`state` / "
            "`numeric_state` triggers with `entity_id`, actions with "
            "`target: {entity_id: …}`) over `device` triggers/actions with a "
            "device_id; use device triggers only when no entity exists for "
            "it (e.g. some remote button events). Keep an existing item's "
            "device-based parts unless the user asks to change them."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "script_id": {"type": "string"},
                "config": {"type": "object"},
                "summary": {"type": "string"},
            },
            "required": ["script_id", "config", "summary"],
        },
    },
    {
        "name": "propose_script_delete",
        "description": "Propose deleting a script. Stages for user approval.",
        "input_schema": {
            "type": "object",
            "properties": {
                "script_id": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["script_id", "summary"],
        },
    },
    {
        "name": "get_helper",
        "description": (
            "Fetch the stored config of a UI-managed input helper "
            "(input_boolean, input_number, input_text, input_select, "
            "input_datetime, input_button, counter, timer, schedule) by entity_id. Use before "
            "propose_helper_update. Errors for YAML-defined helpers — those "
            "can't be edited here."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"entity_id": {"type": "string"}},
            "required": ["entity_id"],
        },
    },
    {
        "name": "propose_helper_create",
        "description": (
            "Propose creating a helper. Stages a pending change for "
            "user approval; on approve it's created via HA's storage "
            "collection (same as the Helpers UI) and takes effect "
            "immediately — no reload or restart needed. Fields per domain: "
            "input_boolean: name, icon, initial(bool). "
            "input_number: name, min, max (required), step, initial, "
            "unit_of_measurement, mode('slider'|'box'), icon. "
            "input_text: name, min, max, initial, pattern, "
            "mode('text'|'password'), unit_of_measurement, icon. "
            "input_select: name, options (required, list of strings), "
            "initial, icon. "
            "input_datetime: name, has_date(bool), has_time(bool), initial, "
            "icon. input_button: name, icon. "
            "counter: name, initial(int), step(int), minimum, maximum, "
            "restore(bool), icon. "
            "timer: name, duration('HH:MM:SS'), restore(bool), icon. "
            "schedule: name, icon, and per weekday key (monday … sunday) a "
            "list of {from: 'HH:MM:SS', to: 'HH:MM:SS'} non-overlapping "
            "time ranges when the schedule is on (to may be '24:00:00'). "
            "zone: name, latitude, longitude, radius (m), passive(bool), "
            "icon. person: name, user_id, device_trackers (list of "
            "device_tracker entity_ids), picture."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "enum": list(HELPER_DOMAINS)},
                "config": {"type": "object", "description": "Helper config; must include `name`"},
                "summary": {"type": "string"},
            },
            "required": ["domain", "config", "summary"],
        },
    },
    {
        "name": "propose_helper_update",
        "description": (
            "Propose replacing the config of a UI-managed input helper by "
            "entity_id. Send the COMPLETE new config (same fields as "
            "propose_helper_create) — omitted fields are removed. Fetch the "
            "current config with get_helper first. Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string"},
                "config": {"type": "object"},
                "summary": {"type": "string"},
            },
            "required": ["entity_id", "config", "summary"],
        },
    },
    {
        "name": "propose_helper_delete",
        "description": (
            "Propose deleting a UI-managed input helper by entity_id. "
            "Stages for user approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["entity_id", "summary"],
        },
    },
    {
        "name": "list_files",
        "description": (
            "List files in the config/www folder (served by HA at /local/...). "
            "Returns relative paths and sizes. Use this to see which local "
            "assets (custom card JS, images, …) exist."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_file",
        "description": (
            "Read a text file from the config/www folder. Path is relative "
            "to www/ (e.g. 'my-card.js' or a '/local/my-card.js' URL). "
            "Only files inside www/ are accessible. Large files come in "
            "chunks of max_chars: if `truncated` is true, call again with "
            "offset=next_offset — read every chunk before proposing a "
            "rewrite of the file."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer", "default": 0},
                "max_chars": {"type": "integer", "default": FILE_CHUNK_CHARS},
            },
            "required": ["path"],
        },
    },
    {
        "name": "propose_file_write",
        "description": (
            "Propose creating or overwriting a text file inside config/www "
            "(and ONLY there — HA serves it at /local/<path>). Stages a "
            "pending change with a diff for user approval. Typical use: "
            "write a small custom Lovelace card/module as JS, then "
            "propose_resource_add with url '/local/<path>'. You cannot "
            "download files from the internet — only write content you "
            "author yourself."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to www/, e.g. 'claude/my-card.js' (subfolders are created)"},
                "content": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["path", "content", "summary"],
        },
    },
    {
        "name": "propose_resource_add",
        "description": (
            "Propose registering a Lovelace resource (custom card/module) so "
            "dashboards can use it. Stages for user approval; applies "
            "immediately on approve (users may need a browser refresh). "
            "Only works when Lovelace is in storage mode (the default). "
            "Check list_lovelace_resources first to avoid duplicates."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "e.g. '/local/my-card.js'"},
                "res_type": {"type": "string", "enum": ["module", "js", "css", "html"], "description": "'module' for modern ES-module cards (almost always right)"},
                "summary": {"type": "string"},
            },
            "required": ["url", "res_type", "summary"],
        },
    },
    {
        "name": "propose_service_call",
        "description": (
            "Propose calling a Home Assistant service (e.g. light.turn_on, "
            "automation.trigger). Stages a pending change for user approval. "
            "Use homeassistant__search_actions (or list_services, whichever "
            "is available) to discover what's available."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "service": {"type": "string"},
                "service_data": {"type": "object", "description": "Service data payload"},
                "target": {
                    "type": "object",
                    "description": "Optional target with entity_id/area_id/device_id",
                },
                "summary": {"type": "string"},
            },
            "required": ["domain", "service", "summary"],
        },
    },
]


TOOL_DEFINITIONS += DASHBOARD_TOOL_DEFINITIONS + REGISTRY_TOOL_DEFINITIONS


def tool_definitions(
    hass: HomeAssistant, hidden: set[str] | frozenset[str] = frozenset()
) -> list[dict[str, Any]]:
    """All tools for this install: app / HACS tools only when the
    Supervisor (hassio) / HACS is loaded — no tokens spent otherwise.
    `hidden`: our tools replaced by Home Assistant's own (ha_llm_tools)."""
    tools = [t for t in TOOL_DEFINITIONS if t["name"] not in hidden]
    if apps_available(hass):
        tools += APP_TOOL_DEFINITIONS
    if hacs_available(hass):
        tools += HACS_TOOL_DEFINITIONS
    return tools


class ToolRegistry(
    RegistryToolsMixin, DashboardToolsMixin, AppToolsMixin, HacsToolsMixin
):
    """Dispatches tool calls from Claude to async Python implementations."""

    def __init__(self, hass: HomeAssistant, store: SessionStore) -> None:
        self.hass = hass
        self.store = store

    async def _add_pending_supersede(
        self, session_id: str, change: PendingChange
    ) -> None:
        """Add a pending change, dropping earlier *still-pending* ones with
        the same target. Accepted / rejected history entries are kept so
        the conversation transcript stays complete.
        """
        session = self.store.get(session_id)
        if session is not None:
            new_key = _target_key(change)
            stale = [
                c.id
                for c in session.pending_changes
                if c.status == "pending" and _target_key(c) == new_key
            ]
            for cid in stale:
                await self.store.remove_pending(session_id, cid)
        await self.store.add_pending(session_id, change)

    async def call(
        self,
        name: str,
        arguments: dict[str, Any],
        session_id: str,
        tool_use_id: str | None = None,
    ) -> dict[str, Any]:
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"error": f"Unknown tool: {name}"}
        try:
            return await handler(arguments, session_id, tool_use_id)
        except Exception as err:  # noqa: BLE001
            _LOGGER.exception("Tool %s failed", name)
            return {"error": str(err)}

    # --- read-only tools -------------------------------------------------

    async def _tool_list_entities(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        domains = {d.strip() for d in (args.get("domain") or "").split(",") if d.strip()}
        area_filter = args.get("area")
        label_filter = (args.get("label") or "").lower()
        terms = (args.get("search") or "").lower().split()
        limit = int(args.get("limit", ENTITY_LIST_LIMIT))

        ent_reg = er.async_get(self.hass)
        area_reg = ar.async_get(self.hass)
        area_id_by_name = {a.name.lower(): a.id for a in area_reg.async_list_areas()}
        target_area_id = (
            area_id_by_name.get(area_filter.lower()) if area_filter else None
        )

        results = []
        total = 0
        for state in self.hass.states.async_all():
            if domains and state.domain not in domains:
                continue
            entry = ent_reg.async_get(state.entity_id)
            entity_area_id = _entity_area_id(self.hass, entry)
            if target_area_id and entity_area_id != target_area_id:
                continue
            if label_filter and label_filter not in {lbl.lower() for lbl in (entry.labels if entry else set())}:
                continue
            area_name = None
            if entity_area_id:
                area = area_reg.async_get_area(entity_area_id)
                area_name = area.name if area else None
            if terms:
                hay = f"{state.entity_id} {state.name} {area_name or ''}".lower()
                if not all(t in hay for t in terms):
                    continue
            total += 1
            if len(results) >= limit:
                continue  # keep counting so `total` is accurate
            results.append(
                {
                    "entity_id": state.entity_id,
                    "name": state.name,
                    "state": state.state,
                    "area": area_name,
                }
            )
        return {"entities": results, "total": total, "truncated": total > len(results)}

    async def _tool_get_entity(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        entity_id = args["entity_id"]
        state = self.hass.states.get(entity_id)
        if state is None:
            return {"error": f"Entity not found: {entity_id}"}
        return {
            "entity_id": state.entity_id,
            "state": state.state,
            "attributes": _cap_json(dict(state.attributes)),
            "last_changed": state.last_changed.isoformat(),
            "last_updated": state.last_updated.isoformat(),
        }

    async def _tool_list_areas(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        area_reg = ar.async_get(self.hass)
        return {
            "areas": [
                {"id": a.id, "name": a.name} for a in area_reg.async_list_areas()
            ]
        }

    # --- dashboard tools -------------------------------------------------

    async def _tool_list_dashboards(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        dashboards = self._lovelace_dashboards()
        result = []
        for url_path, info in dashboards.items():
            stored = await self._has_stored_config(info["store"])
            meta = getattr(info["store"], "config", None) or {}
            result.append(
                {
                    "url_path": url_path,
                    "title": info["title"],
                    "icon": meta.get("icon"),
                    "mode": info["mode"],
                    "show_in_sidebar": meta.get("show_in_sidebar", True),
                    "require_admin": meta.get("require_admin", False),
                    "editable": info["mode"] == "storage",
                    "has_stored_config": stored,
                }
            )
        return {"dashboards": result}

    async def _tool_get_dashboard(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        url_path = args.get("url_path", "lovelace")
        config = await self._load_dashboard_config(url_path)
        if config is None:
            return {"error": f"Dashboard not found: {url_path}"}
        if args.get("summary"):
            return {"url_path": url_path, "summary": _dashboard_summary(config)}
        return {"url_path": url_path, "config": config}

    async def _tool_get_dashboard_view(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        url_path = args.get("url_path", "lovelace")
        # Claude sometimes sends the index as a number; normalise to str.
        view_path = str(args["view_path"])
        config = await self._load_dashboard_config(url_path)
        if config is None:
            return {"error": f"Dashboard not found: {url_path}"}
        idx, view = _find_view(config.get("views", []), view_path)
        if view is None:
            available = _dashboard_summary(config)
            return {"error": f"View not found: {view_path!r}", "available_views": available}
        return {"url_path": url_path, "view_path": view_path, "view": view}


    async def _tool_propose_dashboard_update(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        url_path = args.get("url_path", "lovelace")
        new_config = args["new_config"]
        summary = args["summary"]

        dashboards = self._lovelace_dashboards()
        info = dashboards.get(url_path)
        if not info:
            return {"error": f"Dashboard not found: {url_path}"}
        if info["mode"] != "storage":
            return {
                "error": (
                    f"Dashboard '{url_path}' is in {info['mode']} mode and "
                    "cannot be edited programmatically."
                )
            }

        # Use the config Claude already fetched if provided; only fall back to
        # a storage reload when it's absent (e.g. direct API calls in tests).
        current_config = args.get("current_config")
        if current_config is None:
            current_config = await self._load_dashboard_config(url_path) or {}
        diff = _format_diff(current_config, new_config)
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="dashboard_update",
            summary=summary,
            payload={"url_path": url_path, "new_config": new_config},
            diff=diff,
            source_tool_use_id=tool_use_id,
        )
        _present(
            change,
            _dashboard_title(url_path, info, current_config),
            old=current_config,
            new=new_config,
            name_for=self._entity_name,
        )
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": summary,
            "status": "awaiting_user_approval",
        }

    async def _tool_propose_dashboard_view_update(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        url_path = args.get("url_path", "lovelace")
        # Normalise int indexes to str so the stored payload is stable.
        view_path = str(args["view_path"])
        new_view = args["new_view"]
        summary = args["summary"]

        dashboards = self._lovelace_dashboards()
        info = dashboards.get(url_path)
        if not info:
            return {"error": f"Dashboard not found: {url_path}"}
        if info["mode"] != "storage":
            return {"error": f"Dashboard '{url_path}' is in {info['mode']} mode and cannot be edited programmatically."}

        current = await self._load_dashboard_config(url_path) or {}
        views = list(current.get("views", []))
        idx, old_view = _find_view(views, view_path)
        if idx is None:
            return {"error": f"View not found: {view_path!r}", "available_views": _dashboard_summary(current)}

        new_full_config = {**current, "views": views[:idx] + [new_view] + views[idx + 1:]}
        diff = _format_diff(current, new_full_config)
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="dashboard_update",
            summary=summary,
            # Store view_path + new_view so apply_pending_change can re-merge
            # against the live config at approval time, preserving any changes
            # to other views that happened between proposal and approval.
            payload={
                "url_path": url_path,
                "view_path": view_path,
                "new_view": new_view,
                # new_config is still included for the diff display in the UI.
                "new_config": new_full_config,
            },
            diff=diff,
            source_tool_use_id=tool_use_id,
        )
        _present(
            change,
            f"{_dashboard_title(url_path, info, current)} › {_view_title(new_view, old_view, idx)}",
            old=old_view,
            new=new_view,
            name_for=self._entity_name,
        )
        change.diff_yaml = change_summary.yaml_diff(current, new_full_config)
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": summary,
            "status": "awaiting_user_approval",
        }

    async def _tool_list_lovelace_resources(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        lovelace_data = self.hass.data.get("lovelace")
        if lovelace_data is None:
            return {"resources": []}
        resources = getattr(lovelace_data, "resources", None)
        if resources is None:
            return {"resources": []}
        items = list(resources.async_items()) if hasattr(resources, "async_items") else []
        return {
            "resources": [
                {"id": i.get("id"), "url": i.get("url"), "type": i.get("res_type")}
                for i in items
            ]
        }

    async def _tool_list_automations(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        search = (args.get("search") or "").lower()
        area_filter = (args.get("area") or "").lower()
        label_filter = (args.get("label") or "").lower()

        ent_reg = er.async_get(self.hass)
        area_reg = ar.async_get(self.hass)
        area_id_by_name = {a.name.lower(): a.id for a in area_reg.async_list_areas()}

        result = []
        for state in self.hass.states.async_all("automation"):
            if search and search not in state.name.lower():
                continue
            entry = ent_reg.async_get(state.entity_id)
            entity_area_id = entry.area_id if entry else None
            entity_labels = {lbl.lower() for lbl in (entry.labels if entry else set())}

            if area_filter:
                target_area_id = area_id_by_name.get(area_filter)
                if entity_area_id != target_area_id:
                    continue
            if label_filter and label_filter not in entity_labels:
                continue

            area_name = None
            if entity_area_id:
                area_obj = area_reg.async_get_area(entity_area_id)
                area_name = area_obj.name if area_obj else None

            result.append(
                {
                    "entity_id": state.entity_id,
                    "automation_id": _str_or_none(state.attributes.get("id")),
                    "name": state.name,
                    "state": state.state,
                    "area": area_name,
                    "labels": sorted(entry.labels) if entry else [],
                }
            )
        return {"automations": result}

    async def _tool_list_automation_traces(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        automation_id = str(args["automation_id"])
        limit = int(args.get("limit", 10))
        try:
            from homeassistant.components.trace.const import DATA_TRACE
        except ImportError:
            return {"error": "Trace component not available in this HA version"}
        all_traces = self.hass.data.get(DATA_TRACE)
        if all_traces is None:
            return {"traces": [], "note": "No traces stored yet — has this automation run since HA started?"}
        item_traces = all_traces.get("automation", {}).get(automation_id, {})
        if not item_traces:
            return {
                "traces": [],
                "note": (
                    f"No traces found for automation_id={automation_id}. "
                    "Check the ID via list_automations and confirm the "
                    "automation has fired at least once since HA started."
                ),
            }
        sorted_traces = sorted(
            item_traces.values(),
            key=lambda t: getattr(t, "timestamp_finish", None)
            or getattr(t, "timestamp_start", ""),
            reverse=True,
        )[:limit]
        return {
            "automation_id": automation_id,
            "traces": [t.as_short_dict() for t in sorted_traces],
        }

    async def _tool_get_automation_trace(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        from homeassistant.components.trace.const import DATA_TRACE

        automation_id = str(args["automation_id"])
        run_id = args["run_id"]
        all_traces = self.hass.data.get(DATA_TRACE) or {}
        trace = (
            all_traces.get("automation", {}).get(automation_id, {}).get(run_id)
        )
        if trace is None:
            return {"error": f"Trace not found: {automation_id}/{run_id}"}
        # Use the extended dict but strip the full automation config and
        # blueprint_inputs — they're large and available via get_automation.
        data = trace.as_extended_dict()
        data.pop("config", None)
        data.pop("blueprint_inputs", None)
        return {"trace": _cap_json(data, max_str=500)}

    async def _tool_list_repairs(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        domain_filter = args.get("domain")
        include_ignored = bool(args.get("include_ignored", False))
        issues = [
            i
            for i in ir.async_get(self.hass).issues.values()
            if i.active
            and (include_ignored or i.dismissed_version is None)
            and (not domain_filter or i.domain == domain_filter)
        ]
        domains = {i.domain for i in issues}
        language = self.hass.config.language or "en"
        translations = await async_get_translations(
            self.hass, language, "issues", domains
        )
        if language != "en":
            # Fall back to English for keys the user's language lacks.
            english = await async_get_translations(self.hass, "en", "issues", domains)
            translations = {**english, **translations}

        def render(issue: ir.IssueEntry, part: str) -> str | None:
            if not issue.translation_key:
                return None
            text = translations.get(
                f"component.{issue.domain}.issues.{issue.translation_key}.{part}"
            )
            if text is None:
                return None
            for key, value in (issue.translation_placeholders or {}).items():
                text = text.replace(f"{{{key}}}", str(value))
            return text[:2000]

        result = []
        for i in sorted(issues, key=lambda i: i.created, reverse=True):
            result.append(
                {
                    "domain": i.domain,
                    "issue_id": i.issue_id,
                    "title": render(i, "title") or i.translation_key or i.issue_id,
                    "description": render(i, "description"),
                    "severity": i.severity,
                    "created": i.created.isoformat(),
                    "ignored": i.dismissed_version is not None,
                    "is_fixable": i.is_fixable,
                    "learn_more_url": i.learn_more_url,
                    "placeholders": i.translation_placeholders,
                }
            )
        return {"count": len(result), "repairs": result}

    async def _tool_get_state_history(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.history import (
                state_changes_during_period,
            )
        except ImportError:
            return {"error": "Recorder component not available"}

        entity_id = args["entity_id"]
        hours = int(args.get("hours", 24))
        end = dt_util.utcnow()
        start = end - timedelta(hours=hours)

        rec = get_instance(self.hass)
        states_by_entity = await rec.async_add_executor_job(
            state_changes_during_period,
            self.hass,
            start,
            end,
            entity_id,
            True,  # no_attributes — we only want state changes, not attribute changes
        )
        states = states_by_entity.get(entity_id, [])
        limit = max(2, int(args.get("limit", HISTORY_LIMIT)))
        result: dict[str, Any] = {"entity_id": entity_id, "hours": hours, "count": len(states)}
        numeric = [v for v in (_as_float(s.state) for s in states) if v is not None]
        if len(states) > limit:
            step = (len(states) - 1) / (limit - 1)
            states = [states[round(i * step)] for i in range(limit)]
            result["sampled"] = f"{limit} of {result['count']} events, evenly spaced"
            if numeric:
                result["numeric_summary"] = {
                    "min": min(numeric),
                    "max": max(numeric),
                    "avg": round(sum(numeric) / len(numeric), 3),
                }
        result["events"] = [
            {"timestamp": s.last_changed.isoformat(), "state": s.state} for s in states
        ]
        return result

    async def _tool_get_automation(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        automation_id = str(args["automation_id"])
        path = self.hass.config.path("automations.yaml")
        automations = await self.hass.async_add_executor_job(
            _read_automations_yaml, path
        )
        for a in automations:
            if str(a.get("id")) == str(automation_id):
                return {"automation_id": automation_id, "config": a}
        return {"error": f"Automation not found: {automation_id}"}

    async def _tool_propose_automation_create(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        config = args["config"]
        if not isinstance(config, dict):
            return {"error": "config must be an object"}
        if not _yaml_file_supported(self.hass, "automations.yaml"):
            return {
                "error": (
                    "automations.yaml not in use — your configuration.yaml "
                    "needs `automation: !include automations.yaml` for "
                    "programmatic automation creation."
                )
            }
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="automation_create",
            summary=args["summary"],
            payload={"config": config, "yaml": _yaml_dump(config)},
            diff=None,
            source_tool_use_id=tool_use_id,
        )
        name = _item_name(config, "New automation")
        _present(change, name, items=[change_summary.highlight(f"New automation '{name}'")])
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    async def _tool_propose_automation_update(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        automation_id = str(args["automation_id"])
        new_config = args["config"]
        path = self.hass.config.path("automations.yaml")
        automations = await self.hass.async_add_executor_job(
            _read_automations_yaml, path
        )
        existing = next(
            (a for a in automations if str(a.get("id")) == str(automation_id)), None
        )
        if existing is None:
            return {"error": f"Automation not found: {automation_id}"}
        # Preserve id.
        new_config = {**new_config, "id": automation_id}
        diff = _format_diff(existing, new_config)
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="automation_update",
            summary=args["summary"],
            payload={
                "automation_id": automation_id,
                "config": new_config,
                "yaml": _yaml_dump(new_config),
            },
            diff=diff,
            source_tool_use_id=tool_use_id,
        )
        _present(
            change, _item_name(new_config, automation_id), old=existing, new=new_config,
            name_for=self._entity_name,
        )
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    async def _tool_propose_automation_delete(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        automation_id = str(args["automation_id"])
        path = self.hass.config.path("automations.yaml")
        automations = await self.hass.async_add_executor_job(
            _read_automations_yaml, path
        )
        existing = next(
            (a for a in automations if str(a.get("id")) == str(automation_id)), None
        )
        if existing is None:
            return {"error": f"Automation not found: {automation_id}"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="automation_delete",
            summary=args["summary"],
            payload={
                "automation_id": automation_id,
                "yaml": _yaml_dump(existing),
            },
            diff=None,
            source_tool_use_id=tool_use_id,
        )
        name = _item_name(existing, automation_id)
        _present(change, name, items=[change_summary.highlight(f"Delete automation '{name}'")])
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    # --- scene tools -------------------------------------------------------

    async def _read_scenes(self) -> list[dict[str, Any]]:
        return await self.hass.async_add_executor_job(
            _read_yaml_collection, self.hass.config.path("scenes.yaml"), "list"
        )

    async def _tool_list_scenes(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        stored = {str(sc.get("id")) for sc in await self._read_scenes()}
        result = []
        for state in self.hass.states.async_all("scene"):
            scene_id = _str_or_none(state.attributes.get("id"))
            result.append(
                {
                    "entity_id": state.entity_id,
                    "scene_id": scene_id,
                    "name": state.name,
                    "entities": state.attributes.get("entity_id", []),
                    "editable": scene_id is not None and str(scene_id) in stored,
                }
            )
        return {"scenes": result}

    async def _tool_get_scene(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        scene_id = str(args["scene_id"])
        existing = _yaml_get(await self._read_scenes(), "list", scene_id)
        if existing is None:
            return {"error": f"Scene not found in scenes.yaml: {scene_id}"}
        return {"scene_id": scene_id, "config": existing}

    async def _tool_propose_scene_create(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        config = args["config"]
        if not isinstance(config, dict) or not config.get("name"):
            return {"error": "config must be an object with at least a `name`"}
        if not isinstance(config.get("entities"), dict) or not config["entities"]:
            return {"error": "config.entities must be a non-empty mapping of entity_id → state"}
        if not _yaml_file_supported(self.hass, "scenes.yaml"):
            return {
                "error": (
                    "scenes.yaml not in use — your configuration.yaml needs "
                    "`scene: !include scenes.yaml`."
                )
            }
        scene_id = str(config.get("id") or int(time.time() * 1000))
        config = {"id": scene_id, **{k: v for k, v in config.items() if k != "id"}}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="scene_create",
            summary=args["summary"],
            payload={"scene_id": scene_id, "config": config, "yaml": _yaml_dump(config)},
            source_tool_use_id=tool_use_id,
        )
        name = _item_name(config, scene_id)
        _present(change, name, items=[change_summary.highlight(f"New scene '{name}'")])
        return await self._stage(session_id, change)

    async def _tool_propose_scene_update(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        scene_id = str(args["scene_id"])
        config = args["config"]
        if not isinstance(config, dict):
            return {"error": "config must be an object"}
        existing = _yaml_get(await self._read_scenes(), "list", scene_id)
        if existing is None:
            return {"error": f"Scene not found in scenes.yaml: {scene_id}"}
        config = {"id": scene_id, **{k: v for k, v in config.items() if k != "id"}}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="scene_update",
            summary=args["summary"],
            payload={"scene_id": scene_id, "config": config, "yaml": _yaml_dump(config)},
            diff=_format_diff(existing, config),
            source_tool_use_id=tool_use_id,
        )
        _present(
            change, _item_name(config, scene_id), old=existing, new=config,
            name_for=self._entity_name,
        )
        return await self._stage(session_id, change)

    async def _tool_propose_scene_delete(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        scene_id = str(args["scene_id"])
        existing = _yaml_get(await self._read_scenes(), "list", scene_id)
        if existing is None:
            return {"error": f"Scene not found in scenes.yaml: {scene_id}"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="scene_delete",
            summary=args["summary"],
            payload={"scene_id": scene_id, "yaml": _yaml_dump(existing)},
            source_tool_use_id=tool_use_id,
        )
        name = _item_name(existing, scene_id)
        _present(change, name, items=[change_summary.highlight(f"Delete scene '{name}'")])
        return await self._stage(session_id, change)

    # --- system log ----------------------------------------------------------

    async def _tool_get_error_log(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        handler = self.hass.data.get("system_log")
        if handler is None:
            return {"error": "The system_log integration is not loaded"}
        levels = {lvl.upper() for lvl in (args.get("levels") or ["CRITICAL", "ERROR", "WARNING"])}
        search = (args.get("search") or "").lower()
        limit = int(args.get("limit", 30))
        entries = []
        for e in handler.records.to_list():  # newest first
            if e["level"] not in levels:
                continue
            source = ":".join(str(x) for x in (e.get("source") or ()))
            exception = e.get("exception") or ""
            if search:
                haystack = " ".join([e["name"], source, exception, *e["message"]]).lower()
                if search not in haystack:
                    continue
            entries.append(
                {
                    "level": e["level"],
                    "logger": e["name"],
                    "source": source,
                    # Deduplicated entries keep the last few distinct messages.
                    "message": e["message"][-5:],
                    "count": e["count"],
                    "last": dt_util.utc_from_timestamp(e["timestamp"]).isoformat(),
                    "first": dt_util.utc_from_timestamp(e["first_occurred"]).isoformat(),
                    # The end of a traceback is where the actual error is.
                    "exception": exception[-1500:] or None,
                }
            )
            if len(entries) >= limit:
                break
        return {"count": len(entries), "entries": entries}

    # --- entity registry -----------------------------------------------------

    async def _tool_list_labels(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        return {
            "labels": [
                {"label_id": label.label_id, "name": label.name}
                for label in lr.async_get(self.hass).async_list_labels()
            ]
        }

    def _orphan_status(self, entry: er.RegistryEntry) -> tuple[str, bool] | None:
        """(reason, removable) if a registry entry looks stale, else None."""
        if entry.disabled_by is not None:
            return None  # disabled entities have no state by design
        if entry.config_entry_id:
            config_entry = self.hass.config_entries.async_get_entry(entry.config_entry_id)
            if config_entry is None:
                return "its integration/config entry was removed", True
        else:
            config_entry = None
        state = self.hass.states.get(entry.entity_id)
        if state is not None and not state.attributes.get("restored"):
            return None
        if config_entry is not None and config_entry.state is not ConfigEntryState.LOADED:
            return (
                f"its integration isn't loaded (config entry state: {config_entry.state.value})"
                " — fix or reload the integration instead of removing",
                False,
            )
        return "no longer provided by its integration", True

    async def _tool_list_orphaned_entities(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        result = []
        for entry in er.async_get(self.hass).entities.values():
            status = self._orphan_status(entry)
            if status is None:
                continue
            reason, removable = status
            result.append(
                {
                    "entity_id": entry.entity_id,
                    "name": entry.name or entry.original_name,
                    "platform": entry.platform,
                    "reason": reason,
                    "removable": removable,
                }
            )
        return {"count": len(result), "entities": result}

    async def _tool_propose_entity_update(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        entity_id = args["entity_id"]
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None:
            return {
                "error": (
                    f"{entity_id} is not in the entity registry (it has no "
                    "unique_id), so its settings can't be edited here."
                )
            }
        changes: dict[str, Any] = {}
        for key in ("name", "icon"):
            if key in args:
                changes[key] = args[key] or None
        if "area_id" in args:
            area_id = args["area_id"] or None
            if area_id and ar.async_get(self.hass).async_get_area(area_id) is None:
                return {"error": f"Unknown area_id {area_id!r} — see list_areas"}
            changes["area_id"] = area_id
        if "labels" in args:
            label_reg = lr.async_get(self.hass)
            unknown = [lid for lid in args["labels"] if label_reg.async_get_label(lid) is None]
            if unknown:
                return {"error": f"Unknown label_ids {unknown} — see list_labels"}
            changes["labels"] = sorted(set(args["labels"]))
        if "disabled" in args:
            changes["disabled_by"] = (
                er.RegistryEntryDisabler.USER.value if args["disabled"] else None
            )
        if "hidden" in args:
            changes["hidden_by"] = er.RegistryEntryHider.USER.value if args["hidden"] else None
        if args.get("new_entity_id") and args["new_entity_id"] != entity_id:
            new_id = args["new_entity_id"]
            if new_id.split(".", 1)[0] != entity_id.split(".", 1)[0] or not valid_entity_id(new_id):
                return {"error": f"Invalid new_entity_id {new_id!r} (must keep the {entry.domain} domain)"}
            if er.async_get(self.hass).async_is_registered(new_id) or self.hass.states.get(new_id):
                return {"error": f"{new_id} is already in use"}
            changes["entity_id"] = new_id
        if "aliases" in args:
            changes["aliases"] = [a.strip() for a in args["aliases"] if a and a.strip()]
        if "assist_exposed" in args:
            changes["assist_exposed"] = bool(args["assist_exposed"])
        previous = _entity_snapshot(entry, changes, self.hass)
        if changes == previous:
            return {"error": "Nothing to change — the entity already has these settings"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="entity_update",
            summary=args["summary"],
            payload={"entity_id": entity_id, "changes": changes},
            diff=_format_diff(previous, changes),
            source_tool_use_id=tool_use_id,
        )
        _present(
            change,
            self._entity_name(entity_id) or entry.name or entry.original_name or entity_id,
            old=previous,
            new=changes,
        )
        return await self._stage(session_id, change)

    async def _tool_propose_entity_remove(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        entity_id = args["entity_id"]
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None:
            return {"error": f"{entity_id} is not in the entity registry"}
        status = self._orphan_status(entry)
        if status is None or not status[1]:
            reason = status[0] if status else "it is still provided by its integration"
            return {
                "error": (
                    f"Refusing to remove {entity_id}: {reason}. Removing a live "
                    "entity only makes it come back on restart — use "
                    "propose_entity_update with disabled=true instead."
                )
            }
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="entity_remove",
            summary=args["summary"],
            payload={
                "entity_id": entity_id,
                "yaml": _yaml_dump(
                    {
                        "entity_id": entity_id,
                        "name": entry.name or entry.original_name,
                        "platform": entry.platform,
                        "reason": status[0],
                    }
                ),
            },
            source_tool_use_id=tool_use_id,
        )
        name = entry.name or entry.original_name or entity_id
        _present(change, name, items=[change_summary.highlight(f"Remove entity '{entity_id}'")])
        return await self._stage(session_id, change)

    async def _stage(self, session_id: str, change: PendingChange) -> dict[str, Any]:
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": change.summary,
            "status": "awaiting_user_approval",
        }

    # --- script tools ------------------------------------------------------

    async def _tool_get_script(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        script_id = str(args["script_id"])
        scripts = await self._read_scripts()
        if script_id not in scripts:
            return {
                "error": f"Script not found in scripts.yaml: {script_id}",
                "available_script_ids": sorted(scripts),
            }
        return {"script_id": script_id, "config": scripts[script_id]}

    async def _tool_propose_script_create(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        script_id = str(args["script_id"])
        config = args["config"]
        if not isinstance(config, dict):
            return {"error": "config must be an object"}
        if script_id != slugify(script_id):
            return {"error": f"script_id must be a slug, e.g. {slugify(script_id)!r}"}
        if not _yaml_file_supported(self.hass, "scripts.yaml"):
            return {
                "error": (
                    "scripts.yaml not in use — your configuration.yaml "
                    "needs `script: !include scripts.yaml` for "
                    "programmatic script creation."
                )
            }
        scripts = await self._read_scripts()
        if script_id in scripts:
            return {
                "error": (
                    f"Script already exists: {script_id}. "
                    "Use propose_script_update instead."
                )
            }
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="script_create",
            summary=args["summary"],
            payload={
                "script_id": script_id,
                "config": config,
                "yaml": _yaml_dump({script_id: config}),
            },
            diff=None,
            source_tool_use_id=tool_use_id,
        )
        name = _item_name(config, script_id)
        _present(change, name, items=[change_summary.highlight(f"New script '{name}'")])
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    async def _tool_propose_script_update(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        script_id = str(args["script_id"])
        new_config = args["config"]
        scripts = await self._read_scripts()
        if script_id not in scripts:
            return {"error": f"Script not found: {script_id}"}
        diff = _format_diff(scripts[script_id], new_config)
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="script_update",
            summary=args["summary"],
            payload={
                "script_id": script_id,
                "config": new_config,
                "yaml": _yaml_dump({script_id: new_config}),
            },
            diff=diff,
            source_tool_use_id=tool_use_id,
        )
        _present(
            change, _item_name(new_config, script_id), old=scripts[script_id], new=new_config,
            name_for=self._entity_name,
        )
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    async def _tool_propose_script_delete(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        script_id = str(args["script_id"])
        scripts = await self._read_scripts()
        if script_id not in scripts:
            return {"error": f"Script not found: {script_id}"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="script_delete",
            summary=args["summary"],
            payload={
                "script_id": script_id,
                "yaml": _yaml_dump({script_id: scripts[script_id]}),
            },
            diff=None,
            source_tool_use_id=tool_use_id,
        )
        name = _item_name(scripts[script_id], script_id)
        _present(change, name, items=[change_summary.highlight(f"Delete script '{name}'")])
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    async def _read_scripts(self) -> dict[str, Any]:
        path = self.hass.config.path("scripts.yaml")
        return await self.hass.async_add_executor_job(_read_scripts_yaml, path)

    # --- input helper tools ------------------------------------------------

    def _helper_collection(self, domain: str) -> Any | None:
        """Find a helper domain's storage collection.

        The collection instance is a local variable in the component's
        async_setup, so the only stable handle to it is the websocket
        `<domain>/create` handler it registers: unwrap the functools.wraps
        chain and take the bound method's StorageCollectionWebsocket owner.
        """
        handlers = self.hass.data.get("websocket_api") or {}
        entry = handlers.get(f"{domain}/create")
        if not entry:
            return None
        handler = entry[0]
        while hasattr(handler, "__wrapped__"):
            handler = handler.__wrapped__
        owner = getattr(handler, "__self__", None)
        return getattr(owner, "storage_collection", None)

    def _helper_item(self, entity_id: str) -> tuple[Any, dict[str, Any]] | dict[str, Any]:
        """Resolve entity_id → (collection, stored item), or an error dict."""
        domain, _, item_id = entity_id.partition(".")
        if domain not in HELPER_DOMAINS or not item_id:
            return {"error": f"Not an input helper entity_id: {entity_id}"}
        coll = self._helper_collection(domain)
        if coll is None:
            return {"error": f"The {domain} integration is not loaded"}
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is not None and entry.platform == domain:
            item_id = entry.unique_id
        item = next((i for i in coll.async_items() if i["id"] == item_id), None)
        if item is None:
            return {
                "error": (
                    f"{entity_id} is not a UI-managed helper (YAML-defined "
                    "helpers can't be edited here), or it doesn't exist."
                )
            }
        return coll, item

    async def _tool_get_helper(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        resolved = self._helper_item(args["entity_id"])
        if isinstance(resolved, dict):
            return resolved
        _, item = resolved
        return {"entity_id": args["entity_id"], "config": item}

    async def _tool_propose_helper_create(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        domain = args["domain"]
        config = args["config"]
        if domain not in HELPER_DOMAINS:
            return {"error": f"Unsupported helper domain: {domain}"}
        if not isinstance(config, dict) or not config.get("name"):
            return {"error": "config must be an object with at least a `name`"}
        if self._helper_collection(domain) is None:
            return {"error": f"The {domain} integration is not loaded"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="helper_create",
            summary=args["summary"],
            payload={
                "domain": domain,
                "config": config,
                "yaml": _yaml_dump({domain: config}),
            },
            diff=None,
            source_tool_use_id=tool_use_id,
        )
        name = _item_name(config, domain)
        _present(change, name, items=[change_summary.highlight(f"New {domain} helper '{name}'")])
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    async def _tool_propose_helper_update(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        entity_id = args["entity_id"]
        config = args["config"]
        if not isinstance(config, dict):
            return {"error": "config must be an object"}
        resolved = self._helper_item(entity_id)
        if isinstance(resolved, dict):
            return resolved
        _, existing = resolved
        new_item = {"id": existing["id"], **{k: v for k, v in config.items() if k != "id"}}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="helper_update",
            summary=args["summary"],
            payload={
                "entity_id": entity_id,
                "config": config,
                "yaml": _yaml_dump(config),
            },
            diff=_format_diff(existing, new_item),
            source_tool_use_id=tool_use_id,
        )
        _present(change, _item_name(new_item, entity_id), old=existing, new=new_item)
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    async def _tool_propose_helper_delete(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        entity_id = args["entity_id"]
        resolved = self._helper_item(entity_id)
        if isinstance(resolved, dict):
            return resolved
        _, existing = resolved
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="helper_delete",
            summary=args["summary"],
            payload={"entity_id": entity_id, "yaml": _yaml_dump(existing)},
            diff=None,
            source_tool_use_id=tool_use_id,
        )
        name = _item_name(existing, entity_id)
        _present(change, name, items=[change_summary.highlight(f"Delete helper '{name}'")])
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    # --- www file + resource tools -----------------------------------------

    def _resolve_www_path(self, path: str) -> str | None:
        """Map a user/Claude-supplied path onto config/www, or None if it
        escapes it. Accepts 'foo.js', 'www/foo.js', and '/local/foo.js'."""
        rel = (path or "").strip().replace("\\", "/")
        if rel.startswith("/") and not rel.startswith("/local/"):
            # Absolute paths are only accepted in their /local/... URL form —
            # anything else is likely a mistaken filesystem path.
            return None
        rel = rel.lstrip("/")
        for prefix in ("local/", "www/"):
            if rel.startswith(prefix):
                rel = rel[len(prefix):]
        if not rel:
            return None
        www_root = os.path.realpath(self.hass.config.path("www"))
        full = os.path.realpath(os.path.join(www_root, rel))
        try:
            if os.path.commonpath([www_root, full]) != www_root or full == www_root:
                return None
        except ValueError:
            return None
        return full

    async def _tool_list_files(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        www_root = self.hass.config.path("www")

        def _walk() -> list[dict[str, Any]]:
            result = []
            for dirpath, _dirnames, filenames in os.walk(www_root):
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    result.append(
                        {
                            "path": os.path.relpath(full, www_root),
                            "size": os.path.getsize(full),
                        }
                    )
                    if len(result) >= 500:
                        return result
            return result

        if not os.path.isdir(www_root):
            return {"files": [], "note": "config/www does not exist yet — the first approved file write creates it."}
        files = await self.hass.async_add_executor_job(_walk)
        return {"files": sorted(files, key=lambda f: f["path"]), "truncated": len(files) >= 500}

    async def _tool_get_file(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        full = self._resolve_www_path(args["path"])
        if full is None:
            return {"error": "Path must stay inside config/www"}
        if not os.path.isfile(full):
            return {"error": f"File not found: {args['path']}"}
        if os.path.getsize(full) > 200_000:
            return {"error": "File too large to read (>200 KB)"}
        try:
            content = await self.hass.async_add_executor_job(_read_text, full)
        except UnicodeDecodeError:
            return {"error": "Not a text file"}
        offset = max(0, int(args.get("offset", 0)))
        max_chars = max(1_000, int(args.get("max_chars", FILE_CHUNK_CHARS)))
        chunk = content[offset:offset + max_chars]
        end = offset + len(chunk)
        result = {"path": args["path"], "content": chunk, "total_chars": len(content)}
        if offset or end < len(content):
            result.update(offset=offset, truncated=end < len(content))
            if end < len(content):
                result["next_offset"] = end
        return result

    async def _tool_propose_file_write(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        path = args["path"]
        content = args["content"]
        full = self._resolve_www_path(path)
        if full is None:
            return {"error": "Path must stay inside config/www"}
        www_root = os.path.realpath(self.hass.config.path("www"))
        rel = os.path.relpath(full, www_root)

        diff = None
        if os.path.isfile(full):
            try:
                old = await self.hass.async_add_executor_job(_read_text, full)
                diff = "".join(
                    difflib.unified_diff(
                        old.splitlines(keepends=True),
                        content.splitlines(keepends=True),
                        fromfile="current",
                        tofile="proposed",
                    )
                )
            except UnicodeDecodeError:
                return {"error": f"Refusing to overwrite binary file: {rel}"}

        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="file_write",
            summary=args["summary"],
            payload={"path": rel, "content": content, "local_url": f"/local/{rel}"},
            diff=diff,
            source_tool_use_id=tool_use_id,
        )
        # A plain text file: its text diff is the readable diff already.
        _present(
            change,
            f"www/{rel}",
            items=[change_summary.highlight(f"Overwrite www/{rel}" if diff is not None else f"New file www/{rel}")],
        )
        change.diff_yaml = diff
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "local_url": f"/local/{rel}",
            "status": "awaiting_user_approval",
        }

    def _resource_collection(self) -> Any | None:
        """The Lovelace resource storage collection, or None in YAML mode."""
        lovelace_data = self.hass.data.get("lovelace")
        resources = getattr(lovelace_data, "resources", None)
        if resources is None or not hasattr(resources, "async_create_item"):
            return None
        return resources

    async def _tool_propose_resource_add(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        url = args["url"]
        res_type = args["res_type"]
        if res_type not in ("module", "js", "css", "html"):
            return {"error": f"Invalid res_type: {res_type}"}
        resources = self._resource_collection()
        if resources is None:
            return {
                "error": (
                    "Lovelace resources are YAML-managed (mode: yaml) — "
                    "they must be added in configuration.yaml instead."
                )
            }
        await resources.async_get_info()  # ensure the collection is loaded
        if any(i.get("url") == url for i in resources.async_items()):
            return {"error": f"Resource already registered: {url}"}
        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="resource_add",
            summary=args["summary"],
            payload={"url": url, "res_type": res_type},
            diff=None,
            source_tool_use_id=tool_use_id,
        )
        _present(change, f"Dashboard resource {url}", items=[change_summary.highlight("New resource", None, f"{url} ({res_type})")])
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    async def _tool_list_services(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        domain_filter = args.get("domain")
        search = (args.get("search") or "").lower()
        limit = int(args.get("limit", 100))
        services = self.hass.services.async_services()
        result = []
        for domain, by_name in services.items():
            if domain_filter and domain != domain_filter:
                continue
            for service_name, service in by_name.items():
                description = getattr(service, "description", "") or ""
                if search and search not in domain.lower() and search not in service_name.lower() and search not in description.lower():
                    continue
                result.append({"domain": domain, "service": service_name, "description": description})
                if len(result) >= limit:
                    return {"services": result, "count": len(result), "truncated": True}
        return {"services": result, "count": len(result), "truncated": False}

    async def _tool_get_service(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        from homeassistant.helpers.service import async_get_cached_service_description

        domain = args["domain"]
        service = args["service"]
        if not self.hass.services.has_service(domain, service):
            return {"error": f"Unknown service: {domain}.{service}"}
        desc = async_get_cached_service_description(self.hass, domain, service)
        if desc is None:
            return {"domain": domain, "service": service, "fields": {}}
        return {"domain": domain, "service": service, **desc}

    async def _tool_propose_service_call(
        self, args: dict[str, Any], session_id: str, tool_use_id: str | None = None
    ) -> dict[str, Any]:
        domain = args["domain"]
        service = args["service"]
        if not self.hass.services.has_service(domain, service):
            return {"error": f"Unknown service: {domain}.{service}"}

        change = PendingChange(
            id=uuid.uuid4().hex,
            kind="service_call",
            summary=args["summary"],
            payload={
                "domain": domain,
                "service": service,
                "service_data": args.get("service_data") or {},
                "target": args.get("target") or {},
            },
            diff=None,
            source_tool_use_id=tool_use_id,
        )
        _present(
            change,
            f"{domain}.{service}",
            items=[
                change_summary.highlight(f"{key} · {field}", None, change_summary.fmt(value))
                for key in ("target", "service_data")
                for field, value in change.payload[key].items()
            ][: change_summary.MAX_HIGHLIGHTS],
        )
        await self._add_pending_supersede(session_id, change)
        return {
            "pending_change_id": change.id,
            "summary": args["summary"],
            "status": "awaiting_user_approval",
        }

    # --- helpers ---------------------------------------------------------

    def _entity_name(self, entity_id: str) -> str | None:
        state = self.hass.states.get(entity_id)
        return state.name if state is not None else None

    def _lovelace_dashboards(self) -> dict[str, dict[str, Any]]:
        """Return {url_path: {title, mode, store}} for every dashboard."""
        result: dict[str, dict[str, Any]] = {}
        lovelace_data = self.hass.data.get("lovelace")
        if lovelace_data is None:
            return result

        # Default dashboard
        default = getattr(lovelace_data, "dashboards", {}).get(None)
        if default is not None:
            result["lovelace"] = {
                "title": "Overview",
                "mode": getattr(default, "mode", "storage"),
                "store": default,
            }

        # Additional dashboards
        for url_path, dash in getattr(lovelace_data, "dashboards", {}).items():
            if url_path is None:
                continue
            result[url_path] = {
                "title": getattr(dash, "config", {}).get("title", url_path)
                if hasattr(dash, "config")
                else url_path,
                "mode": getattr(dash, "mode", "storage"),
                "store": dash,
            }
        return result

    async def _load_dashboard_config(self, url_path: str) -> dict[str, Any] | None:
        """Return the current config, or an empty skeleton if auto-generated.

        A storage-mode dashboard that's never been customised raises
        ConfigNotFound on async_load. We return a sensible empty config
        so Claude can build on top of it; saving the proposed update will
        materialise the dashboard in storage.
        """
        dashboards = self._lovelace_dashboards()
        info = dashboards.get(url_path)
        if not info:
            return None
        store = info["store"]
        try:
            return await store.async_load(force=True)
        except ConfigNotFound:
            return {
                "title": info["title"],
                "views": [
                    {"title": "Home", "path": "default_view", "cards": []}
                ],
            }
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Failed to load dashboard %s", url_path)
            return None

    async def _has_stored_config(self, store: Any) -> bool:
        try:
            await store.async_load(force=True)
            return True
        except ConfigNotFound:
            return False
        except Exception:  # noqa: BLE001
            return False

    async def apply_pending_change(self, change: PendingChange) -> dict[str, Any]:
        """Apply a previously-staged pending change.

        On success, records on `change.undo` how to revert it (the caller
        persists it together with the accepted status).
        """
        result = await self._apply(change)
        undo = result.pop("_undo", None)
        if "error" not in result:
            change.undo = undo
        return result

    async def _apply(self, change: PendingChange) -> dict[str, Any]:
        p = change.payload
        kind = change.kind

        if kind == "dashboard_update":
            url_path = p["url_path"]
            info = self._lovelace_dashboards().get(url_path)
            if not info:
                return {"error": f"Dashboard gone: {url_path}"}
            try:
                previous = await info["store"].async_load(force=True)
            except ConfigNotFound:
                previous = None  # auto-generated; undo deletes the stored config
            view_path = p.get("view_path")
            if view_path is not None:
                # View-level proposal: re-merge against the live config so changes
                # to other views that happened after the proposal are preserved.
                views = list((previous or {}).get("views", []))
                idx, _ = _find_view(views, view_path)
                if idx is None:
                    return {"error": f"View {view_path!r} no longer exists in dashboard"}
                new_config = {
                    **(previous or {}),
                    "views": views[:idx] + [p["new_view"]] + views[idx + 1:],
                }
            else:
                new_config = p["new_config"]
            await info["store"].async_save(new_config)
            return {
                "ok": True,
                "url_path": url_path,
                "_undo": {"type": "dashboard", "url_path": url_path, "config": previous},
            }

        if kind == "service_call":
            try:
                await self.hass.services.async_call(
                    p["domain"],
                    p["service"],
                    p.get("service_data") or {},
                    blocking=True,
                    target=p.get("target") or None,
                )
            except Exception as err:  # noqa: BLE001
                return {"error": str(err)}
            return {"ok": True, "service": f"{p['domain']}.{p['service']}"}

        for domain in _YAML_COLLECTIONS:
            if kind in (f"{domain}_create", f"{domain}_update", f"{domain}_delete"):
                return await self._apply_yaml_change(change, domain)

        if kind in ("helper_create", "helper_update", "helper_delete"):
            return await self._apply_helper_change(change)

        if kind in ("entity_update", "entity_remove"):
            return self._apply_entity_change(change)

        if kind in REGISTRY_KINDS:
            return await self._apply_registry_change(change)

        if kind in DASHBOARD_KINDS:
            return await self._apply_dashboard_change(change)

        if kind in APP_KINDS:
            return await self._apply_app_change(change)

        if kind in HACS_KINDS:
            return await self._apply_hacs_change(change)

        if kind == "file_write":
            full = self._resolve_www_path(p["path"])
            if full is None:
                return {"error": "Path must stay inside config/www"}
            try:
                previous = await self.hass.async_add_executor_job(_read_text_or_none, full)
                await self.hass.async_add_executor_job(_write_text_atomic, full, p["content"])
            except Exception as err:  # noqa: BLE001
                return {"error": f"Could not write file: {err}"}
            return {
                "ok": True,
                "path": p["path"],
                "local_url": p.get("local_url"),
                "_undo": {"type": "file", "path": p["path"], "content": previous},
            }

        if kind == "resource_add":
            resources = self._resource_collection()
            if resources is None:
                return {"error": "Lovelace resources are YAML-managed — cannot add programmatically."}
            try:
                await resources.async_get_info()  # ensure loaded
                item = await resources.async_create_item(
                    {"res_type": p["res_type"], "url": p["url"]}
                )
            except Exception as err:  # noqa: BLE001
                return {"error": f"Could not add resource: {err}"}
            return {
                "ok": True,
                "resource_id": item.get("id"),
                "url": p["url"],
                "_undo": {"type": "resource", "resource_id": item.get("id")},
            }

        return {"error": f"Unknown change kind: {kind}"}

    async def revert_change(self, change: PendingChange) -> dict[str, Any]:
        """Undo an applied change using the state captured at apply time."""
        u = change.undo
        if not u:
            return {"error": "This change can't be undone"}
        kind = u["type"]
        try:
            if kind == "yaml":
                result = await self._set_yaml_item(
                    u["domain"], u["item_id"], u["config"], must_exist=False
                )
                if "error" in result:
                    return result
            elif kind == "dashboard":
                info = self._lovelace_dashboards().get(u["url_path"])
                if not info:
                    return {"error": f"Dashboard gone: {u['url_path']}"}
                if u["config"] is None:
                    await info["store"].async_delete()
                else:
                    await info["store"].async_save(u["config"])
            elif kind == "helper":
                coll = self._helper_collection(u["domain"])
                if coll is None:
                    return {"error": f"The {u['domain']} integration is not loaded"}
                if u["op"] == "delete":
                    await coll.async_delete_item(u["item_id"])
                elif u["op"] == "update":
                    await coll.async_update_item(u["item_id"], u["config"])
                else:
                    await coll.async_create_item(u["config"])
            elif kind == "entity":
                ent_reg = er.async_get(self.hass)
                if ent_reg.async_get(u["entity_id"]) is None:
                    return {"error": f"Entity no longer exists: {u['entity_id']}"}
                ent_reg.async_update_entity(u["entity_id"], **_entity_kwargs(u["changes"]))
                if "assist_exposed" in u["changes"]:
                    _set_assist_exposed(self.hass, u["entity_id"], u["changes"]["assist_exposed"])
            elif kind == "file":
                full = self._resolve_www_path(u["path"])
                if full is None:
                    return {"error": "Path must stay inside config/www"}
                if u["content"] is None:
                    await self.hass.async_add_executor_job(_remove_if_exists, full)
                else:
                    await self.hass.async_add_executor_job(_write_text_atomic, full, u["content"])
            elif kind in REGISTRY_UNDO_TYPES:
                error = await self._revert_registry(u)
                if error:
                    return error
            elif kind in DASHBOARD_UNDO_TYPES:
                error = await self._revert_dashboard(u)
                if error:
                    return error
            elif kind in APP_UNDO_TYPES:
                error = await self._revert_app(u)
                if error:
                    return error
            elif kind in HACS_UNDO_TYPES:
                error = await self._revert_hacs(u)
                if error:
                    return error
            elif kind == "resource":
                resources = self._resource_collection()
                if resources is None:
                    return {"error": "Lovelace resources are YAML-managed"}
                await resources.async_get_info()
                await resources.async_delete_item(u["resource_id"])
            else:
                return {"error": f"Unknown undo type: {kind}"}
        except Exception as err:  # noqa: BLE001
            return {"error": f"Undo failed: {err}"}
        return {"ok": True}

    # --- YAML-backed collections: automations.yaml / scripts.yaml / scenes.yaml

    async def _apply_yaml_change(self, change: PendingChange, domain: str) -> dict[str, Any]:
        p = change.payload
        op = change.kind.rsplit("_", 1)[1]
        id_key = f"{domain}_id"
        config: dict[str, Any] | None
        if op == "create":
            config = dict(p["config"])
            _, shape = _YAML_COLLECTIONS[domain]
            item_id = str(p.get(id_key) or config.get("id") or int(time.time() * 1000))
            if shape == "list":
                config["id"] = item_id
        else:
            item_id = str(p[id_key])
            config = p["config"] if op == "update" else None
        result = await self._set_yaml_item(domain, item_id, config, must_exist=op != "create")
        if "error" in result:
            return result
        return {
            "ok": True,
            id_key: item_id,
            "kind": change.kind,
            "_undo": {
                "type": "yaml",
                "domain": domain,
                "item_id": item_id,
                "config": result["previous"],
            },
        }

    async def _set_yaml_item(
        self,
        domain: str,
        item_id: str,
        config: dict[str, Any] | None,
        *,
        must_exist: bool,
    ) -> dict[str, Any]:
        """Upsert (config) or remove (None) one item, reload, verify it loaded.

        Returns {"ok": True, "previous": <old config or None>} or {"error": …}.
        """
        filename, shape = _YAML_COLLECTIONS[domain]
        path = self.hass.config.path(filename)
        try:
            data = await self.hass.async_add_executor_job(_read_yaml_collection, path, shape)
        except Exception as err:  # noqa: BLE001
            return {"error": f"Could not read {filename}: {err}"}
        previous = _yaml_get(data, shape, item_id)
        if must_exist and previous is None:
            return {"error": f"{domain.capitalize()} no longer exists: {item_id}"}
        if config is None and previous is None:
            return {"ok": True, "previous": None}  # already gone
        if config is not None and shape == "list":
            # HA requires `id` to be a string: never let a number through.
            config = {**config, "id": item_id}
        if config is not None:
            invalid = await self._validate_yaml_item(domain, item_id, config)
            if invalid:
                return {
                    "error": (
                        f"Home Assistant rejected the {domain}: {invalid}. "
                        "Nothing was changed."
                    )
                }
        _yaml_set(data, shape, item_id, config)
        try:
            await self.hass.async_add_executor_job(_write_yaml_atomic, path, data)
        except Exception as err:  # noqa: BLE001
            return {"error": f"Could not write {filename}: {err}"}
        try:
            await self.hass.services.async_call(domain, "reload", {}, blocking=True)
        except Exception as err:  # noqa: BLE001
            return {"error": f"Wrote file but reload failed: {err}"}
        if config is None:
            return {"ok": True, "previous": previous}
        state = self._yaml_item_state(domain, item_id)
        # If the item didn't load, the include line is missing from
        # configuration.yaml — surface that instead of pretending success.
        if state is None:
            return {
                "error": (
                    f"Wrote {filename} but HA didn't load the {domain}. Your "
                    "configuration.yaml is probably missing "
                    f"`{domain}: !include {filename}`. Add that line and restart HA."
                )
            }
        # HA keeps an invalid automation/script as an `unavailable` entity:
        # saved, but it doesn't work. Put the previous version back.
        if state.state == "unavailable":
            reason = self._validation_issue(domain, state.entity_id)
            _yaml_set(data, shape, item_id, previous)
            try:
                await self.hass.async_add_executor_job(_write_yaml_atomic, path, data)
                await self.hass.services.async_call(domain, "reload", {}, blocking=True)
                restored = (
                    "The previous version was restored."
                    if previous is not None
                    else "It was removed again."
                )
            except Exception as err:  # noqa: BLE001
                restored = f"Restoring the previous version failed: {err}"
            detail = f" ({reason})" if reason else " (invalid config?)"
            return {
                "error": (
                    f"Home Assistant rejected the {domain}: it is unavailable "
                    f"after reload{detail}. {restored}"
                )
            }
        return {"ok": True, "previous": previous}

    async def _validate_yaml_item(
        self, domain: str, item_id: str, config: dict[str, Any]
    ) -> str | None:
        """Run HA's own config check (the one its editor uses); error text or None."""
        try:
            if domain == "automation":
                from homeassistant.components.automation.config import (
                    async_validate_config_item,
                )
            elif domain == "script":
                from homeassistant.components.script.config import (
                    async_validate_config_item,
                )
            else:
                return None
        except ImportError:
            return None
        try:
            # deepcopy: the validator rewrites legacy keys (trigger → triggers) in place.
            await async_validate_config_item(self.hass, item_id, copy.deepcopy(config))
        except Exception as err:  # noqa: BLE001
            return str(err) or type(err).__name__
        return None

    def _yaml_item_state(self, domain: str, item_id: str) -> Any | None:
        if domain == "script":
            return self.hass.states.get(f"script.{item_id}")
        return next(
            (
                s
                for s in self.hass.states.async_all(domain)
                if str(s.attributes.get("id")) == item_id
            ),
            None,
        )

    def _validation_issue(self, domain: str, entity_id: str) -> str | None:
        """The validation error HA filed as a repair for an unavailable item."""
        prefix = f"{entity_id}_validation_"
        for (issue_domain, issue_id), issue in ir.async_get(self.hass).issues.items():
            if issue_domain == domain and issue_id.startswith(prefix):
                return (issue.translation_placeholders or {}).get("error")
        return None

    def _apply_entity_change(self, change: PendingChange) -> dict[str, Any]:
        entity_id = change.payload["entity_id"]
        ent_reg = er.async_get(self.hass)
        entry = ent_reg.async_get(entity_id)
        if entry is None:
            return {"error": f"Entity no longer exists: {entity_id}"}
        if change.kind == "entity_remove":
            ent_reg.async_remove(entity_id)
            return {"ok": True, "entity_id": entity_id}
        changes = change.payload["changes"]
        previous = _entity_snapshot(entry, changes, self.hass)
        new_id = changes.get("entity_id", entity_id)
        try:
            ent_reg.async_update_entity(entity_id, **_entity_kwargs(changes))
            if "assist_exposed" in changes:
                _set_assist_exposed(self.hass, new_id, changes["assist_exposed"])
        except Exception as err:  # noqa: BLE001
            return {"error": f"Could not update entity: {err}"}
        return {
            "ok": True,
            "entity_id": new_id,
            "_undo": {"type": "entity", "entity_id": new_id, "changes": previous},
        }

    async def _apply_helper_change(self, change: PendingChange) -> dict[str, Any]:
        p = change.payload
        if change.kind == "helper_create":
            domain = p["domain"]
            coll = self._helper_collection(domain)
            if coll is None:
                return {"error": f"The {domain} integration is not loaded"}
            config = {k: v for k, v in p["config"].items() if k != "id"}
            try:
                item = await coll.async_create_item(config)
            except Exception as err:  # noqa: BLE001
                return {"error": f"Could not create helper: {err}"}
            entity_id = er.async_get(self.hass).async_get_entity_id(
                domain, domain, item["id"]
            ) or f"{domain}.{item['id']}"
            return {
                "ok": True,
                "entity_id": entity_id,
                "_undo": {"type": "helper", "op": "delete", "domain": domain, "item_id": item["id"]},
            }

        entity_id = p["entity_id"]
        domain = entity_id.split(".", 1)[0]
        resolved = self._helper_item(entity_id)
        if isinstance(resolved, dict):
            return resolved
        coll, item = resolved
        old_config = {k: v for k, v in item.items() if k != "id"}
        try:
            if change.kind == "helper_update":
                config = {k: v for k, v in p["config"].items() if k != "id"}
                await coll.async_update_item(item["id"], config)
                undo = {
                    "type": "helper", "op": "update", "domain": domain,
                    "item_id": item["id"], "config": old_config,
                }
            else:  # helper_delete
                await coll.async_delete_item(item["id"])
                undo = {"type": "helper", "op": "create", "domain": domain, "config": old_config}
        except Exception as err:  # noqa: BLE001
            return {"error": f"Could not {change.kind.split('_')[1]} helper: {err}"}
        return {"ok": True, "entity_id": entity_id, "_undo": undo}

# domain → (file in the config dir, top-level shape). Lists are keyed by each
# item's `id`; scripts.yaml is a mapping keyed by script_id.
_YAML_COLLECTIONS: dict[str, tuple[str, str]] = {
    "automation": ("automations.yaml", "list"),
    "script": ("scripts.yaml", "dict"),
    "scene": ("scenes.yaml", "list"),
}


def _read_yaml_collection(path: str, shape: str) -> list | dict:
    empty: list | dict = [] if shape == "list" else {}
    if not os.path.exists(path):
        return empty
    with open(path, encoding="utf-8") as f:
        data = yaml_lib.safe_load(f)
    if data is None:
        return empty
    if not isinstance(data, list if shape == "list" else dict):
        raise ValueError(f"{os.path.basename(path)} is not a {shape}")
    return _normalize_ids(data)


def _str_or_none(value: Any) -> str | None:
    return None if value is None else str(value)


def _normalize_ids(data: list | dict) -> list | dict:
    """In place: ids as text. `id: 1763923445122` loads as int, HA wants str.

    Applies to list items' `id` and to mapping keys (scripts.yaml), so a file
    with an unquoted numeric id is repaired the next time it is written.
    """
    if isinstance(data, dict):
        for key in [k for k in data if not isinstance(k, str)]:
            data[str(key)] = data.pop(key)
        return data
    for item in data:
        if isinstance(item, dict) and item.get("id") is not None:
            item["id"] = str(item["id"])
    return data


def _yaml_get(data: list | dict, shape: str, item_id: str) -> dict[str, Any] | None:
    if shape == "dict":
        return data.get(item_id)
    return next((x for x in data if str(x.get("id")) == item_id), None)


def _yaml_set(data: list | dict, shape: str, item_id: str, config: dict[str, Any] | None) -> None:
    """In place: replace/append the item, or remove it when config is None."""
    if shape == "dict":
        if config is None:
            data.pop(item_id, None)
        else:
            data[item_id] = config
        return
    idx = next((i for i, x in enumerate(data) if str(x.get("id")) == item_id), None)
    if config is None:
        if idx is not None:
            del data[idx]
    elif idx is None:
        data.append(config)
    else:
        data[idx] = config


def _entity_snapshot(
    entry: er.RegistryEntry, keys: dict[str, Any], hass: HomeAssistant | None = None
) -> dict[str, Any]:
    """The entry's current values for the given change keys (JSON-safe)."""
    current: dict[str, Any] = {
        "name": entry.name,
        "icon": entry.icon,
        "area_id": entry.area_id,
        "labels": sorted(entry.labels),
        "disabled_by": entry.disabled_by.value if entry.disabled_by else None,
        "hidden_by": entry.hidden_by.value if entry.hidden_by else None,
        "entity_id": entry.entity_id,
        "aliases": [a for a in entry.aliases if isinstance(a, str)],
    }
    if "assist_exposed" in keys and hass is not None:
        current["assist_exposed"] = _assist_exposed(hass, entry.entity_id)
    return {k: current[k] for k in keys}


def _assist_exposed(hass: HomeAssistant, entity_id: str) -> bool:
    from homeassistant.components.homeassistant import exposed_entities

    try:
        return exposed_entities.async_should_expose(hass, "conversation", entity_id)
    except KeyError:  # homeassistant component not set up (tests)
        return False


def _set_assist_exposed(hass: HomeAssistant, entity_id: str, exposed: bool) -> None:
    from homeassistant.components.homeassistant import exposed_entities

    exposed_entities.async_expose_entity(hass, "conversation", entity_id, exposed)


def _entity_kwargs(changes: dict[str, Any]) -> dict[str, Any]:
    """Map stored (JSON) entity changes onto async_update_entity kwargs."""
    kwargs: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "assist_exposed":
            continue  # not a registry field; see _set_assist_exposed
        if key == "entity_id":
            kwargs["new_entity_id"] = value
        elif key == "aliases":
            # Keep the "computed name" alias entry HA adds by default.
            kwargs["aliases"] = [er.COMPUTED_NAME, *value]
        elif key == "labels":
            kwargs["labels"] = set(value)
        elif key == "disabled_by":
            kwargs["disabled_by"] = er.RegistryEntryDisabler(value) if value else None
        elif key == "hidden_by":
            kwargs["hidden_by"] = er.RegistryEntryHider(value) if value else None
        else:
            kwargs[key] = value
    return kwargs


def _entity_area_id(hass: HomeAssistant, entry: er.RegistryEntry | None) -> str | None:
    """The entity's own area, else its device's (as HA's UI shows it)."""
    if entry is None:
        return None
    if entry.area_id:
        return entry.area_id
    if entry.device_id:
        from homeassistant.helpers import device_registry as dr

        device = dr.async_get(hass).async_get(entry.device_id)
        return device.area_id if device else None
    return None


def _cap_json(value: Any, max_str: int = MAX_STR_CHARS, max_items: int = MAX_LIST_ITEMS) -> Any:
    """Recursively shorten long strings and lists (for read-only output)."""
    if isinstance(value, str):
        if len(value) > max_str:
            return value[:max_str] + f"… [{len(value) - max_str} more chars]"
        return value
    if isinstance(value, dict):
        return {k: _cap_json(v, max_str, max_items) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        capped = [_cap_json(v, max_str, max_items) for v in items[:max_items]]
        if len(items) > max_items:
            capped.append(f"… [{len(items) - max_items} more items]")
        return capped
    return value


def _as_float(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _read_text_or_none(path: str) -> str | None:
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return f.read()


def _remove_if_exists(path: str) -> None:
    if os.path.exists(path):
        os.remove(path)

def _dashboard_summary(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a compact view-by-view summary: title, path/index, and card count."""
    views = []
    for i, view in enumerate(config.get("views", [])):
        card_count = len(view.get("cards", []))
        for section in view.get("sections", []):
            card_count += len(section.get("cards", []))
        path = view.get("path")
        views.append({
            "title": view.get("title", ""),
            # Use string index when the view has no explicit path so
            # get_dashboard_view / propose_dashboard_view_update can still
            # target it (pass "0", "1", etc. as view_path).
            "view_path": path if path is not None else str(i),
            "has_explicit_path": path is not None,
            "card_count": card_count,
        })
    return views


def _find_view(views: list[dict[str, Any]], view_path: str | int) -> tuple[int, dict[str, Any]] | tuple[None, None]:
    """Return (index, view) for view_path, which is either a path string or an
    index ('0', '1', … or an int) for views that have no explicit path set."""
    view_path = str(view_path)
    # Try by explicit path first.
    for i, v in enumerate(views):
        if v.get("path") == view_path:
            return i, v
    # Fall back to numeric index.
    if view_path.isdigit():
        idx = int(view_path)
        if 0 <= idx < len(views):
            return idx, views[idx]
    return None, None


def _format_diff(old: Any, new: Any) -> str:
    # ensure_ascii=False: show "°C" / "Küche" in the diff, not "\u00b0C".
    old_text = json.dumps(old, indent=2, sort_keys=True, default=str, ensure_ascii=False).splitlines(
        keepends=True
    )
    new_text = json.dumps(new, indent=2, sort_keys=True, default=str, ensure_ascii=False).splitlines(
        keepends=True
    )
    return "".join(
        difflib.unified_diff(old_text, new_text, fromfile="current", tofile="proposed")
    )


def _item_name(config: Any, fallback: str) -> str:
    """alias / name of an automation, script, scene or helper config."""
    if isinstance(config, dict):
        for key in ("alias", "name"):
            if config.get(key):
                return str(config[key])
    return str(fallback)


def _dashboard_title(url_path: str, info: dict[str, Any], config: dict[str, Any] | None) -> str:
    """The dashboard's name as the sidebar shows it, not its url_path.

    The default dashboard has no registry entry; its config may carry a
    title, otherwise HA calls it "Overview".
    """
    if url_path == "lovelace":
        return (config or {}).get("title") or info.get("title") or "Overview"
    return info.get("title") or url_path


def _view_title(new_view: Any, old_view: Any, idx: int) -> str:
    for view in (new_view, old_view):
        if isinstance(view, dict) and (view.get("title") or view.get("path")):
            return str(view.get("title") or view.get("path"))
    return f"View {idx + 1}"


def _yaml_dump(data: Any) -> str:
    return yaml_lib.safe_dump(
        data, sort_keys=False, default_flow_style=False, allow_unicode=True
    )


def _read_automations_yaml(path: str) -> list[dict]:
    return _read_yaml_collection(path, "list")


def _read_scripts_yaml(path: str) -> dict[str, Any]:
    return _read_yaml_collection(path, "dict")


def _write_yaml_atomic(path: str, data: Any) -> None:
    """Atomic YAML write (tmp file + os.replace)."""
    parent = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(
        dir=parent, prefix=os.path.basename(path) + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml_lib.safe_dump(
                data,
                f,
                sort_keys=False,
                default_flow_style=False,
                allow_unicode=True,
            )
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write_text_atomic(path: str, content: str) -> None:
    """Atomic text write; creates parent directories (inside www/)."""
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        dir=parent, prefix=os.path.basename(path) + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _yaml_file_supported(hass: HomeAssistant, filename: str) -> bool:
    """Cheap heuristic: the file exists or its parent is writable."""
    path = hass.config.path(filename)
    if os.path.exists(path):
        return True
    parent = os.path.dirname(path)
    return os.path.isdir(parent) and os.access(parent, os.W_OK)


def automations_include_configured(hass: HomeAssistant) -> bool:
    """Heuristic: does configuration.yaml include automations.yaml?

    Checks for `automation: !include automations.yaml` (or the `_list` /
    `_named` variants). Misses package-based and split-config setups, but
    covers the default HA install — which is what this banner is for.
    """
    config_path = hass.config.path("configuration.yaml")
    if not os.path.exists(config_path):
        return False
    try:
        with open(config_path, encoding="utf-8") as f:
            content = f.read()
    except OSError:
        return False
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("automation:") and "!include" in stripped and "automations.yaml" in stripped:
            return True
    return False
