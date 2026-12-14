"""Automatically upgrade weekly volleyball lineup talents when bread is available."""

import asyncio
import base64
import re
from functools import lru_cache
from pathlib import Path

from cloud_nte.game.modules.volleyball.roster import (
    DEFAULT_PLAYERS,
    roster_path,
    selected_portraits,
)
from cloud_nte.runtime.browser import TaskError

TALENT_PRIORITY = ("扣球", "发球", "接球", "传球", "救球", "拦网")
PROMPTS_ROI = (0.54, 0.42, 0.30, 0.25)
PANEL_TITLE_ROI = (0, 0, 0.36, 0.16)
ROSTER_BUTTON_ROI = (0.86, 0.74, 0.14, 0.22)
ARCHIVE_TITLE_ROI = (0.02, 0.02, 0.20, 0.10)
TALENT_TAB = (0.74, 0.195, 0.15, 0.08)
ARCHIVE_BREAD_ROI = (0.76, 0.02, 0.16, 0.09)
PORTRAIT_STRIP_ROI = (0.90, 0.10, 0.10, 0.80)
UPGRADE_BUTTON_ROI = (0.68, 0.85, 0.24, 0.12)
MODAL_TITLE_ROI = (0.12, 0.10, 0.25, 0.10)
MODAL_BREAD_ROI = (0.48, 0.23, 0.36, 0.08)
MODAL_STATS_ROI = (0.46, 0.35, 0.40, 0.46)
MODAL_CONFIRM_ROI = (0.65, 0.80, 0.22, 0.11)


def parse_bread_count(hits) -> int | None:
    """Extract the rightmost integer bread count from OCR hits."""
    numbers = []
    for hit in sorted(hits, key=lambda h: getattr(h, "x", 0.0)):
        for match in re.findall(r"\d+", getattr(hit, "text", "")):
            numbers.append(int(match))
    return numbers[-1] if numbers else None


def pick_next_talent_stat(hits):
    """Pick the highest-priority talent stat whose row does not already say Max."""
    max_hits = [h for h in hits if h.text.strip().lower() == "max"]
    candidates = {}
    for hit in hits:
        label = hit.text.strip()
        if label not in TALENT_PRIORITY:
            continue
        if any(abs(m.y - hit.y) < 0.035 for m in max_hits):
            continue
        candidates.setdefault(label, hit)
    for label in TALENT_PRIORITY:
        if label in candidates:
            return candidates[label]
    return None


@lru_cache(maxsize=2)
def canhong_template(name):
    import cv2
    import numpy as np

    asset = Path(__file__).with_name("assets") / f"{name}_canhong.png"
    return cv2.imdecode(np.frombuffer(asset.read_bytes(), np.uint8), cv2.IMREAD_COLOR)


def locate_archive_player(frame, saved_roster, player_key) -> tuple[float, float] | None:
    """Locate a configured player's portrait in the right-side archive strip."""
    import cv2
    import numpy as np

    encoded = saved_roster.get(player_key)
    if not encoded or not isinstance(frame, np.ndarray) or frame.size == 0:
        return None
    face = cv2.imdecode(np.frombuffer(base64.b64decode(encoded), np.uint8), cv2.IMREAD_COLOR)
    if face is None:
        return None
    # Account rosters store a content hash, including for the default pair.
    picker = canhong_template("player")
    if player_key == DEFAULT_PLAYERS[1] or (
        face.shape == picker.shape
        and cv2.matchTemplate(face, picker[5:35, 5:35], cv2.TM_CCOEFF_NORMED).max() >= .93
    ):
        # Canhong uses a different pose in the archive and the match picker.
        face = canhong_template("archive")
    height, width = frame.shape[:2]
    sx, sy, sw, sh = PORTRAIT_STRIP_ROI
    left, top = round(sx * width), round(sy * height)
    strip = frame[top : round((sy + sh) * height), left : round((sx + sw) * width)]
    if strip.size == 0:
        return None

    core = face[7:33, 7:33]
    best_score, best_point = 0.0, None
    for factor in (0.75, 0.85, 1.0, 1.15):
        size = max(12, round(0.044 * height * factor))
        if size > strip.shape[0] or size > strip.shape[1]:
            continue
        icon = cv2.resize(core, (size, size), interpolation=cv2.INTER_AREA)
        scores = cv2.matchTemplate(strip, icon, cv2.TM_CCOEFF_NORMED)
        _, score, _, (px, py) = cv2.minMaxLoc(scores)
        if score > best_score:
            best_score = float(score)
            best_point = (
                (left + px + size / 2) / width,
                (top + py + size / 2) / height,
            )
    return best_point if best_score >= 0.72 else None


async def _find_player_with_scroll(game, saved_roster, player_key):
    frame = (await game.frame(fresh=True)).pixels
    if point := locate_archive_player(frame, saved_roster, player_key):
        return point
    for _ in range(2):
        await game.drag((0.955, 0.785), (0.955, 0.195))
        await asyncio.sleep(0.35)
        frame = (await game.frame(fresh=True)).pixels
        if point := locate_archive_player(frame, saved_roster, player_key):
            return point
    for _ in range(3):
        await game.drag((0.955, 0.195), (0.955, 0.785))
        await asyncio.sleep(0.35)
        frame = (await game.frame(fresh=True)).pixels
        if point := locate_archive_player(frame, saved_roster, player_key):
            return point
    return None


async def open_volleyball_star_from_court(game) -> None:
    """When standing at the weekly court prompt, scroll down to highlight 排球之星 and open it."""
    if await game.find("排球之星", PROMPTS_ROI, fresh=True):
        await game.scroll(120, x=0.5, y=0.5)
        await asyncio.sleep(0.25)
        await game.press("f")
        await game.wait_text("排球之星", PANEL_TITLE_ROI, contains=True, timeout=8)


async def open_talent_tab(game):
    import numpy as np

    tab = await game.wait_text("球员才能", TALENT_TAB, timeout=6)

    # The selected tab has a light fill. Sample its left padding clear of the label.
    def selected(frame):
        h, w = frame.shape[:2]
        padding = frame[round(0.223 * h) : round(0.235 * h), round(0.755 * w) : round(0.765 * w)]
        return float(np.mean(np.min(padding, axis=2) > 155)) > 0.75

    if selected((await game.frame()).pixels):
        return
    await game.tap(tab.x, tab.y, settle=0.35)
    for _ in range(3):
        if selected((await game.frame(fresh=True)).pixels):
            return
        await asyncio.sleep(0.2)
    raise TaskError("volleyball_talent_tab_unknown", "点击后未确认「球员才能」页签已选中")


def talent_row_selected(frame, y):
    # Each available row has a radio button to the left of its label.
    h, w = frame.shape[:2]
    dot = frame[round((y - .009) * h):round((y + .009) * h), round(.497 * w):round(.507 * w)].astype("int16")
    blue, green, red = dot[..., 0], dot[..., 1], dot[..., 2]
    return bool(dot.size and ((red - blue > 18) & (red - green > 45)).mean() > .12)


async def select_talent_row(game, stat):
    for _ in range(2):
        if talent_row_selected((await game.frame(fresh=True)).pixels, stat.y):
            return
        await game.tap(.502, stat.y, settle=.4)
        if talent_row_selected((await game.frame(fresh=True)).pixels, stat.y):
            return
    raise TaskError("volleyball_talent_unselected", f"「{stat.text}」未选中，未提交提升")


async def open_archive(game):
    if not await game.find("球员档案", ROSTER_BUTTON_ROI, fresh=True):
        await open_volleyball_star_from_court(game)
    await game.click_text("球员档案", ROSTER_BUTTON_ROI, timeout=8)
    try:
        await game.wait_text("角色", ARCHIVE_TITLE_ROI, contains=True, timeout=5)
    except TaskError as error:
        if error.code != "game_page_not_recognized":
            raise
        # The caption can be outside the hit area. Retry the round icon only
        # while both lobby anchors are present on the same fresh frame.
        if await game.find("球员才能", TALENT_TAB, fresh=True):
            return
        if not await game.find("排球之星", PANEL_TITLE_ROI, contains=True):
            raise
        button = await game.find("球员档案", ROSTER_BUTTON_ROI)
        if not button:
            raise
        game.ctx.log("仍在排球之星首页，改点球员档案图标")
        await game.tap(button.x, button.y - .06, settle=1)
        await game.wait_text("球员才能", TALENT_TAB, timeout=8)


async def upgrade_weekly_talents(game, selected_players, *, expected_names=(), capture_maxed=False) -> dict:
    """Upgrade non-maxed talents for configured weekly players using available bread."""
    selected = list(selected_players or ())
    if not selected:
        game.ctx.log("周赛才能提升：未配置参赛球员，跳过才能提升")
        return {"skipped": "no_players", "upgraded": 0}

    await open_archive(game)
    await open_talent_tab(game)
    bread = parse_bread_count(await game.texts(ARCHIVE_BREAD_ROI, fresh=True))
    if bread == 0:
        game.ctx.log("周赛才能提升：才能面包为 0，跳过才能提升")
        await game.press("Escape")
        await game.wait_text("排球之星", PANEL_TITLE_ROI, contains=True, timeout=8)
        return {"skipped": "no_bread", "bread": 0, "upgraded": 0}

    saved_roster = selected_portraits(roster_path(game.browser.profile, game.ctx.expected_uid), selected)
    upgraded = 0
    changes = []
    for index, player_key in enumerate(selected):
        if bread == 0:
            break
        point = await _find_player_with_scroll(game, saved_roster, player_key)
        if not point:
            raise TaskError("volleyball_player_missing", "未在球员档案识别到指定球员")
        await game.tap(*point, settle=0.4)
        await open_talent_tab(game)
        await game.click_text("提升才能", UPGRADE_BUTTON_ROI, timeout=8)
        await game.wait_text("才能提升", MODAL_TITLE_ROI, contains=True, timeout=8)
        if expected_names:
            name = expected_names[index].strip("「」")
            labels = [expected_names[index], name]
            name_area = (.21, .21, .25, .10)
            if not await game.find(labels, name_area, fresh=True):
                found = await game.find(labels)
                if not (found and .21 <= found.x <= .46 and .21 <= found.y <= .31):
                    await game.wait_text(labels, name_area, timeout=5)
        bread = parse_bread_count(await game.texts(MODAL_BREAD_ROI, fresh=True))
        if bread is None:
            raise TaskError("volleyball_bread_unknown", "未读到「才能提升」弹窗的才能面包余额")
        while bread > 0:
            hits = await game.texts(MODAL_STATS_ROI, fresh=True)
            labels = {hit.text.strip() for hit in hits}
            if not set(TALENT_PRIORITY).issubset(labels):
                raise TaskError(
                    "volleyball_talent_unknown", "才能列表不完整，无法确认升级顺序与满级状态"
                )
            stat = pick_next_talent_stat(hits)
            if stat is None:
                game.ctx.log(f"周赛才能提升：球员 {player_key[:8]} 全部才能已满")
                if capture_maxed:
                    await game.capture_evidence(f"talent_max_{player_key}", fresh=False, required=True)
                break
            await select_talent_row(game, stat)
            await game.click_text("确认提升", MODAL_CONFIRM_ROI, timeout=6, settle=0.6)
            for _ in range(4):
                # The archive balance may be visible when the confirmation closes the modal.
                modal = await game.find("才能提升", MODAL_TITLE_ROI, fresh=True)
                region = MODAL_BREAD_ROI if modal else ARCHIVE_BREAD_ROI
                after = parse_bread_count(await game.texts(region))
                if after == bread - 1:
                    break
                await asyncio.sleep(0.3)
            else:
                raise TaskError(
                    "volleyball_upgrade_unconfirmed",
                    "已提交一次提升，未确认余额减少一份，停止重复提交",
                )
            upgraded += 1
            bread = after
            changes.append({"player": player_key, "talent": stat.text.strip(), "bread": bread})
            game.ctx.log(
                f"周赛才能提升：{player_key[:8]} 的「{stat.text.strip()}」已提升，面包剩 {bread}"
            )
            if not modal and bread:
                await game.click_text("提升才能", UPGRADE_BUTTON_ROI, timeout=8)
                await game.wait_text("才能提升", MODAL_TITLE_ROI, contains=True, timeout=8)
        if await game.find("才能提升", MODAL_TITLE_ROI, fresh=True):
            await game.press("Escape")
        await game.wait_text("角色", ARCHIVE_TITLE_ROI, contains=True, timeout=8)

    await game.press("Escape")
    await game.wait_text("排球之星", PANEL_TITLE_ROI, contains=True, timeout=8)
    return {"skipped": None, "upgraded": upgraded, "bread_remaining": bread, "changes": changes}
