"""Readable change summaries for the Changes sidebar (pure functions)."""
from __future__ import annotations

from custom_components.claude_chat.change_summary import (
    MAX_HIGHLIGHTS,
    MAX_VALUE_CHARS,
    highlights,
    yaml_diff,
)


def _view(cards):
    """A dashboard with one view (the root dict itself is never used as
    label context — it's the change's display_title already)."""
    return {"views": [{"title": "Kinder", "path": "kinder", "cards": cards}]}


def test_entity_swap_inside_card():
    old = _view([{"type": "thermostat", "title": "Kinder-Schlafzimmer", "entity": "climate.alt"}])
    new = _view([{"type": "thermostat", "title": "Kinder-Schlafzimmer", "entity": "climate.neu"}])
    assert highlights(old, new) == [
        {"label": "Kinder-Schlafzimmer · entity", "before": "climate.alt", "after": "climate.neu"}
    ]


def test_entity_swap_without_title_uses_friendly_name():
    old = {"cards": [{"type": "tile", "entity": "light.a"}]}
    new = {"cards": [{"type": "tile", "entity": "light.b"}]}
    names = {"light.a": "Stehlampe", "light.b": "Deckenlicht"}
    assert highlights(old, new, names.get) == [
        {"label": "Stehlampe · entity", "before": "light.a", "after": "light.b"}
    ]


def test_title_change():
    old = {"views": [{"title": "Wohnzimmer", "cards": []}]}
    new = {"views": [{"title": "Wohnbereich", "cards": []}]}
    assert highlights(old, new) == [
        {"label": "Wohnzimmer · title", "before": "Wohnzimmer", "after": "Wohnbereich"}
    ]


def test_removed_and_added_card():
    heading = {"type": "heading", "heading": "Neuer Abschnitt"}
    tile = {"type": "tile", "entity": "light.a"}
    out = highlights(_view([tile, heading]), _view([tile]))
    assert out == [{"label": "Kinder · cards", "before": "card 'Neuer Abschnitt' (heading)", "after": None}]
    out = highlights(_view([tile]), _view([heading, tile]))
    assert out == [{"label": "Kinder · cards", "before": None, "after": "card 'Neuer Abschnitt' (heading)"}]


def test_reorder_matches_by_key():
    a = {"type": "tile", "entity": "light.a"}
    b = {"type": "tile", "entity": "light.b"}
    c = {"type": "heading", "heading": "Oben"}
    assert highlights(_view([a, b, c]), _view([c, b, a])) == []
    # Reorder plus one real change: only the change shows.
    b2 = {**b, "name": "Bett"}
    assert highlights(_view([a, b, c]), _view([c, b2, a])) == [
        {"label": "light.b · name", "before": None, "after": "Bett"}
    ]


def test_scalar_lists_and_leaf_types():
    out = highlights({"labels": ["a", "b"], "on": True}, {"labels": ["a", "c"], "on": False})
    assert out == [
        {"label": "labels", "before": "a, b", "after": "a, c"},
        {"label": "on", "before": "true", "after": "false"},
    ]


def test_truncation_and_cap():
    long = "x" * 200
    (h,) = highlights({"name": "a"}, {"name": long})
    assert len(h["after"]) == MAX_VALUE_CHARS and h["after"].endswith("…")

    old = {f"k{i}": i for i in range(30)}
    new = {f"k{i}": i + 1 for i in range(30)}
    out = highlights(old, new)
    assert len(out) == MAX_HIGHLIGHTS
    assert out[-1] == {"label": f"… {30 - MAX_HIGHLIGHTS + 1} more changes", "before": None, "after": None}


def test_yaml_diff():
    diff = yaml_diff({"alias": "Küche", "mode": "single"}, {"alias": "Küche", "mode": "restart"})
    assert diff.startswith("--- current\n+++ proposed\n")
    assert "-mode: single" in diff and "+mode: restart" in diff
    assert "alias: Küche" in diff  # allow_unicode, unchanged context line
    assert yaml_diff({"a": 1}, {"a": 1}) == ""


def test_dashboard_and_view_titles():
    from custom_components.claude_chat.tools import _dashboard_title, _view_title

    assert _dashboard_title("lovelace", {"title": "Overview"}, {}) == "Overview"
    assert _dashboard_title("lovelace", {"title": "Overview"}, {"title": "Zuhause"}) == "Zuhause"
    assert _dashboard_title("dashboard-kinder", {"title": "Kinder"}, {}) == "Kinder"
    assert _view_title({"path": "bad"}, None, 0) == "bad"
    assert _view_title({"cards": []}, {"title": "Alt"}, 0) == "Alt"
    assert _view_title({}, {}, 2) == "View 3"


def test_added_item_label_uses_list_name_only():
    old = {"sections": [{"type": "grid", "cards": [{"type": "heading"}]}]}
    new = {"sections": [{"type": "grid", "cards": [{"type": "heading"}, {"type": "gauge", "name": "Temp"}]}]}
    assert highlights(old, new) == [{"label": "cards", "before": None, "after": "card 'Temp' (gauge)"}]
