"""E2E check of the panel against the dev HA container.

Covers: list ⇄ chat navigation (incl. browser back/forward and deep links),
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
        check("starts on the list", (await state(p))["view"] == "list")

        sid = await make_session(p, "E2E panel test")
        await p.evaluate("(p, sid) => p._navigate('/' + sid)", sid)
        await page.wait_for_timeout(1000)
        s = await state(p)
        check("open chat → own URL", s["view"] == "chat" and s["path"].endswith(sid), s)

        await p.evaluate("p => p.shadowRoot.querySelector('#back').click()")
        await page.wait_for_timeout(600)
        check("back → list", (await state(p))["view"] == "list")
        await page.go_forward()
        await page.wait_for_timeout(1000)
        check("browser forward → chat", (await state(p))["view"] == "chat")
        await page.go_back()
        await page.wait_for_timeout(600)
        check("browser back → list", (await state(p))["view"] == "list")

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
        await p.evaluate("p => p.shadowRoot.querySelector('.tray-card').click()")
        await page.wait_for_timeout(200)
        check("card opens preview sheet", await p.evaluate("p => !!p.shadowRoot.querySelector('.tray-sheet .pending-card')"))

        await p.evaluate("p => p.shadowRoot.querySelector('#chat-menu-btn').click()")
        await page.wait_for_timeout(200)
        check("chat ⋮ menu lists models", await p.evaluate("p => p.shadowRoot.querySelectorAll('#chat-menu [data-model]').length > 0"))

        # Delete from the list.
        await p.evaluate("p => p._navigate('')")
        await page.wait_for_timeout(800)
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
        check("trash icon deletes the chat", gone and (await state(p))["view"] == "list")

        if LIVE:
            await page.goto(f"{HA_URL}/claude-chat/new")
            await page.wait_for_timeout(2500)
            p = await panel(page)
            await p.evaluate(f"p => {{ p._selectedModel = '{LIVE_MODEL}'; }}")
            await p.evaluate("p => p._sendMessage('Antworte nur mit: ok')")
            await wait_idle(p, page)
            live_sid = await p.evaluate("p => p._activeSessionId")
            check("first message creates the chat", bool(live_sid) and (await state(p))["path"].endswith(live_sid))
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
