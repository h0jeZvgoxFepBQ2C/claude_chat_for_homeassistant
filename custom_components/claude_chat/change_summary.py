"""Readable summaries of staged changes for the panel's Changes sidebar.

Pure functions, no Home Assistant imports:
  - ``highlights(old, new)`` — the changed leaf values as
    ``{"label", "before", "after"}`` dicts, labelled with the nearest human
    context (card title / heading / name, entity name) plus the field.
  - ``yaml_diff(old, new)`` — unified diff of both configs dumped as YAML.
"""
from __future__ import annotations

import difflib
import json
from collections.abc import Callable
from typing import Any

import yaml

MAX_HIGHLIGHTS = 12
MAX_VALUE_CHARS = 80

# Keys that identify a list item (cards, views, entity rows, …), in order.
_MATCH_KEYS = ("entity", "title", "heading", "name", "id")
# Keys that name a dict for the label context.
_CONTEXT_KEYS = ("title", "heading", "name", "alias")
# Keys whose value tells what kind of item a dict is.
_TYPE_KEYS = ("type", "platform", "trigger", "condition", "action", "service")

NameFor = Callable[[str], "str | None"]


def highlight(label: str, before: Any = None, after: Any = None) -> dict[str, Any]:
    return {"label": label, "before": before, "after": after}


def fmt(value: Any) -> str:
    """One-line readable value, truncated."""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif value is None:
        text = "null"
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, default=str)
    else:
        text = str(value)
    text = " ".join(text.split())
    if len(text) > MAX_VALUE_CHARS:
        text = text[: MAX_VALUE_CHARS - 1] + "…"
    return text


def _noun(field: str | None) -> str:
    if not field:
        return "item"
    if field.endswith("ies"):
        return field[:-3] + "y"
    if field.endswith("s"):
        return field[:-1]
    return field


def describe(item: Any, field: str | None = None) -> str:
    """Short one-line label for a whole dict, e.g. "card 'Bad' (heading)"."""
    if not isinstance(item, dict):
        return fmt(item)
    noun = _noun(field)
    name = next((item[k] for k in (*_CONTEXT_KEYS, "entity", "id") if item.get(k)), None)
    kind = next((item[k] for k in _TYPE_KEYS if isinstance(item.get(k), str)), None)
    text = noun
    if name is not None:
        text += f" '{fmt(name)}'"
    if kind:
        text += f" ({kind})"
    return text


def _identity(item: Any) -> tuple[str, Any] | None:
    if isinstance(item, dict):
        for key in _MATCH_KEYS:
            value = item.get(key)
            if isinstance(value, (str, int, float)) and value != "":
                return key, value
    return None


def _kind(item: Any) -> Any:
    if isinstance(item, dict):
        return next((item.get(k) for k in _TYPE_KEYS if k in item), None)
    return type(item).__name__


def _pair_lists(old: list, new: list) -> list[tuple[Any, Any]]:
    """Pair old/new list items: by identity key first, then leftovers by
    position when they're the same kind (so an entity swap inside a card is
    a change, not remove + add). Unpaired items come back with None."""
    pairs: list[tuple[Any, Any]] = []
    used_new: set[int] = set()
    left_old: list[Any] = []
    for o in old:
        ident = _identity(o)
        match = None
        if ident is not None:
            match = next(
                (j for j, n in enumerate(new) if j not in used_new and _identity(n) == ident),
                None,
            )
        if match is None:
            left_old.append(o)
        else:
            used_new.add(match)
            pairs.append((o, new[match]))
    left_new = [n for j, n in enumerate(new) if j not in used_new]
    for o in left_old:
        match = next((i for i, n in enumerate(left_new) if _kind(n) == _kind(o)), None)
        if match is None:
            pairs.append((o, None))
        else:
            pairs.append((o, left_new.pop(match)))
    pairs.extend((None, n) for n in left_new)
    return pairs


def _context(item: dict, name_for: NameFor | None) -> str | None:
    for key in _CONTEXT_KEYS:
        if isinstance(item.get(key), str) and item[key]:
            return item[key]
    entity = item.get("entity")
    if isinstance(entity, str) and entity:
        return (name_for(entity) if name_for else None) or entity
    return None


def _label(ctx: str | None, path: list[str]) -> str:
    field = ".".join(path) or "value"
    return f"{ctx} · {field}" if ctx else field


def _walk(
    old: Any,
    new: Any,
    ctx: str | None,
    path: list[str],
    out: list[dict[str, Any]],
    name_for: NameFor | None,
    root: bool = False,
) -> None:
    if old == new:
        return
    if isinstance(old, dict) and isinstance(new, dict):
        if not root:
            own = _context(old, name_for) or _context(new, name_for)
            if own:
                ctx, path = own, []
        for key in [*old, *(k for k in new if k not in old)]:
            sub = [*path, str(key)]
            if key not in new:
                out.append(highlight(_label(ctx, sub), fmt(old[key]), None))
            elif key not in old:
                out.append(highlight(_label(ctx, sub), None, fmt(new[key])))
            else:
                _walk(old[key], new[key], ctx, sub, out, name_for)
        return
    if isinstance(old, list) and isinstance(new, list):
        if not any(isinstance(x, (dict, list)) for x in (*old, *new)):
            out.append(highlight(_label(ctx, path), fmt(", ".join(map(fmt, old))), fmt(", ".join(map(fmt, new)))))
            return
        field = path[-1] if path else None
        # Added/removed items: the list's own name is enough ("cards", not
        # "sections.cards"); the item description says the rest.
        whole = _label(ctx, path[-1:])
        for o, n in _pair_lists(old, new):
            if o is None:
                out.append(highlight(whole, None, describe(n, field)))
            elif n is None:
                out.append(highlight(whole, describe(o, field), None))
            else:
                _walk(o, n, ctx, path, out, name_for)
        return
    out.append(highlight(_label(ctx, path), fmt(old), fmt(new)))


def highlights(old: Any, new: Any, name_for: NameFor | None = None) -> list[dict[str, Any]]:
    """Changed leaf values between two configs, capped at MAX_HIGHLIGHTS."""
    out: list[dict[str, Any]] = []
    _walk(old, new, None, [], out, name_for, root=True)
    if len(out) > MAX_HIGHLIGHTS:
        rest = len(out) - (MAX_HIGHLIGHTS - 1)
        out = [*out[: MAX_HIGHLIGHTS - 1], highlight(f"… {rest} more changes")]
    return out


def present(
    change: Any,
    title: str,
    *,
    old: Any = None,
    new: Any = None,
    items: list[dict[str, Any]] | None = None,
    name_for: NameFor | None = None,
) -> Any:
    """Fill a PendingChange's sidebar fields (display_title, highlights,
    diff_yaml). With old + new both are computed; otherwise `items` (a short
    hand-written highlight list) is used as is."""
    change.display_title = title
    if old is not None and new is not None:
        change.highlights = highlights(old, new, name_for)
        change.diff_yaml = yaml_diff(old, new)
    elif items is not None:
        change.highlights = items
    return change


def _plain(data: Any) -> Any:
    """JSON round-trip so safe_dump never meets enums, sets, datetimes …"""
    return json.loads(json.dumps(data, default=str))


def to_yaml(data: Any) -> str:
    return yaml.safe_dump(_plain(data), sort_keys=False, allow_unicode=True, default_flow_style=False)


def yaml_diff(old: Any, new: Any) -> str:
    return "".join(
        difflib.unified_diff(
            to_yaml(old).splitlines(keepends=True),
            to_yaml(new).splitlines(keepends=True),
            fromfile="current",
            tofile="proposed",
        )
    )


def whole_yaml_diff(data: Any, *, added: bool) -> str:
    """Unified diff showing `data` as entirely added (or removed) YAML."""
    lines = to_yaml(data).splitlines(keepends=True)
    old, new = ([], lines) if added else (lines, [])
    return "".join(difflib.unified_diff(old, new, fromfile="current", tofile="proposed"))
