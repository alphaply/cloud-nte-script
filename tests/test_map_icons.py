from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common import map_icons as city
from cloud_nte.game.common.visual import TextHit, load_template
from cloud_nte.runtime.browser import TaskError

FRAMES = Path(__file__).parent / "fixtures" / "map_icons"


def hit(text, x=0.08, y=0.55, score=0.99):
    return TextHit(text, score, x, y, 0.04, 0.02)


def test_selects_only_the_exposed_telephone_glyph_beside_the_player():
    scene = np.zeros((150, 150, 3), np.uint8)
    patch = load_template(FRAMES / "rail_phone_overlap.png")
    scene[40:105, 40:105] = patch
    point = city.landmark_icon(scene, (72, 72), "phone")
    assert point is not None and 60 < point[0] < 71 and 59 < point[1] < 71
    # Removing the recognizable telephone roof leaves an avatar and red ring.
    scene[52:70, 55:83] = 20
    assert city.landmark_icon(scene, (72, 72), "phone") is None


@pytest.mark.asyncio
async def test_an_existing_pin_dialog_only_receives_its_cancel_action():
    state = {"open": True}

    async def find(word, region, **_):
        if word == "创建图钉":
            return hit(word) if state["open"] else None
        assert word == "取消"
        if region[0] < 0.5:
            return hit(word, x=0.4, y=0.73)
        return None

    async def tap(x, y, **_):
        assert (x, y) == (0.4, 0.73)
        state["open"] = False

    game = SimpleNamespace(find=find, tap=AsyncMock(side_effect=tap))
    # Even if a previous map fix would now land on Confirm, the pending
    # dialog receives only Cancel and that fix is discarded.
    assert not await city.tap_landmark(game, (1120, 792), "phone")
    assert not await city.cancel_pin_editor(game)
    game.tap.assert_awaited_once()


@pytest.mark.asyncio
async def test_unreadable_cancel_button_prevents_any_map_click():
    async def find(word, region, **_):
        return hit(word) if word == "创建图钉" else None

    game = SimpleNamespace(find=find, tap=AsyncMock())
    with pytest.raises(TaskError, match="图钉窗口仍在等待取消"):
        await city.tap_landmark(game, (1120, 792), "phone")
    game.tap.assert_not_awaited()


async def test_map_pan_during_dialog_check_discards_the_previous_click():
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    icon = city.landmark_template("phone")
    h, w = icon.shape[:2]
    pixels[500:500+h, 800:800+w] = icon
    point = city.landmark_icon(pixels, (800+w//2, 500+h//2), "phone")
    game = SimpleNamespace(find=AsyncMock(return_value=None), tap=AsyncMock(), frame=AsyncMock())
    game.frame.return_value = SimpleNamespace(pixels=np.roll(pixels, 12, axis=1))
    assert not await city.tap_landmark(game, point, "phone")
    game.tap.assert_not_awaited()
    game.frame.return_value = SimpleNamespace(pixels=pixels)
    assert await city.tap_landmark(game, point, "phone")
    game.tap.assert_awaited_once_with(point[0] / 1920, point[1] / 1080, settle=0.8)



def test_visible_phone_beside_player_handles_all_rotations_and_rejects_bare_patch(monkeypatch):
    import math

    import cv2
    import numpy as np

    from cloud_nte.game.common.map_icons import visible_phone_beside_player

    monkeypatch.setattr("cloud_nte.game.modules.overworld.overworld_patrol.arrow", lambda _patch, _center: 0.0)
    icon = city.landmark_template("occupied_phone")
    patch = np.full((65, 65, 3), 120, dtype=np.uint8)
    ih, iw = icon.shape[:2]
    top, left = 32 - ih // 2, 32 - iw // 2
    patch[top : top + ih, left : left + iw] = icon

    def draw_arrow(canvas, deg):
        rad = math.radians(deg)
        tip = (int(round(32 + 12 * math.cos(rad))), int(round(32 + 12 * math.sin(rad))))
        left_wing = (int(round(32 + 9 * math.cos(rad + 2.25))), int(round(32 + 9 * math.sin(rad + 2.25))))
        right_wing = (int(round(32 + 9 * math.cos(rad - 2.25))), int(round(32 + 9 * math.sin(rad - 2.25))))
        cv2.fillConvexPoly(canvas, np.array([tip, left_wing, (32, 32), right_wing], dtype=np.int32), (105, 225, 245))
        tail = (int(round(32 - 15 * math.cos(rad))), int(round(32 - 15 * math.sin(rad))))
        cv2.circle(canvas, tail, 4, (105, 225, 245), -1)

    for deg in range(0, 360, 45):
        overlaid = patch.copy()
        draw_arrow(overlaid, deg)
        assert visible_phone_beside_player(overlaid) is not None

    bare = np.full((65, 65, 3), 120, dtype=np.uint8)
    draw_arrow(bare, 0)
    assert visible_phone_beside_player(bare) is None

    rail_patch = np.full((65, 65, 3), 120, dtype=np.uint8)
    cv2.line(rail_patch, (5, 32), (60, 32), (40, 40, 230), 3)
    assert visible_phone_beside_player(rail_patch) is None


@pytest.mark.parametrize("scale", [1, 2/3])
def test_tracked_camp_ring_is_recognized_and_rechecked(scale):
    from cloud_nte.game.modules.overworld.overworld_navigation import camp_map_marker

    screen = np.zeros((1080, 1920, 3), np.uint8)
    screen[371:408, 941:980] = city.landmark_template("tracked_camp")
    screen = cv2.resize(cv2.resize(screen, None, fx=scale, fy=scale), (1920, 1080))
    point = camp_map_marker(screen)
    assert point == pytest.approx((960, 389), abs=1)
    assert city.landmark_icon(screen, point, "camp") == point
    screen[378:400, 947:973] = 0
    assert city.landmark_icon(screen, point, "camp") is None
