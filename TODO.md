# TODO

## Config-flow helpers (create/update/delete)

Only relevant for the panel chat: over MCP, HA's built-in *Home Assistant* API
(2026.12+) already covers config flows, so we don't duplicate it there.

Helpers that HA creates through a config-flow wizard (Settings → Helpers →
Create helper), as opposed to the `input_*` / counter / timer / schedule
helpers we already handle through their storage collections.

Examples of what users ask for:
- Template sensor / binary sensor: "average temperature of all rooms",
  "any window open"
- Group: "all living-room lights as one light"
- Utility meter: "electricity per day and per month"
- Integral (Riemann sum): kWh from a watt sensor, for the energy dashboard
- Threshold, derivative, min/max, statistics, trend, times of the day,
  switch-as-x, generic thermostat

How:
- Each is a config entry created by walking its config flow
  (`hass.config_entries.flow.async_init(domain, context={"source": "user"})`,
  then `async_configure` per step). Many start with a menu step (template:
  pick sensor / binary_sensor / …; group: pick light / switch / …).
- Propose tool stages the full answer set per step; apply walks the flow and
  fails cleanly if a step's schema doesn't accept the input.
- Update = options flow of the existing entry; delete = remove the entry.
- Undo: create → remove entry; update → options flow with the previous
  options; delete → not revertible (or re-create from stored options).
- Read side: list these helpers (config entries of helper domains) with their
  options so Claude can edit them.

Rough size: about a day.

## Smaller tool definitions

The ~55 tool definitions are ~12k tokens. They're prompt-cached, but the
first message of every chat (and every request after a 5-minute pause)
writes them to the cache again — about 6 ct per chat start on Opus 5.5.
Options: tool search with `defer_loading` (only core tools loaded up front),
shorter descriptions, merging the create/update/delete triplets.

## Test harness for HA 2026.11

pytest-homeassistant-custom-component is still on HA 2026.10.4 (0.13.375).
Installing HA 2026.11 on top fails twice: HA 2026.11 aliases `httpx` to
`httpx2` and refuses if httpx was imported first (respx does), and the
harness imports `_clear_logger_overwrites`, which 2026.11 removed. Wait for
a harness release that pins 2026.11, then bump requirements-test.txt.
The dev container already runs 2026.11.3 (manual / Playwright checks).

## Price table

`pricing.py` hardcodes per-model prices — neither the Models API nor any
other public endpoint returns prices. Update it when new models ship;
unknown models simply show no cost.

## MCP: try with claude.ai end to end

Verified against `/api/mcp` of the dev container only. Check with the real
claude.ai connector: tool permission prompts for apply_change, how
"claude.ai · <date>" chats look in the panel.
