"""Resolve a known city landmark to its visible map icon before selecting it."""

import math
from functools import lru_cache
from pathlib import Path

import cv2

from cloud_nte.browser import TaskError


@lru_cache(maxsize=8)
def landmark_template(kind):
    assets = Path(__file__).with_name("assets")
    filename = {
        "camp": "overworld_mid_gate_mark",
        "occupied_phone": "overworld_occupied_phone",
    }.get(kind, "weekly_safes_" + kind)
    return cv2.imread(str(assets / (filename + ".png")))


def visible_phone_beside_player(patch):
    from cloud_nte.game.overworld_patrol import arrow

    if arrow(patch, (32, 32)) is None:
        return None
    phone = landmark_template("phone")
    _, roof, _, roof_at = cv2.minMaxLoc(
        cv2.matchTemplate(patch, phone[:17, :18], cv2.TM_CCOEFF_NORMED)
    )
    _, side, _, side_at = cv2.minMaxLoc(
        cv2.matchTemplate(patch, phone[:24, :15], cv2.TM_CCOEFF_NORMED)
    )
    if roof < 0.95 or side < 0.91 or math.dist(roof_at, side_at) > 1:
        return None
    # The arrow covers the centre of the booth. Its visible roof still
    # belongs to the official POI and is outside the player's hit area.
    return roof_at[0] + 9, roof_at[1] + 8


def landmark_icon(pixels, projected, kind):
    x, y = (round(float(value)) for value in projected)
    candidates = (kind, "occupied_phone") if kind == "phone" else (kind,)
    patch = pixels[y - 32 : y + 33, x - 32 : x + 33]
    if patch.shape[:2] != (65, 65):
        return None
    for candidate in candidates:
        icon = landmark_template(candidate)
        scores = cv2.matchTemplate(patch, icon, cv2.TM_CCOEFF_NORMED)
        _, confidence, _, (dx, dy) = cv2.minMaxLoc(scores)
        minimum = 0.95 if candidate == "occupied_phone" else 0.86 if candidate == "camp" else 0.89
        if confidence < minimum:
            if candidate == "phone":
                # Inactive booths have the same telephone glyph on a grey ring.
                scores = cv2.matchTemplate(
                    cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY),
                    cv2.cvtColor(icon, cv2.COLOR_BGR2GRAY),
                    cv2.TM_CCOEFF_NORMED,
                )
                _, confidence, _, (dx, dy) = cv2.minMaxLoc(scores)
                if confidence < 0.92:
                    continue
            elif candidate == "spire" and confidence >= 0.76:
                # A nearby avatar may cover the base, leaving the spire exposed.
                _, tip, _, corner = cv2.minMaxLoc(
                    cv2.matchTemplate(patch, icon[:18], cv2.TM_CCOEFF_NORMED)
                )
                if tip < 0.96 or math.dist(corner, (dx, dy)) > 2:
                    continue
            else:
                continue
        return x - 32 + dx + icon.shape[1] // 2, y - 32 + dy + icon.shape[0] // 2
    if kind == "phone":
        part = visible_phone_beside_player(patch)
        if part is not None:
            return x - 32 + part[0], y - 32 + part[1]
    return None


async def cancel_pin_editor(game):
    title = (0.28, 0.12, 0.45, 0.26)
    if not await game.find("创建图钉", title, contains=True, fresh=True):
        return False
    for region in ((0.91, 0, 0.09, 0.075), (0.22, 0.66, 0.27, 0.18)):
        cancel = await game.find("取消", region, fresh=True)
        if cancel:
            await game.tap(cancel.x, cancel.y, settle=0.4)
            if not await game.find("创建图钉", title, contains=True, fresh=True):
                return True
    if await game.find("创建图钉", title, contains=True, fresh=True):
        raise TaskError("safe_map_modal", "图钉窗口仍在等待取消，已停止操作")
    return True


async def tap_landmark(game, point, kind, *, settle=0.8):
    from cloud_nte.game.overworld_navigation import reference

    if await cancel_pin_editor(game):
        # Closing a dialog can move the map; discard the previous fix.
        return False
    # The dialog OCR can outlast a map pan. Recheck the actual click pixel
    # after OCR so a formerly visible POI cannot turn into an empty-map click.
    live = landmark_icon(reference(await game.frame(fresh=True)), point, kind)
    if live is None or math.dist(live, point) > 2:
        return False
    await game.tap(live[0] / 1920, live[1] / 1080, settle=settle)
    return True
