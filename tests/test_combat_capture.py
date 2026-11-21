import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from cloud_nte.core.config import Settings
from cloud_nte.game.combat.combat_capture import ATLAS_SIZE, VideoTiles, VideoTileSource
from cloud_nte.game.combat.combat_hud import bar_health, observe_fast
from cloud_nte.runtime.browser import BrowserSession


@pytest.mark.browser
async def test_decoded_video_tiles_are_fresh_small_and_stop_the_callback(tmp_path):
    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Chrome runtime not prepared")
    async with BrowserSession(chrome, tmp_path / "profile") as browser:
        await browser.page.set_content(
            '<div id="gameVideo"><video muted autoplay playsinline></video></div>'
        )
        await browser.page.evaluate("""async () => {
          const c=document.createElement('canvas');c.width=1920;c.height=1080;
          const ctx=c.getContext('2d');let n=0;
          window.paint=setInterval(()=>{ctx.fillStyle=++n%2?'#ff2020':'#20ff20';ctx.fillRect(0,0,1920,1080)},33);
          const v=document.querySelector('video');v.srcObject=c.captureStream(30);await v.play();
        }""")
        source = VideoTileSource(SimpleNamespace(browser=browser, ctx=SimpleNamespace(log=Mock())))
        frames = []
        for _ in range(5):
            frame = await source.capture()
            if frame is not None:
                frames.append(frame)
            await asyncio.sleep(0.1)
        assert len(frames) >= 3
        assert len({f.frame_id for f in frames}) == len(frames)
        assert frames[-1].pixels.shape == (ATLAS_SIZE[1], ATLAS_SIZE[0], 3)
        assert frames[-1].rvfc and frames[-1].source == "video_tiles"
        assert time.monotonic() - frames[-1].captured_at < 1
        source.set_extra_regions({"wheel": (700, 300, 300, 240)})
        await asyncio.sleep(0.1)
        extended = await source.capture()
        assert extended.tile("wheel").shape == (240, 300, 3)
        assert extended.pixels.shape[0] == ATLAS_SIZE[1] + 240
        source.set_extra_regions({})
        await asyncio.sleep(0.1)
        compact = await source.capture()
        assert compact.pixels.shape[:2] == (ATLAS_SIZE[1], ATLAS_SIZE[0])
        patrol = VideoTileSource(source.game, capture_key="__cloudNteGalleryCapture")
        patrol.set_extra_regions({"gate": (1040, 0, 660, 600, 330, 300)}, include_combat=False)
        await asyncio.sleep(.1)
        gate = await patrol.capture()
        assert gate.tile("gate").shape == (300, 330, 3)
        assert int(gate.pixels[150, 165].max()) == 255
        await patrol.close()
        assert await browser.page.evaluate("window.__cloudNteGalleryCapture===undefined")
        assert (await source.capture()).pixels.shape[:2] == compact.pixels.shape[:2]
        await source.close()
        assert await browser.page.evaluate("window.__cloudNteCombatCapture===undefined")
        await browser.page.evaluate("clearInterval(window.paint)")


@pytest.mark.parametrize("fraction,color", [(0.8, (245, 245, 245)), (0.28, (0, 0, 255))])
def test_bar_measurement_handles_white_and_critical_red_without_ocr(fraction, color):
    crop = np.zeros((27, 315, 3), np.uint8)
    crop[8:17, 10 : 10 + round(291 * fraction)] = color
    # Numeric overlay masks the middle, as in self-captured frames.
    crop[:, 106:205] = 0
    actual, approximate = bar_health(crop)
    assert not approximate and abs(actual - fraction) < 0.02


def test_hidden_mid_bar_is_approximate_and_blank_is_not_full_health():
    crop = np.zeros((27, 315, 3), np.uint8)
    assert bar_health(crop) == (None, False)
    crop[8:17, 10:106] = 245
    assert bar_health(crop) == (0.5, True)


def test_combat_portrait_motion_is_not_misreported_as_a_fallen_teammate():
    pixels = cv2.imread(str(Path(__file__).parent / "fixtures" / "combat_tiles_motion.png"))
    reading = observe_fast(VideoTiles(pixels, 0, 1, 0, 1, "video_tiles"))
    assert reading.active_slot == 1 and all(reading.party_usable)
    assert reading.health_ratio > 0.95
    assert not reading.skill.ready  # Visible cooldown 15.0 on the actual frame.


def test_dimmed_benched_portraits_keep_their_visible_health_arcs():
    pixels = cv2.imread(str(Path(__file__).parent / "fixtures" / "combat_tiles_dimmed.png"))
    reading = observe_fast(VideoTiles(pixels, 0, 1, 0, 1, "video_tiles"))
    assert reading.active_slot == 2 and all(reading.party_usable)
    assert reading.health_ratio > 0.95
    assert not reading.skill.ready
