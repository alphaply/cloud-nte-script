import asyncio
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from cloud_nte.core.config import Settings
from cloud_nte.game.combat.combat_capture import ATLAS_SIZE, VideoTiles, VideoTileSource
from cloud_nte.game.combat.combat_hud import bar_health, observe_fast
from cloud_nte.game.combat.combat_observer import CombatObserver
from cloud_nte.game.combat.rotation import RotationPlanner
from cloud_nte.game.common.visual import load_template
from cloud_nte.planning.routine import CombatConfig
from cloud_nte.runtime.browser import BrowserSession


@pytest.mark.browser
async def test_software_video_readback_reuses_pixels_and_falls_back_on_copy_failure(tmp_path):
    from cloud_nte.runtime.browser import SOFTWARE_VIDEO_INIT
    from cloud_nte.runtime.preview import _capture_preview_bytes

    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Chrome runtime not prepared")
    async with BrowserSession(chrome, tmp_path / "profile", fast_game_capture=True) as browser:
        page = browser.page
        await page.set_content('<div id="gameVideo"><video muted autoplay playsinline></video></div>')
        await page.evaluate(SOFTWARE_VIDEO_INIT)
        await page.evaluate("""async () => {
            const c=document.createElement('canvas'), ctx=c.getContext('2d');
            c.width=640; c.height=360;
            const v=document.querySelector('video');
            v.srcObject=c.captureStream(30);
            const probe=document.createElement('canvas').getContext('2d', {willReadFrequently:true});
            window.paint=(color, channel)=>new Promise((resolve, reject)=>{
                const fill=()=>{ctx.fillStyle=color; ctx.fillRect(0,0,c.width,c.height);};
                const repeat=setInterval(fill, 40);
                const check=()=>{
                    probe.drawImage(v,0,0,1,1);
                    if (probe.getImageData(0,0,1,1).data[channel] > 240) {
                        clearTimeout(timeout); clearInterval(repeat); resolve();
                    } else callback=v.requestVideoFrameCallback(check);
                };
                let callback=v.requestVideoFrameCallback(check);
                const timeout=setTimeout(()=>{
                    clearInterval(repeat); v.cancelVideoFrameCallback(callback);
                    reject(new Error('Video did not present '+color));
                },5000);
                fill();
            });
            await Promise.all([v.play(), paint('#ff0000',0)]);
        }""")

        def pixel(data, shape):
            image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            assert image.shape[:2] == shape
            return image[10, 10]

        full = await browser.frames.capture(game_only=True)
        assert pixel(full, (360, 640))[2] > 240
        await page.evaluate("window.first = window.__cloudNteFrameCapture.readback.pixels; undefined")
        await page.evaluate("paint('#00ff00',1)")
        full = await browser.frames.capture(game_only=True)
        assert pixel(full, (360, 640))[1] > 240
        assert await page.evaluate("window.first === window.__cloudNteFrameCapture.readback.pixels")
        preview = await _capture_preview_bytes(browser, width=320, height=180, quality=70)
        assert pixel(preview, (180, 320))[1] > 240
        source = VideoTileSource(SimpleNamespace(browser=browser, ctx=SimpleNamespace(log=Mock())))
        try:
            tiles = await source.capture()
            assert tiles.source == "video_tiles" and tiles.tile("health")[5, 5, 1] > 240
        finally:
            await source.close()
        await page.evaluate("""() => {
            const close = VideoFrame.prototype.close;
            window.closedFrames = 0;
            VideoFrame.prototype.close = function() { window.closedFrames++; close.call(this); };
            VideoFrame.prototype.copyTo = () => Promise.reject(new Error('unsupported format'));
        }""")
        await page.evaluate("paint('#0000ff',2)")
        full = await browser.frames.capture(game_only=True)
        assert pixel(full, (360, 640))[0] > 240
        assert browser.frames.last_capture_source == "video_canvas"
        assert await page.evaluate("window.closedFrames") == 1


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


@pytest.mark.parametrize("case", ["critical", "three_pixels", "zero", "normal", "weak", "ambiguous", "changed", "late"])
async def test_subpixel_hp_needs_same_slot_and_fresh_unambiguous_number(case):
    tile = np.zeros((27, 315, 3), np.uint8)
    # Both observed near-death states must reach the existing low-HP switch policy.
    if case == "three_pixels":
        tile[8:17, 10:13, 2] = 255
    assert bar_health(tile) == (None, False)
    n = 2 if case == "ambiguous" else 1
    text = {"normal": "18000/21918", "zero": "0/21918", "three_pixels": "239/21734"}.get(case, "34/21918")
    result = {"texts": [text] * n, "scores": [.88 if case == "weak" else .94] * n,
              "boxes": [[[110, 2], [205, 2], [205, 23], [110, 23]]] * n}
    vision = SimpleNamespace(text=Mock(return_value=result))
    observer = CombatObserver(SimpleNamespace(vision=vision))
    frame = SimpleNamespace(captured_at=100, tile=Mock(return_value=tile))
    reading = replace(observe_fast(VideoTiles(np.zeros((248, 870, 3), np.uint8), 100, 1, 0, 1, "video_tiles")),
                      active_slot=2, party_usable=(True, False, True, True))
    assert observer.refine_critical_health(frame, reading).health_ratio is None
    assert observer.refine_critical_health(frame, reading).health_ratio is None
    assert observer.critical_task is None
    frame.captured_at = 100.12
    assert observer.refine_critical_health(frame, reading).health_ratio is None
    if case == "changed":
        observer.refine_critical_health(frame, replace(reading, active_slot=1))
    await observer.critical_task
    frame.captured_at = 101.1 if case == "late" else 100.24
    actual = observer.refine_critical_health(frame, reading)
    if case in {"critical", "three_pixels"}:
        expected = 34/21918 if case == "critical" else 239/21734
        assert actual.health_ratio == pytest.approx(expected) and actual.active_slot == 2
        planner = RotationPlanner(("甲", "乙"), CombatConfig())
        decision = planner.decide(actual, frame.captured_at)
        assert decision.kind == "switch" and decision.slot == 1
    else:
        assert actual.health_ratio is None
    if observer.critical_task:
        await observer.critical_task
    assert vision.text.call_count == (2 if case == "late" else 1)
    frame.tile.assert_called_with("health")
    if case == "zero":
        frame.captured_at = 101.0
        assert observer.refine_critical_health(frame, reading).health_ratio is None
        await observer.critical_task
        frame.captured_at = 101.1
        assert observer.refine_critical_health(frame, reading).health_ratio == 0


def test_combat_portrait_motion_is_not_misreported_as_a_fallen_teammate():
    pixels = load_template(Path(__file__).parent / "fixtures" / "combat_tiles_motion.png")
    reading = observe_fast(VideoTiles(pixels, 0, 1, 0, 1, "video_tiles"))
    assert reading.active_slot == 1 and all(reading.party_usable)
    assert reading.health_ratio > 0.95
    assert not reading.skill.ready  # Visible cooldown 15.0 on the actual frame.


def test_dimmed_benched_portraits_keep_their_visible_health_arcs():
    pixels = load_template(Path(__file__).parent / "fixtures" / "combat_tiles_dimmed.png")
    reading = observe_fast(VideoTiles(pixels, 0, 1, 0, 1, "video_tiles"))
    assert reading.active_slot == 2 and all(reading.party_usable)
    assert reading.health_ratio > 0.95
    assert not reading.skill.ready
