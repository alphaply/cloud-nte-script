import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.common import visual
from cloud_nte.game.modules.daily import daily
from cloud_nte.runtime.browser import TaskError


class CityReplay:
    """A world HUD, one delayed video frame after F5, the city, then the shop."""

    def __init__(self):
        self.screen = "world"
        self.frames = []
        self.ocr = []
        self.inputs = []
        self.waits = []
        self.events = []
        self.miss_title_once = False
        frames = SimpleNamespace(capture=self.capture, last_latency_ms=5)
        bounds = AsyncMock(return_value={"x": 0, "y": 0, "width": 100, "height": 100})
        page = SimpleNamespace(
            locator=lambda _: SimpleNamespace(bounding_box=bounds),
            keyboard=SimpleNamespace(press=self.press),
            mouse=SimpleNamespace(move=AsyncMock(), click=self.click),
        )
        browser = SimpleNamespace(
            page=page, frames=frames, input=SimpleNamespace(release=AsyncMock())
        )
        context = SimpleNamespace(
            browser=browser, expected_uid="10001", vision=lambda: self, emit=self.events.append
        )
        self.game = visual.VisualGame(context)
        self.game.site = SimpleNamespace(
            require_identity=AsyncMock(), video_status=AsyncMock(side_effect=self.video)
        )

    def video(self):
        return {"current_time": len(self.frames) / 30, "frames": len(self.frames)}

    async def capture(self, *, game_only):
        assert game_only
        frame = self.screen
        if frame == "transition":
            frame = "world"
            self.screen = "city"
        self.frames.append(frame)
        return frame.encode()

    def decode(self, data):
        shades = {b"world": 0, b"city": 1, b"shop": 2, b"logout": 0}
        pixels = np.full((100, 100, 3), shades[data], dtype=np.uint8)
        if data == b"logout":
            pixels[45:55, 40:60] = 3
        return pixels

    def text(self, pixels, roi):
        x, y, w, h = roi
        shade = pixels[50, 50, 0]
        self.ocr.append((shade, roi))
        if shade == 0:
            label = "ESC F1 F2 F3" if x == 66 else "100/100" if y == 90 else ""
        elif shade == 1:
            label = "都市大亨" if w == 30 else "一咖舍" if w == 100 else ""
            if label == "都市大亨" and self.miss_title_once:
                self.miss_title_once = False
                label = ""
        elif shade == 2:
            label = "商铺管理" if y == 0 else "提取收益" if y == 75 else "0"
        else:
            label = "账号已在其他设备登录，此客户端被强制下线"
        return {
            "texts": [label] if label else [],
            "scores": [0.99],
            "boxes": [[(w / 2, h / 2)] * 4],
            "latency_ms": 15,
        }

    async def press(self, key, **_):
        self.inputs.append(key)
        assert self.screen == "world" and key == "F5"
        self.screen = "transition"

    async def click(self, x, y, **_):
        self.inputs.append(("tap", x, y))
        assert self.screen == "city"
        self.screen = "shop"

    async def sleep(self, seconds):
        self.waits.append(seconds)

    def clock(self, monkeypatch):
        monkeypatch.setattr(
            visual, "asyncio", SimpleNamespace(sleep=self.sleep, to_thread=asyncio.to_thread)
        )


async def test_same_replay_reduces_recognition_with_identical_inputs_and_waits(monkeypatch):
    original_open = daily.open_city

    async def previous_open(game, **_):
        await original_open(game)
        return await game.wait_text("一咖舍", contains=True)

    before, after = CityReplay(), CityReplay()
    for replay, opener, reuse in [(before, previous_open, False), (after, original_open, True)]:
        replay.clock(monkeypatch)
        monkeypatch.setattr(daily, "open_city", opener)
        await replay.game.ensure_map()  # the last verified operation of the bagel module
        result = await daily.coffee(replay.game, reuse_map=reuse)
        assert result.verified and result.details["pending"] == 0

    assert (len(before.frames), len(after.frames)) == (9, 8)
    assert (len(before.ocr), len(after.ocr)) == (13, 8)
    assert [sum(roi == (0, 0, 100, 98) for _, roi in r.ocr) for r in (before, after)] == [2, 1]
    assert before.inputs == after.inputs == ["F5", ("tap", 50, 53)]
    assert before.waits == after.waits
    assert sum(after.waits) == pytest.approx(4.75)
    handoff = next(
        e["details"] for e in after.events if "handoff_reused_ocr_regions" in e["details"]
    )
    assert handoff["handoff_reused_ocr_regions"] == 3
    assert handoff["handoff_current_video_frame"] >= handoff["handoff_previous_video_frame"]


async def test_changed_account_notice_at_handoff_stops_before_input(monkeypatch):
    replay = CityReplay()
    replay.clock(monkeypatch)
    await replay.game.ensure_map()
    replay.screen = "logout"
    with pytest.raises(TaskError) as caught:
        await daily.coffee(replay.game, reuse_map=True)
    assert caught.value.code == "account_in_use" and replay.inputs == []
    replay.game.browser.input.release.assert_awaited_once()


async def test_city_title_missed_on_first_new_frame_is_read_again(monkeypatch):
    replay = CityReplay()
    replay.clock(monkeypatch)
    replay.miss_title_once = True
    await replay.game.ensure_map()
    assert (await daily.coffee(replay.game, reuse_map=True)).verified
    assert sum(shade == 1 and roi == (0, 0, 30, 15) for shade, roi in replay.ocr) == 2
    counts = next(e["details"] for e in replay.events if "transition_ocr_misses" in e["details"])
    assert counts["transition_unchanged_captures"] == counts["transition_ocr_misses"] == 1


@pytest.mark.parametrize("screen", ["world", "city", "logout", "missing"])
async def test_city_phone_fallback_only_from_fresh_world_hud(monkeypatch, screen):
    replay = CityReplay()
    replay.clock(monkeypatch)
    game = replay.game
    game.ctx.log = Mock()
    wait = game.wait_text

    async def delayed_title(*args, **kwargs):
        replay.screen = "world" if screen == "missing" else screen
        game.wait_text = wait
        raise TaskError("game_page_not_recognized", "未读到标题")

    async def phone():
        replay.inputs.append("Escape")
        find = game.find

        async def phone_icon(label, region, **kwargs):
            assert label == "都市大亨" and region == (0.7, 0.2, 0.28, 0.5)
            game.find = find
            if screen != "missing":
                return visual.TextHit(label, .99, .862, .482, .05, .02)

        game.find = phone_icon

    async def tap(x, y):
        assert (x, y) == pytest.approx((.862, .415))
        replay.inputs.append("city")
        replay.screen = "city"

    game.phone, game.tap = phone, tap
    game.wait_text = delayed_title
    if screen == "logout":
        with pytest.raises(TaskError, match="强制下线"):
            await daily.open_city(game)
    elif screen == "missing":
        with pytest.raises(TaskError, match="手机菜单未找到"):
            await daily.open_city(game)
    else:
        assert (await daily.open_city(game)).text == "一咖舍"
    expected = {"world": ["Escape", "city"], "missing": ["Escape"]}
    assert replay.inputs == ["F5", *expected.get(screen, [])]
