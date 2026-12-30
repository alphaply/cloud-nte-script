"""Observed preset switching with a durable restoration journal."""

import asyncio
import time
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from cloud_nte.game.combat.automatic_combat import PARTY_COLUMNS, party_name_slots, party_names
from cloud_nte.game.common.visual import (
    TextHit,
    ensure_game_focus,
    focus_details,
    load_template,
    normalized_text,
)
from cloud_nte.runtime.browser import TaskError

SLOT_Y = tuple((277 + 90 * index) / 1080 for index in range(6))
ACTION_REGION = (.23, .88, .17, .08)
SELECT_BUTTON = (.315, .925)


class PartyPanel(NamedTuple):
    slot: int | None
    active: bool


@lru_cache
def button_template(name):
    path = Path(__file__).resolve().parents[1] / "assets" / f"party_button_{name}.png"
    return load_template(path, grayscale=True)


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


def panel_state(frame):
    """Read the highlighted preset and footer button from one game frame."""
    import cv2

    height = frame.pixels.shape[0]
    band = frame.pixels[round(480 * height / 540):round(520 * height / 540)]
    gray = cv2.cvtColor(cv2.resize(band, (960, 40), interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2GRAY)

    def matches(name, left, right):
        scores = cv2.matchTemplate(gray[:, left:right], button_template(name), cv2.TM_CCOEFF_NORMED)
        return cv2.minMaxLoc(scores)[1] >= .88

    if not matches("quick", 71, 168):
        return None
    active = matches("active", 250, 350)
    if not active and not matches("select", 250, 350):
        return None
    try:
        return PartyPanel(selected_slot(frame), active)
    except TaskError:
        return PartyPanel(None, active)


async def wait_panel(game, *, slot=None, active=None, timeout=2.5, reuse=False, require_slot=False):
    def expected(state):
        return (state and (not require_slot or state.slot is not None)
                and (slot is None or state.slot == slot) and (active is None or state.active == active))

    deadline = time.monotonic() + timeout
    while True:
        frame = getattr(game, "current", None) if reuse else None
        if frame is None:
            frame = await game.frame(fresh=True)
        reuse = False
        state = panel_state(frame)
        if expected(state):
            return state
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(.1)
    # Changed footer artwork can still be recognized by its two labels.
    if state is None and await game.find("快捷编队", (.05, .87, .2, .1)):
        button = await game.find(["已启用", "选择队伍"], ACTION_REGION)
        if button:
            is_active = normalized_text(button.text) == "已启用"
            try:
                state = PartyPanel(selected_slot(frame), is_active)
            except TaskError:
                state = PartyPanel(None, is_active)
            if expected(state):
                return state
    return None


async def open_party(game):
    await ensure_game_focus(game)
    game.ctx.heist_party = None
    game.ctx.heist_health = None
    game.ctx.combat_party = game.ctx.combat_party_slot = None
    await game.press("l", settle=.12)
    if state := await wait_panel(game, timeout=6):
        return state
    await game.phone()
    region = (.82, .64, .11, .15)
    label = await game.wait_text("编队", region)
    point = (label.x, label.y - .06)
    last_page = "手机菜单"
    for attempt in range(2):
        await game.tap(*point, settle=.35, hover_settle=.30, press_ms=150)
        if state := await wait_panel(game):
            return state
        # A second tap is meaningful only while the same phone tile is still visible.
        for _ in range(2):
            label = await game.find("编队", region, fresh=True)
            if not label or abs(label.x - point[0]) > .02 or abs(label.y - .06 - point[1]) > .02:
                last_page = "切页中或页面未识别"
                break
            last_page = "手机菜单"
        if last_page != "手机菜单" or attempt:
            if state := await wait_panel(game, timeout=6):
                return state
            break
    shot = await game.capture_evidence("party_open_failed", required=True)
    raise TaskError("party_open_failed", f"未打开编队页面，最后识别为{last_page}",
                    details={"tap_point": point, "last_page": last_page, "screenshot": shot,
                             "focus": await focus_details(game), "screenshot_source": "party_open_failed"})


async def _read_party(game, *, require_active, require_full, require_slot, slot, reuse,
                      member_slot=None, strict_party_read=True):
    state = await wait_panel(game, slot=slot, active=True if require_active else None, reuse=reuse,
                             require_slot=require_slot or require_full)
    if not state or (require_full and state.slot is None):
        raise TaskError("party_not_active", "未确认目标编队与启用状态")
    # Crop the labels, not the decorative level/name text elsewhere in the panel.
    hits = await game.texts((.18, .62, .69, .15))
    # The rare single glyph 翳 is missed by the OCR detector. This self-captured
    # label template fills only an otherwise empty name slot, never overwrites OCR.
    import cv2

    frame = game.current
    template = load_template(Path(__file__).resolve().parents[1] / "assets" / "party_name_yi.png")
    scale = frame.height / 1080
    template = cv2.resize(template, None, fx=scale, fy=scale)
    left, top = round(.18 * frame.width), round(.62 * frame.height)
    roi = frame.pixels[top:round(.77 * frame.height), left:round(.87 * frame.width)]
    result = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
    _, confidence, _, (x, y) = cv2.minMaxLoc(result)
    if confidence >= .94:
        hits = [*hits, TextHit("翳", confidence, (left+x+template.shape[1]/2)/frame.width,
                              (top+y+template.shape[0]/2)/frame.height, 0, 0)]
    slots = party_name_slots(hits)
    required = 4 if require_full else max(member_slot or 0, max(slots, default=0))
    # The whole row can miss a one-glyph name between two valid members.
    # Re-read only the empty nameplates on the same frame at the usual threshold.
    for index, (left, right) in enumerate(PARTY_COLUMNS[:required], 1):
        if index not in slots:
            local = await game.texts((left + .03, .65, right - left - .08, .095))
            if index == member_slot and index not in party_name_slots(local):
                local = await game.texts((left, .59, right - left, .19))
            hits = [*hits, *(hit for hit in local if left < hit.x < right)]
    names = party_names(hits, strict_party_read=strict_party_read or require_full or bool(member_slot))
    if member_slot and len(names) < member_slot:
        raise TaskError("party_members_unreadable", f"未读清 {member_slot} 号位角色")
    if require_full and len(names) != 4:
        raise TaskError("party_members_unreadable", "未读清四个角色，保持原队伍")
    return {"slot": state.slot, "members": list(names)}


async def read_party(game, *, require_active=False, require_full=True, require_slot=False,
                     slot=None, member_slot=None, strict_party_read=True):
    for attempt in range(3):
        try:
            return await _read_party(game, require_active=require_active, require_full=require_full, require_slot=require_slot,
                                     slot=slot, reuse=attempt == 0, member_slot=member_slot,
                                     strict_party_read=strict_party_read)
        except TaskError as error:
            if attempt == 2 or error.code not in {"party_members_unreadable", "combat_party_unreadable"}:
                await game.capture_evidence("party_read_failed")
                raise
            await asyncio.sleep(.2)


async def focus_preset(game, slot):
    if not 1 <= slot <= len(SLOT_Y):
        raise TaskError("party_preset_unsupported", "当前已适配可见的第 1–6 个预设")
    current = panel_state(game.current) if game.current is not None else None
    if current is None:
        current = await wait_panel(game, timeout=.8, reuse=True)
        if current is None:
            raise TaskError("party_preview_changed", "未确认编队页面，无法选择预设")
    if current.slot == slot:
        return current
    for _ in range(2):
        await game.tap(.063, SLOT_Y[slot - 1], settle=.12)
        if state := await wait_panel(game, slot=slot):
            return state
        if not panel_state(game.current):
            break
    raise TaskError("party_preview_changed", f"未选中第 {slot} 队")


async def inspect_preset(game, slot):
    await focus_preset(game, slot)
    return await read_party(game, slot=slot)


async def enable_selected(game, state):
    for _ in range(2):
        if state.active:
            return
        await game.tap(*SELECT_BUTTON, settle=.12)
        if await wait_panel(game, slot=state.slot, active=True):
            return
        # Retry an ignored click only while the same preset still offers selection.
        if panel_state(game.current) != state:
            break
    raise TaskError("party_activation_unconfirmed", f"未确认第 {state.slot} 队已启用")


async def close_party(game):
    await game.press("Escape", settle=.15)
    try:
        await game.wait_map(timeout=4)
    except TaskError as error:
        if error.code != "map_not_ready":
            raise
        await game.ensure_map()


async def activate(game, expected, *, previewed=False):
    if not previewed:
        await open_party(game)
        await focus_preset(game, expected["slot"])
        observed = await read_party(game, slot=expected["slot"], require_full=False)
        if observed != expected:
            raise TaskError("party_members_changed", "预设角色已改变，停止切换以便重新核对")
    await enable_selected(game, await focus_preset(game, expected["slot"]))
    await close_party(game)


async def prepare_combat_party(game, slot, *, member_slot=None, strict_party_read=False):
    if slot is not None and not 1 <= slot <= len(SLOT_Y):
        raise TaskError("party_preset_unsupported", "当前已适配可见的第 1–6 个预设")
    state = await open_party(game)
    try:
        if slot is not None and state.slot != slot and state.active:
            # The current team's button is disabled. If the rail click is lost,
            # the following click cannot activate another preview.
            await game.tap(.063, SLOT_Y[slot - 1], settle=.20)
            await game.tap(*SELECT_BUTTON, settle=.12)
            state = await wait_panel(game, slot=slot, active=True, timeout=1.8)
        if slot is not None and (not state or state.slot != slot or not state.active):
            state = await focus_preset(game, slot)
            await enable_selected(game, state)
        options = {"member_slot": member_slot} if member_slot else {}
        party = await read_party(game, require_active=True, require_full=False, slot=state.slot,
                                 strict_party_read=strict_party_read, **options)
        await game.capture_evidence("combat_party", fresh=False)
    except TaskError as error:
        if error.code.startswith(("party_", "combat_party_")):
            await close_party(game)
        raise
    else:
        await close_party(game)
    return party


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
        from cloud_nte.game.modules.heist.task import retreat_if_inside

        await retreat_if_inside(game)
        if snapshot.get("restore", True):
            phase = "activate"
            await activate(game, snapshot["original"])
        await journal(game, {})
        game.ctx.log("已核对并恢复原编队" if snapshot.get("restore", True)
                     else "粉爪已退出，保留当前粉爪队伍")
    except Exception as exc:
        if isinstance(exc, TaskError) and exc.status == "waiting_login":
            raise
        await game.capture_evidence("party_restore_unconfirmed")
        raise TaskError("party_restore_unconfirmed", "原编队恢复未确认，保留恢复记录并停止后续任务",
                        details={"phase": phase, "cause": getattr(exc, "code", type(exc).__name__),
                                 **getattr(exc, "details", {})}) from exc


async def finish_restore(game, *, attempts=2):
    restoring = (game.ctx.account_state or {}).get("party_recovery", {}).get("restore", True)
    game.ctx.emit({"type": "cleanup", "message": "正在退出粉爪并恢复原编队" if restoring
                   else "正在退出粉爪，保留当前队伍"})

    async def bounded():
        try:
            async with asyncio.timeout(85):
                for attempt in range(1, attempts + 1):
                    try:
                        await restore_pending(game)
                        return
                    except TaskError as error:
                        if attempt == attempts or error.details.get("cause") not in {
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
