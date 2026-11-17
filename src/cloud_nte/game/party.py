"""Observed preset switching with a durable restoration journal."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from cloud_nte.browser import TaskError
from cloud_nte.game.automatic_combat import party_names
from cloud_nte.game.visual import TextHit

SLOT_Y = tuple((277 + 90 * index) / 1080 for index in range(6))


def selected_slot(frame):
    """The observed preset rail has one magenta ring; an ambiguous rail is unsafe."""
    import numpy as np

    pixels = frame.pixels if hasattr(frame, "pixels") else frame
    height, width = pixels.shape[:2]
    scores = []
    for y in SLOT_Y:
        roi = pixels[round((y - .035) * height):round((y + .035) * height),
                     round(.041 * width):round(.082 * width)].astype("float32")
        b, g, r = roi[..., 0], roi[..., 1], roi[..., 2]
        scores.append(float(np.mean((r > 140) & (r > g * 1.65) & (b > 70))))
    order = sorted(range(6), key=lambda i: scores[i], reverse=True)
    if scores[order[0]] < .035 or scores[order[0]] < scores[order[1]] * 2 + .015:
        raise TaskError("party_preset_unreadable", "无法确认当前编队预设，未切换队伍")
    return order[0] + 1


async def open_party(game):
    if not await game.find("编队", (0, 0, .2, .12), fresh=True) and await game.map_ready():
        # L was verified against the current keybindings and the actual panel.
        # A remapped/ignored shortcut falls back to the observed phone tile.
        await game.press("l")
        try:
            await game.wait_text("快捷编队", (.05, .87, .2, .1), timeout=5)
            await asyncio.sleep(.6)
            return
        except TaskError as error:
            if error.code != "game_page_not_recognized":
                raise
    for attempt in range(3):
        if not await game.find("编队", (0, 0, .2, .12), fresh=True):
            await game.phone()
            label = await game.wait_text("编队", (.82, .64, .11, .15))
            # The label sits on the edge of the phone tile. Target its observed
            # icon center so the menu animation cannot swallow the lower edge.
            await asyncio.sleep(.6)
            label = await game.wait_text("编队", (.82, .64, .11, .15))
            game.ctx.log(f"打开编队：已确认手机入口 ({label.x:.3f}, {label.y:.3f})")
            await game.tap(label.x, label.y-.06, settle=1.2)
        try:
            await game.wait_text("快捷编队", (.05, .87, .2, .1), timeout=6)
            await asyncio.sleep(1)
            return
        except TaskError:
            if attempt == 2 or not await game.find("环期赏令", (.7, .2, .28, .5), fresh=True):
                await game.capture_evidence("party_open_failed")
                raise


async def _read_party(game, *, require_active=False):
    await game.wait_text("编队", (0, 0, .2, .12))
    if require_active and not await game.find("已启用", (.23, .88, .17, .08), fresh=True):
        raise TaskError("party_not_active", "当前显示的是队伍预览，不能作为原编队保存")
    slot = selected_slot((await game.frame(fresh=True)).pixels)
    # Crop the labels, not the decorative level/name text elsewhere in the panel.
    hits = await game.texts((.18, .62, .69, .15))
    # The rare single glyph 翳 is missed by the OCR detector. This self-captured
    # label template fills only an otherwise empty name slot, never overwrites OCR.
    import cv2

    frame = await game.frame()
    template = cv2.imread(str(Path(__file__).parent / "assets" / "party_name_yi.png"))
    scale = frame.height / 1080
    template = cv2.resize(template, None, fx=scale, fy=scale)
    left, top = round(.18 * frame.width), round(.62 * frame.height)
    roi = frame.pixels[top:round(.77 * frame.height), left:round(.87 * frame.width)]
    result = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
    _, confidence, _, (x, y) = cv2.minMaxLoc(result)
    if confidence >= .94:
        hits = [*hits, TextHit("翳", confidence, (left+x+template.shape[1]/2)/frame.width,
                              (top+y+template.shape[0]/2)/frame.height, 0, 0)]
    names = party_names(hits)
    if len(names) != 4:
        raise TaskError("party_members_unreadable", "未读清四个角色，保持原队伍")
    return {"slot": slot, "members": list(names)}


async def read_party(game, *, require_active=False):
    for attempt in range(3):
        try:
            return await _read_party(game, require_active=require_active)
        except TaskError as error:
            if attempt == 2 or error.code == "party_not_active":
                await game.capture_evidence("party_read_failed")
                raise
            await asyncio.sleep(.6)


async def inspect_preset(game, slot):
    if not 1 <= slot <= len(SLOT_Y):
        raise TaskError("party_preset_unsupported", "当前已适配可见的第 1–6 个预设")
    await open_party(game)
    await game.tap(.063, SLOT_Y[slot - 1])
    await asyncio.sleep(1)
    first = await read_party(game)
    await asyncio.sleep(.3)
    second = await read_party(game)
    if first != second or second["slot"] != slot:
        raise TaskError("party_preview_changed", "编队预览未稳定，未切换队伍")
    return second


async def activate(game, expected):
    observed = await inspect_preset(game, expected["slot"])
    if observed != expected:
        raise TaskError("party_members_changed", "预设角色已改变，停止切换以便重新核对")
    if not await game.find("已启用", (.23, .88, .17, .08), fresh=True):
        await game.click_text("选择队伍", (.23, .88, .17, .08))
        await game.wait_text("已启用", (.23, .88, .17, .08))
    # Closing/reopening verifies the actual active preset, not merely its preview.
    await game.press("Escape")
    await game.ensure_map()
    await open_party(game)
    if await read_party(game, require_active=True) != expected:
        raise TaskError("party_activation_unconfirmed", "切队后的编队与目标不一致")
    await game.press("Escape")
    await game.ensure_map()
    game.ctx.combat_party = None


async def journal(game, snapshot):
    if game.ctx.persist_state is None:
        raise TaskError("state_unconfirmed", "缺少持久化确认，未切换队伍")
    await game.ctx.persist_state("party_recovery", "active", snapshot)
    if game.ctx.account_state is None:
        game.ctx.account_state = {}
    game.ctx.account_state["party_recovery"] = snapshot


async def restore_pending(game):
    snapshot = (game.ctx.account_state or {}).get("party_recovery")
    if not snapshot:
        return
    phase = "exit"
    try:
        await game.browser.input.release()
        from cloud_nte.game.heist import retreat_if_inside

        await retreat_if_inside(game)
        phase = "activate"
        await activate(game, snapshot["original"])
        await journal(game, {})
        game.ctx.log("已核对并恢复原编队")
    except Exception as exc:
        await game.capture_evidence("party_restore_unconfirmed")
        raise TaskError("party_restore_unconfirmed", "原编队恢复未确认，保留恢复记录并停止后续任务",
                        details={"phase": phase, "cause": getattr(exc, "code", type(exc).__name__),
                                 **getattr(exc, "details", {})}) from exc


async def finish_restore(game):
    game.ctx.emit({"type": "cleanup", "message": "正在退出粉爪并恢复原编队"})

    async def bounded():
        try:
            async with asyncio.timeout(85):
                for attempt in range(2):
                    try:
                        await restore_pending(game)
                        return
                    except TaskError as error:
                        if attempt or error.details.get("cause") not in {
                            "game_page_not_recognized", "party_activation_unconfirmed", "map_not_ready"
                        }:
                            raise
                        game.ctx.log("恢复页面暂未稳定，重新读取原预设后核对恢复")
                        await game.browser.input.release()
                        await asyncio.sleep(.5)
        except TimeoutError as error:
            await game.browser.input.release()
            await game.capture_evidence("party_restore_timeout")
            raise TaskError("party_restore_unconfirmed", "恢复原队伍超时，保留恢复记录",
                            details={"cause": "cleanup_timeout"}) from error

    task = asyncio.create_task(bounded())
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        # Cancellation stops the route, but the restoration has its own bounded grace.
        await task
        raise


@asynccontextmanager
async def temporary_party(game, config, validate):
    await restore_pending(game)
    await game.ensure_map()
    await open_party(game)
    original = await read_party(game, require_active=True)
    target = await inspect_preset(game, config.team_slot)
    roles = validate(target["members"], config)
    await journal(game, {"original": original, "target": target, "reason": "heist"})
    try:
        await activate(game, target)
        yield roles
    finally:
        await finish_restore(game)
