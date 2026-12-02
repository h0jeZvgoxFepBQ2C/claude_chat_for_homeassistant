"""Capture the README screenshots from the live dev HA container.

Runs two real conversations (a few cents of API usage on the default model,
effort "low"), then shoots the chat (desktop: list + chat side by side), the
approvals tray, the change preview, the ⋮ menu, and a phone-sized list + chat.
Nothing is applied. The chat list only shows the chats created by this run
(filtered in the browser — other chats stay untouched).

Prereqs:
  - `make ha-up`, onboarding done, Claude Chat configured with an API key
  - a dashboard with url_path "dashboard-test" (the dev config has one)
  - `.venv/bin/playwright install chromium`

Usage:
  .venv/bin/python dev/scripts/screenshots.py

Outputs PNGs to ./screenshots/.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import Page, async_playwright
from test_scroll import PANEL_JS, login_if_needed

OUT = Path(__file__).resolve().parents[2] / "screenshots"
OUT.mkdir(exist_ok=True)

HA_URL = "http://localhost:8123"
WIDE = {"width": 1280, "height": 800}
PHONE = {"width": 400, "height": 860}

SENSOR_QUESTION = "Which temperature sensors do I have, and what do they read right now?"
CHANGE_REQUEST = (
    "Add a gauge card for the living room temperature to my test dashboard, "
    "and create a 'Vacation mode' toggle helper."
)


async def panel(page: Page):
    for _ in range(80):
        h = await page.evaluate_handle(PANEL_JS)
        if await h.evaluate("p => !!p && !!p.shadowRoot?.querySelector('.composer') && !!p._hass"):
            return h
        await page.wait_for_timeout(250)
    raise SystemExit("Claude Chat panel not found")


async def shot(page: Page, name: str) -> None:
    path = OUT / f"{name}.png"
    await page.screenshot(path=str(path))
    print(f"  ✓ {path.name}")


# Show only this run's chats in the list (browser-side filter).
KEEP_ONLY_OUR_CHATS = """p => {
  window.__keep = [];
  const load = p._loadSessions.bind(p);
  p._loadSessions = async () => {
    await load();
    p._sessions = p._sessions.filter(s => window.__keep.includes(s.id));
    p._renderList();
  };
  p._sessions = [];
  p._renderList();
}"""


async def keep(p, session_id: str) -> None:
    await p.evaluate("(p, id) => { window.__keep.push(id); return p._loadSessions(); }", session_id)


async def ask(page: Page, p, text: str) -> None:
    await p.evaluate("(p, t) => p._sendMessage(t)", text)
    await page.wait_for_timeout(500)
    for _ in range(600):  # up to 2.5 min
        if not await p.evaluate("p => p._isStreaming"):
            break
        await page.wait_for_timeout(250)
    await page.wait_for_timeout(800)


async def new_chat(page: Page, p) -> None:
    await p.evaluate("p => p._navigate('/new')")
    await page.wait_for_timeout(600)
    # Default model, low effort (cheaper, and plenty for these requests).
    await p.evaluate("p => { p._effort = 'low'; p._renderHeader(); }")


async def main() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        context = await browser.new_context(viewport=WIDE, color_scheme="dark")
        page = await context.new_page()
        await page.goto(f"{HA_URL}/claude-chat", wait_until="domcontentloaded")
        await login_if_needed(page)
        await page.wait_for_timeout(3500)  # auth redirect round-trip
        p = await panel(page)
        created: list[str] = []
        await new_chat(page, p)
        await p.evaluate(KEEP_ONLY_OUR_CHATS)

        print("→ sensor question")
        await new_chat(page, p)
        await ask(page, p, SENSOR_QUESTION)
        created.append(await p.evaluate("p => p._activeSessionId"))
        await keep(p, created[-1])
        await page.wait_for_timeout(300)
        await shot(page, "01_answer")

        print("→ two changes for approval")
        await new_chat(page, p)
        await ask(page, p, CHANGE_REQUEST)
        created.append(await p.evaluate("p => p._activeSessionId"))
        await keep(p, created[-1])
        await page.wait_for_timeout(300)
        cards = await p.evaluate("p => p.shadowRoot.querySelectorAll('.tray-card').length")
        print(f"  {cards} card(s) in the tray")
        await shot(page, "02_approvals_tray")

        if cards:
            await p.evaluate("p => p.shadowRoot.querySelector('.tray-card').click()")
            await page.wait_for_timeout(400)
            await shot(page, "03_change_preview")
            await p.evaluate("p => p.shadowRoot.querySelector('.tray-close')?.click()")
            await page.wait_for_timeout(200)

        await p.evaluate("p => p.shadowRoot.querySelector('#chat-menu-btn').click()")
        await page.wait_for_timeout(300)
        await shot(page, "04_chat_menu")
        await p.evaluate("p => p.shadowRoot.querySelector('#chat-menu').hidden = true")

        print("→ phone")
        await page.set_viewport_size(PHONE)
        await page.wait_for_timeout(600)
        await p.evaluate("p => p.shadowRoot.querySelector('#back').click()")
        await page.wait_for_timeout(800)
        await shot(page, "06_mobile_list")
        await p.evaluate("(p, sid) => p._navigate('/' + sid)", created[1])
        await page.wait_for_timeout(1500)
        await shot(page, "07_mobile_chat")

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
