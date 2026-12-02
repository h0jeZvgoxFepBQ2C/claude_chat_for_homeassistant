"""E2E check of the panel against the dev HA container.

Covers: desktop split view and phone page navigation (incl. opening the
latest chat on entry, back staying on the list, browser back/forward),
the pinned approvals tray, deleting a chat from the list, and the ⋮ menus.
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
        page = await browser.new_page(viewport={"width": 1100, "height": 800})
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
        await page.set_viewport_size({"width": 1100, "height": 800})
        await page.wait_for_timeout(500)

        # Approvals tray (injected changes — nothing is applied).
        await p.evaluate("(p, sid) => p._navigate('/' + sid)", sid)
        await page.wait_for_timeout(800)
        await p.evaluate(
            """p => {
              p._activeSession.pending_changes = [
                {id: 'c1', kind: 'label_create', status: 'pending', summary: 'x',
                 payload: {fields: {name: 'E2E'}, yaml: 'label:\\n  name: E2E\\n'}},
                {id: 'c2', kind: 'device_update', status: 'pending', summary: 'y',
                 payload: {device_id: 'd', device_name: 'Plug', changes: {}},
                 diff: '-  "name_by_user": null\\n+  "name_by_user": "Plug"'},
              ];
              p._renderChat();
            }"""
        )
        cards = await p.evaluate("p => p.shadowRoot.querySelectorAll('.tray-card').length")
        check("tray shows one card per open change", cards == 2, cards)
        label = await p.evaluate("p => p.shadowRoot.querySelector('.messages .review-link')?.textContent")
        check("desktop: inline card says 'Review in side panel'", label == "Review in side panel", label)
        hist = await page.evaluate("history.length")
        await p.evaluate("p => p.shadowRoot.querySelector('.tray-card').click()")
        await page.wait_for_timeout(300)
        check("desktop: opening the review adds no history entry", await page.evaluate("history.length") == hist)
        side = await p.evaluate(
            """p => {
              const r = p.shadowRoot.querySelector('#review').getBoundingClientRect();
              const m = p.shadowRoot.querySelector('.main').getBoundingClientRect();
              return {review: r.width > 0, main: m.width > 0, beside: m.right <= r.left + 1,
                      pager: p.shadowRoot.querySelector('.review-pager .pos')?.textContent,
                      selected: p.shadowRoot.querySelector('.tray-card.selected') !== null};
            }"""
        )
        check("desktop: card opens the review side panel next to the chat",
              side["review"] and side["main"] and side["beside"] and side["selected"], side)
        check("desktop: pager shows 1 of 2", side["pager"] == "1 of 2", side["pager"])
        await p.evaluate("p => p.shadowRoot.querySelector('.review-pager .next').click()")
        await page.wait_for_timeout(100)
        pos = await p.evaluate("p => p.shadowRoot.querySelector('.review-pager .pos').textContent")
        check("desktop: pager steps to the next change", pos == "2 of 2", pos)
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(200)
        check("desktop: Esc closes the side panel", await p.evaluate(
            "p => !p.hasAttribute('data-review') && getComputedStyle(p.shadowRoot.querySelector('#review')).display == 'none'"))

        # Phone: the same review opens full-screen with a back arrow.
        await page.set_viewport_size({"width": 400, "height": 800})
        await page.wait_for_timeout(600)
        label = await p.evaluate("p => p.shadowRoot.querySelector('.messages .review-link')?.textContent")
        check("phone: inline card says 'Review'", label == "Review", label)
        chat_path = (await state(p))["path"]
        hist = await page.evaluate("history.length")
        await p.evaluate("p => p.shadowRoot.querySelector('.tray-card').click()")
        await page.wait_for_timeout(300)
        phone = await p.evaluate(
            """p => {
              const sr = p.shadowRoot;
              return {width: sr.querySelector('#review').getBoundingClientRect().width,
                      main: getComputedStyle(sr.querySelector('.main')).display,
                      back: getComputedStyle(sr.querySelector('#review-back')).display,
                      close: getComputedStyle(sr.querySelector('#review-close')).display,
                      footer: sr.querySelector('#review-footer').getBoundingClientRect().bottom <= innerHeight + 1};
            }"""
        )
        check("phone: review is full-screen with a back button",
              phone["width"] >= 399 and phone["main"] == "none" and phone["back"] != "none"
              and phone["close"] == "none" and phone["footer"], phone)
        await p.evaluate("p => p.shadowRoot.querySelector('#review-back').click()")
        await page.wait_for_timeout(200)
        s = await state(p)
        check("phone: back closes the review, chat stays", s["view"] == "chat" and await p.evaluate(
            "p => !p.hasAttribute('data-review')"), s)
        check("phone: ← leaves no extra history entry", await page.evaluate(
            "!history.state?.claudeChatReview") and s["path"] == chat_path, s)

        # Browser / hardware back closes the review and stays in the chat.
        await p.evaluate("p => p.shadowRoot.querySelector('.tray-card').click()")
        await page.wait_for_timeout(300)
        check("phone: opening the review pushes a history entry", await page.evaluate(
            "history.state?.claudeChatReview === true && history.length") == hist + 1)
        await page.go_back()
        await page.wait_for_timeout(800)
        s = await state(p)
        check("phone: browser back closes the review, chat stays",
              s["view"] == "chat" and s["path"] == chat_path
              and await p.evaluate("p => !p.hasAttribute('data-review')"), s)
        await page.set_viewport_size({"width": 1100, "height": 800})
        await page.wait_for_timeout(600)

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
