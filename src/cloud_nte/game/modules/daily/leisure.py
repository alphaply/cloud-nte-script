"""Navigate the observed F5 leisure catalogue without entering a game route."""

from cloud_nte.game.modules.daily.daily import open_city
from cloud_nte.runtime.browser import TaskError

CATALOGUE = (0.15, 0.27, 0.69, 0.57)


async def open_leisure(game, name):
    await open_city(game)
    label = await game.wait_text("都市闲趣", contains=True)
    for offset in (0.0, 0.04):
        await game.tap(label.x, min(0.9, label.y + offset), hover_settle=0.25, press_ms=120)
        try:
            await game.wait_text("都市闲趣", (0.2, 0.1, 0.25, 0.1), timeout=6 if offset == 0.0 else 15)
            break
        except TaskError as exc:
            if exc.code != "game_page_not_recognized" or offset > 0:
                raise
            fresh = await game.find("都市闲趣", fresh=True, contains=True)
            if fresh:
                label = fresh
    await game.scroll(-1200, x=0.79, y=0.55)
    for page in range(6):
        target = await game.find(name, CATALOGUE, fresh=True, score=0.85)
        if target:
            await game.tap(target.x, target.y)
            return
        if page < 5:
            await game.scroll(600, x=0.79, y=0.65)
    raise TaskError("leisure_entry_missing", f"都市闲趣列表未找到{name}，跳过此入口")
