"""E2E check of the panel against the dev HA container.

Covers: desktop split view and phone page navigation (incl. opening the
latest chat on entry, back staying on the list, browser back/forward),
the Changes sidebar / chips / phone bottom sheet, deleting a chat from the list, and the ⋮ menus.
With --live it also exercises retry and re-attaching to a running answer
after a reload — that makes a few real (cheap, Haiku) API calls.

Only touches chats it creates itself.

Prereqs: make ha-up, onboarding done, integration configured with an API key.
Usage:   .venv/bin/python dev/scripts/test_panel_e2e.py [--live]
"""
from __future__ import annotations

import asyncio
import sys

from playwright.async_api import Page, async_playwright
from test_scroll import PANEL_JS, login_if_needed

HA_URL = "http://localhost:8123"
LIVE = "--live" in sys.argv
LIVE_MODEL = "claude-haiku-4-5"
failures: list[str] = []
# Wide enough for list + chat + Changes sidebar next to HA's own sidebar.
WIDE = {"width": 1440, "height": 800}

# Changes for the sidebar/chip checks: c1 has the new backend fields
# (display_title, highlights, diff_yaml), c2 and c4 are old-style, c3 is
# applied with undo, c4 has no matching tool_use (orphan).
INJECT_CHANGES = """p => {
  p._activeSession.messages = [
    {role: 'user', content: [{type: 'text', text: 'do it'}]},
    {role: 'assistant', content: [
      {type: 'tool_use', id: 'tu1', name: 'propose_dashboard_update', input: {}},
      {type: 'tool_use', id: 'tu2', name: 'propose_device_update', input: {}},
      {type: 'tool_use', id: 'tu3', name: 'propose_entity_update', input: {}}]},
    {role: 'assistant', content: [{type: 'text', text: 'Staged.'}]},
  ];
  const ctx = Array.from({length: 12}, (_, i) => '   - tile_' + i).join('\\n');
  p._activeSession.pending_changes = [
    {id: 'c1', kind: 'dashboard_update', status: 'pending', summary: 's', source_tool_use_id: 'tu1',
     payload: {url_path: 'overview'}, display_title: 'Overview › Cameras',
     highlights: [{label: 'Camera', before: 'camera.old', after: 'camera.new'},
                  {label: 'Title', before: 'Front door', after: null},
                  {label: 'Badge', before: null, after: 'on'}],
     diff: '--- current\\n+++ proposed\\n@@ -1 +1 @@\\n-{}\\n+{"x": 1}',
     diff_yaml: '--- current\\n+++ proposed\\n@@ -1,16 +1,17 @@\\n views:\\n-  entity: camera.old\\n'
       + '+  entity: camera.new\\n+  name: Cam\\n' + ctx + '\\n end: true'},
    {id: 'c2', kind: 'device_update', status: 'pending', summary: 'y', source_tool_use_id: 'tu2',
     payload: {device_id: 'd', device_name: 'Plug', changes: {}},
     diff: '-  "name_by_user": null\\n+  "name_by_user": "Plug"'},
    {id: 'c3', kind: 'entity_update', status: 'accepted', summary: 'z', source_tool_use_id: 'tu3',
     payload: {entity_id: 'light.k'}, display_title: 'Kitchen light', undo: {kind: 'entity_update'},
     diff: '-  "name": "A"\\n+  "name": "B"'},
    {id: 'c4', kind: 'label_create', status: 'pending', summary: 'x', source_tool_use_id: 'gone',
     payload: {fields: {name: 'E2E'}, yaml: 'label:\\n  name: E2E\\n'}},
  ];
  p._resetChangesState();
  p._renderChat();
}"""


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"{'✓' if ok else '✗'} {name} {detail if not ok else ''}")
    if not ok:
        failures.append(name)


async def panel(page: Page):
    for _ in range(80):
        h = await page.evaluate_handle(PANEL_JS)
        if await h.evaluate("p => !!p && !!p.shadowRoot?.querySelector('.composer') && !!p._hass"):
            return h
        await page.wait_for_timeout(250)
    raise SystemExit("panel not found")


async def state(p) -> dict:
    return await p.evaluate(
        "p => ({view: p.getAttribute('data-view'), path: location.pathname,"
        " title: p._activeSession?.title, streaming: p._isStreaming})"
    )


async def wait_idle(p, page: Page, seconds: int = 90) -> None:
    for _ in range(seconds * 4):
        if not await p.evaluate("p => p._isStreaming"):
            return
        await page.wait_for_timeout(250)


async def make_session(p, title: str) -> str:
    return await p.evaluate(
        """async (p, title) => {
          const res = await p._send('claude_chat/create_session', {title});
          await p._loadSessions();
          return res.id;
        }""",
        title,
    )


async def main() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page(viewport=WIDE)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))

        await page.goto(f"{HA_URL}/claude-chat")
        await login_if_needed(page)
        await page.wait_for_timeout(3500)  # auth redirect round-trip
        p = await panel(page)

        # --- desktop: list and chat side by side, latest chat open -------
        sid = await make_session(p, "E2E panel test")
        other = await make_session(p, "E2E panel test 2")
        await page.goto(f"{HA_URL}/claude-chat")
        await page.wait_for_timeout(2500)
        p = await panel(page)
        s = await state(p)
        check("desktop: entering opens the latest chat", s["view"] == "chat" and s["path"].endswith(other), s)
        both = await p.evaluate(
            "p => [getComputedStyle(p.shadowRoot.querySelector('.list-page')).display,"
            " getComputedStyle(p.shadowRoot.querySelector('.main')).display,"
            " getComputedStyle(p.shadowRoot.querySelector('#back')).display]"
        )
        check("desktop: list and chat both visible, no back button",
              both[0] != "none" and both[1] != "none" and both[2] == "none", both)
        await p.evaluate("(p, sid) => p._navigate('/' + sid)", sid)
        await page.wait_for_timeout(1000)
        active = await p.evaluate("p => p.shadowRoot.querySelector('.session-row.active .session-title')?.textContent")
        check("desktop: open chat is highlighted in the list", active == "E2E panel test", active)

        # --- phone: separate pages with a back button ---------------------
        await page.set_viewport_size({"width": 400, "height": 800})
        await page.goto(f"{HA_URL}/claude-chat")
        await page.wait_for_timeout(2500)
        p = await panel(page)
        s = await state(p)
        check("phone: entering opens the latest chat", s["view"] == "chat" and s["path"].endswith(other), s)
        await p.evaluate("p => p.shadowRoot.querySelector('#back').click()")
        await page.wait_for_timeout(800)
        s = await state(p)
        check("phone: back → list, and it stays there", s["view"] == "list" and s["path"].endswith("/claude-chat"), s)
        await p.evaluate("(p, sid) => p._navigate('/' + sid)", sid)
        await page.wait_for_timeout(1000)
        s = await state(p)
        check("phone: tap a chat → its page", s["view"] == "chat" and s["path"].endswith(sid), s)
        await page.go_back()
        await page.wait_for_timeout(800)
        check("phone: browser back → list", (await state(p))["view"] == "list")
        await page.go_forward()
        await page.wait_for_timeout(1000)
        check("phone: browser forward → chat", (await state(p))["view"] == "chat")
        await page.set_viewport_size(WIDE)
        await page.wait_for_timeout(500)

        # Changes sidebar + chips (injected changes — nothing is applied).
        await page.set_viewport_size(WIDE)
        await p.evaluate("(p, sid) => p._navigate('/' + sid)", sid)
        await page.wait_for_timeout(800)
        await p.evaluate(INJECT_CHANGES)
        await page.wait_for_timeout(300)
        side = await p.evaluate(
            """p => {
              const sr = p.shadowRoot;
              const c = sr.querySelector('#changes').getBoundingClientRect();
              const m = sr.querySelector('.main').getBoundingClientRect();
              const l = sr.querySelector('.list-page').getBoundingClientRect();
              return {side: c.width > 300, beside: m.right <= c.left + 1, list: l.width > 0,
                      cards: sr.querySelectorAll('.pending-card, .tray-card, #messages .diff').length};
            }"""
        )
        check("desktop: Changes sidebar is shown next to chat and list",
              side["side"] and side["beside"] and side["list"], side)
        check("no inline diff cards or tray any more", side["cards"] == 0, side)
        chips = await p.evaluate(
            "p => [...p.shadowRoot.querySelectorAll('#messages .chip')].map(c => c.dataset.changeId)"
        )
        check("one chip per change, at its tool call; orphan last", chips == ["c1", "c2", "c3", "c4"], chips)
        last = await p.evaluate("p => p.shadowRoot.querySelector('#messages').lastElementChild?.dataset.changeId")
        check("orphan chip is at the end of the thread", last == "c4", last)
        titles = await p.evaluate(
            "p => [...p.shadowRoot.querySelectorAll('#messages .chip b')].map(b => b.textContent)"
        )
        check("chip titles: display_title, else derived", titles == ["Overview › Cameras", "Plug", "Kitchen light", "E2E"], titles)
        stat = await p.evaluate("p => p.shadowRoot.querySelector('.chip[data-change-id=c1] .stat')?.textContent")
        check("chip shows +N −M from diff_yaml", stat == "+2 −1", stat)
        tabs = await p.evaluate(
            "p => [...p.shadowRoot.querySelectorAll('#changes-tabs .tab')].map(t => t.textContent.trim())"
        )
        check("tabs count open and done", tabs == ["Open 3", "Done 1"], tabs)
        check("Apply all shown with >1 open", await p.evaluate("p => !!p.shadowRoot.querySelector('[data-act=apply-all]')"))
        hist = await page.evaluate("history.length")
        await p.evaluate("p => p.shadowRoot.querySelector('.chip[data-change-id=c2]').click()")
        await page.wait_for_timeout(200)
        sel = await p.evaluate(
            """p => ({item: p.shadowRoot.querySelector('.ch-item.sel')?.dataset.id,
                     chip: p.shadowRoot.querySelector('.chip.sel')?.dataset.changeId,
                     det: !!p.shadowRoot.querySelector('.ch-item.sel .ch-det .diff'),
                     apply: !!p.shadowRoot.querySelector('.ch-item.sel [data-act=apply]')})"""
        )
        check("clicking a chip expands its item in the sidebar",
              sel == {"item": "c2", "chip": "c2", "det": True, "apply": True}, sel)
        check("desktop: no history entry for the sidebar", await page.evaluate("history.length") == hist)
        await p.evaluate("p => p.shadowRoot.querySelector('.ch-item[data-id=c1] .ch-head').click()")
        await page.wait_for_timeout(200)
        c1 = await p.evaluate(
            """p => { const it = p.shadowRoot.querySelector('.ch-item.sel');
              return {id: it?.dataset.id, what: [...it.querySelectorAll('.what li')].map(li => li.textContent.trim()),
                      marks: it.querySelectorAll('.ln.d mark, .ln.a mark').length,
                      fold: it.querySelector('.fold')?.textContent.trim(),
                      pill: it.querySelector('.pill').textContent}; }"""
        )
        check("highlights render as a what-changes list",
              c1["id"] == "c1" and c1["what"] == ["Camera: camera.old → camera.new", "Title: removed (Front door)",
                                                   "Badge: added (on)"], c1)
        check("word-level marks in paired −/+ lines", c1["marks"] >= 2, c1)
        check("long unchanged runs fold", c1["fold"] == "⋯ 10 unchanged lines", c1)
        await p.evaluate("p => p.shadowRoot.querySelector('.ch-item.sel .fold').click()")
        await page.wait_for_timeout(100)
        check("fold expands", await p.evaluate("p => !p.shadowRoot.querySelector('.ch-item.sel .fold')"))
        await p.evaluate("p => p.shadowRoot.querySelector('[data-act=mode][data-mode=after]').click()")
        await page.wait_for_timeout(100)
        after = await p.evaluate(
            "p => [...p.shadowRoot.querySelectorAll('.ch-item.sel .ln span')].map(s => s.textContent).join('|')"
        )
        check("After mode shows only the new side", "camera.new" in after and "camera.old" not in after, after)
        await p.evaluate("p => p.shadowRoot.querySelector('[data-act=tab][data-tab=done]').click()")
        await page.wait_for_timeout(100)
        done = await p.evaluate(
            """p => ({items: [...p.shadowRoot.querySelectorAll('.ch-item')].map(i => i.dataset.id),
                     undo: !!p.shadowRoot.querySelector('.ch-item.sel [data-act=undo]'),
                     all: !!p.shadowRoot.querySelector('[data-act=apply-all]')})"""
        )
        check("Done tab lists the applied change with Undo, no Apply all",
              done == {"items": ["c3"], "undo": True, "all": False}, done)

        # Medium width: the chat list steps aside, ☰ shows it as an overlay.
        await page.set_viewport_size({"width": 1100, "height": 800})
        await page.wait_for_timeout(400)
        mid = await p.evaluate(
            """p => ({list: getComputedStyle(p.shadowRoot.querySelector('.list-page')).display,
                     toggle: getComputedStyle(p.shadowRoot.querySelector('#list-toggle')).display,
                     side: p.shadowRoot.querySelector('#changes').getBoundingClientRect().width})"""
        )
        check("medium width: list hidden, toggle shown, sidebar stays",
              mid["list"] == "none" and mid["toggle"] != "none" and mid["side"] > 300, mid)
        await p.evaluate("p => p.shadowRoot.querySelector('#list-toggle').click()")
        await page.wait_for_timeout(200)
        check("medium width: toggle shows the chat list", await p.evaluate(
            "p => getComputedStyle(p.shadowRoot.querySelector('.list-page')).display != 'none'"))
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(200)
        check("medium width: Esc hides the list again", await p.evaluate(
            "p => getComputedStyle(p.shadowRoot.querySelector('.list-page')).display == 'none'"))

        # Phone: a bar above the composer opens the sidebar as a bottom sheet.
        await page.set_viewport_size({"width": 400, "height": 800})
        await page.wait_for_timeout(600)
        ph = await p.evaluate(
            """p => ({side: getComputedStyle(p.shadowRoot.querySelector('#changes')).display,
                     bar: p.shadowRoot.querySelector('#changes-bar').hidden ? null
                          : p.shadowRoot.querySelector('#changes-bar').textContent})"""
        )
        check("phone: no sidebar, bar counts open changes",
              ph["side"] == "none" and (ph["bar"] or "").startswith("● 3 changes waiting"), ph)
        chat_path = (await state(p))["path"]
        hist = await page.evaluate("history.length")
        await p.evaluate("p => p.shadowRoot.querySelector('#changes-bar').click()")
        await page.wait_for_timeout(300)
        sheet = await p.evaluate(
            """p => { const r = p.shadowRoot.querySelector('#changes').getBoundingClientRect();
              return {open: p.hasAttribute('data-sheet'), h: Math.round(r.height), bottom: Math.round(r.bottom),
                      w: Math.round(r.width)}; }"""
        )
        check("phone: bar opens the bottom sheet",
              sheet["open"] and 500 < sheet["h"] < 640 and sheet["bottom"] == 800 and sheet["w"] == 400, sheet)
        check("phone: sheet pushes a history entry", await page.evaluate(
            "history.state?.claudeChatSheet === true && history.length") == hist + 1)
        await page.go_back()
        await page.wait_for_timeout(600)
        s = await state(p)
        check("phone: back closes the sheet, chat stays",
              s["view"] == "chat" and s["path"] == chat_path
              and await p.evaluate("p => !p.hasAttribute('data-sheet')"), s)
        await p.evaluate("p => p.shadowRoot.querySelector('.chip[data-change-id=c4]').click()")
        await page.wait_for_timeout(300)
        check("phone: chip opens the sheet on its item", await p.evaluate(
            "p => p.hasAttribute('data-sheet') && p.shadowRoot.querySelector('.ch-item.sel')?.dataset.id === 'c4'"))
        await p.evaluate("p => p.shadowRoot.querySelector('#changes-close').click()")
        await page.wait_for_timeout(400)
        check("phone: × closes the sheet and leaves no history entry", await page.evaluate(
            "!history.state?.claudeChatSheet") and await p.evaluate("p => !p.hasAttribute('data-sheet')"))
        await p.evaluate("p => p.shadowRoot.querySelector('#changes-bar').click()")
        await page.wait_for_timeout(200)
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(400)
        check("phone: Esc closes the sheet", await p.evaluate("p => !p.hasAttribute('data-sheet')"))
        await page.set_viewport_size(WIDE)
        await page.wait_for_timeout(600)

        # A chat with changes but no messages (proposed over MCP): chips only.
        await p.evaluate("(p, sid) => p._navigate('/' + sid)", other)
        await page.wait_for_timeout(800)
        await p.evaluate(
            """p => {
              p._activeSession.messages = [];
              p._activeSession.pending_changes = [
                {id: 'm1', kind: 'label_create', status: 'pending', summary: 'x',
                 payload: {fields: {name: 'MCP label'}, yaml: 'name: MCP label\\n'}},
                {id: 'm2', kind: 'service_call', status: 'pending', summary: 'y',
                 payload: {domain: 'light', service: 'turn_on', target: {entity_id: 'light.x'}}},
              ];
              p._resetChangesState();
              p._renderChat();
            }"""
        )
        mcp = await p.evaluate(
            "p => [...p.shadowRoot.querySelectorAll('#messages .chip')].map(c => c.dataset.changeId)"
        )
        check("chat without messages shows its changes as chips", mcp == ["m1", "m2"], mcp)
        await p.evaluate("(p, sid) => p._navigate('/' + sid)", sid)
        await page.wait_for_timeout(800)

        await p.evaluate("p => p.shadowRoot.querySelector('#chat-menu-btn').click()")
        await page.wait_for_timeout(200)
        check("chat ⋮ menu lists models", await p.evaluate("p => p.shadowRoot.querySelectorAll('#chat-menu [data-model]').length > 0"))

        # Delete from the list (desktop: the list is always visible).
        await p.evaluate("p => p.shadowRoot.querySelector('#list-menu-btn').click()")
        await page.wait_for_timeout(200)
        check("list ⋮ offers deleting empty chats", await p.evaluate(
            "p => /Delete empty chats/.test(p.shadowRoot.querySelector('#list-menu').textContent)"))
        await p.evaluate("p => p.shadowRoot.querySelector('#list-menu').hidden = true")
        await p.evaluate(
            """(p, sid) => {
              const idx = p._sessions.findIndex(s => s.id === sid);
              p.shadowRoot.querySelectorAll('.session-row')[idx].querySelector('.session-delete').click();
            }""",
            sid,
        )
        await page.wait_for_timeout(1200)
        gone = await p.evaluate("(p, sid) => !p._sessions.some(s => s.id === sid)", sid)
        check("trash icon deletes the chat", gone)
        await p.evaluate("(p, sid) => p._send('claude_chat/delete_session', {session_id: sid})", other)

        if LIVE:
            await page.goto(f"{HA_URL}/claude-chat/new")
            await page.wait_for_timeout(2500)
            p = await panel(page)
            await p.evaluate(f"p => {{ p._selectedModel = '{LIVE_MODEL}'; }}")
            before = await p.evaluate("async p => (await p._send('claude_chat/list_sessions')).sessions.map(s => s.id)")
            # Sent twice without waiting (double Enter while the chat is
            # being created): must create one chat with one message.
            await p.evaluate(
                "p => Promise.all([p._sendMessage('Antworte nur mit: ok'), p._sendMessage('Antworte nur mit: ok')])"
            )
            await wait_idle(p, page)
            await page.wait_for_timeout(500)
            live_sid = await p.evaluate("p => p._activeSessionId")
            check("first message creates the chat", bool(live_sid) and (await state(p))["path"].endswith(live_sid))
            dbl = await p.evaluate(
                """async (p, before) => {
                  const added = (await p._send('claude_chat/list_sessions')).sessions.filter(s => !before.includes(s.id));
                  const s = await p._send('claude_chat/get_session', {session_id: p._activeSessionId});
                  return {chats: added.length, users: s.messages.filter(m => m.role === 'user').length,
                          answered: s.messages.some(m => m.role === 'assistant'),
                          shown: p.shadowRoot.querySelectorAll('.message.assistant').length > 0,
                          streaming: p._isStreaming};
                }""",
                before,
            )
            check("double send in a new chat sends once and shows the answer",
                  dbl == {"chats": 1, "users": 1, "answered": True, "shown": True, "streaming": False}, dbl)
            check("cost is shown", await p.evaluate("p => p._activeSession.cost_usd > 0"))

            await p.evaluate("p => p.shadowRoot.querySelector('.user-actions .retry').click()")
            await page.wait_for_timeout(300)
            await wait_idle(p, page)
            users = await p.evaluate("p => p._activeSession.messages.filter(m => m.role === 'user').length")
            check("retry replaces instead of appending", users == 1, users)

            await p.evaluate(
                "p => p._sendMessage('Zähle von 1 bis 500, jede Zahl in einer eigenen Zeile, sonst nichts.')"
            )
            await page.wait_for_timeout(1500)
            await page.goto(f"{HA_URL}/claude-chat/{live_sid}")
            await page.wait_for_timeout(400)
            p = await panel(page)
            await page.wait_for_timeout(300)
            check("reload mid-answer re-attaches", (await state(p))["streaming"])
            await wait_idle(p, page, 120)
            last = await p.evaluate(
                """p => { const a = p._activeSession.messages.filter(m => m.role === 'assistant').pop();
                  return (a?.content || []).filter(b => b.type === 'text').map(b => b.text).join('').trim().split('\\n').pop(); }"""
            )
            check("re-attached answer completes", last == "500", last)
            await p.evaluate("(p, sid) => p._send('claude_chat/delete_session', {session_id: sid})", live_sid)

        check("no JS errors", not errors, errors)
        await browser.close()
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    asyncio.run(main())
