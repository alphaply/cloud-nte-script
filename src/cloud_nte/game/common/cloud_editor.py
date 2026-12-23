"""The cloud provider's text editor is a DOM layer, absent from the video stream."""

import asyncio
import inspect
import re

from playwright.async_api import Error as PlaywrightError

# Only classify the provider's *visible* full-screen editor. Do not read or
# return the field's contents or search for an arbitrary page-wide Cancel.
_EDITOR = """() => {
    const video = document.querySelector('#gameVideo video');
    if (!video || document.hidden) return '';
    const b = video.getBoundingClientRect();
    const hit = (x, y) => document.elementFromPoint(b.x + x*b.width, b.y + y*b.height);
    const cover = hit(.5, .5);
    if (!cover?.matches('.cover-panel') || hit(.365, .69) !== cover) return '';
    const input = hit(.4, .027), cancel = hit(.956, .027), confirm = hit(.87, .027);
    if (!input?.matches('input[type=text], input:not([type])') ||
        !cancel?.matches('a.btn.cancel') || cancel.innerText.trim() !== '取消' ||
        !confirm?.matches('a.btn.confirm') || confirm.innerText.trim() !== '确认') return '';
    return input.value.length ? 'filled' : 'empty';
}"""


async def editor_state(page) -> str:
    """Metadata only. A video-only inspection source has no browser editor."""
    if not inspect.iscoroutinefunction(getattr(page, "evaluate", None)):
        return ""
    state = await page.evaluate(_EDITOR)
    return state if state in ("empty", "filled") else ""


async def dismiss_editor(browser, *, expected="empty") -> bool:
    """Click the editor's own cancel only. Never blur, submit or replay a game input."""
    page = browser.page
    cancel = page.locator("a.btn.cancel:visible", has_text=re.compile(r"^\s*取消\s*$"))
    if expected not in ("empty", "filled") or await cancel.count() != 1:
        return False
    if await editor_state(page) != expected:
        return False
    try:
        await cancel.click(timeout=1000, delay=90)
        for _ in range(8):
            await asyncio.sleep(0.05)
            if not await editor_state(page) and not await cancel.count():
                # The cover can swallow the mouse-up that opened the editor.
                await browser.input.release()
                return True
    except PlaywrightError:
        return False
    return False
