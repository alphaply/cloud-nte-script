"""Heist explicitly authorized item revival."""

import asyncio
import time

from cloud_nte.browser import TaskError
from cloud_nte.game.combat_hud import bar_health, portrait_state, reference_frame
from cloud_nte.game.visual import normalized_text


def revive_controls(hits):
    heading = any(h.score >= .9 and normalized_text(h.text) == "使用复活道具"
                  and .18 < h.y < .3 for h in hits)
    use = [h for h in hits if h.score >= .9 and normalized_text(h.text) == "使用"
           and .5 < h.x < .8 and .58 < h.y < .82]
    return use[0] if heading and len(use) == 1 else None


async def revive_character(game, slot, *, use_item=True):
    """Consume once only on the actual revival dialog, then verify the result."""
    first = await game.texts((.2, .18, .6, .65), fresh=True)
    button = revive_controls(first)
    if button is None:
        return False
    await asyncio.sleep(.15)
    button = revive_controls(await game.texts((.2, .18, .6, .65), fresh=True))
    if button is None:
        return False
    await game.capture_evidence("heist_revive_prompt")
    if not use_item:
        raise TaskError("heist_revive_item_skipped", "本次路线诊断遇到复活窗口，已保留道具并记录现场")
    game.ctx.log(f"粉爪：使用持有的复活道具恢复 {slot} 号位")
    await game.tap(button.x, button.y, settle=.3)
    # A successful use closes the dialog. Never issue another Use while its
    # result is pending; that could consume a second item after a delayed frame.
    deadline, stable, selected = time.monotonic()+10, 0, False
    while time.monotonic() < deadline:
        frame = await game.frame(fresh=True)
        pixels = reference_frame(frame.pixels)
        active, _, _ = portrait_state(pixels)
        fraction, _ = bar_health(pixels[1003:1030, 805:1120])
        if active == slot and fraction is not None and fraction > 0:
            stable += 1
            if stable >= 2:
                game.ctx.log(f"粉爪：已确认 {slot} 号位复活，继续当前流程")
                return True
        else:
            stable = 0
            if active is not None and active != slot and not selected:
                # Some item dialogs revive without automatically switching.
                await game.press(str(slot), settle=.3)
                selected = True
        await asyncio.sleep(.2)
    raise TaskError("heist_revive_unconfirmed", "复活道具已点击使用，但结果未确认，保留现场")
