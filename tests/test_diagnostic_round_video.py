import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cloud_nte.core.config import Settings
from cloud_nte.game.inspection.viewer import InspectionViewer
from cloud_nte.runtime.browser import BrowserPageCrashed, BrowserSession
from scripts.record_game_video import record_game_round


@pytest.mark.browser
async def test_viewer_round_encodes_outside_the_game_renderer(tmp_path):
    import cv2

    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Run scripts/prepare_runtime.py first")
    async with BrowserSession(chrome, tmp_path / "browser") as browser:
        page = browser.page
        await page.set_content('<div id="gameVideo"><video autoplay muted></video></div>')
        await page.evaluate("""async () => {
          const canvas=document.createElement('canvas');canvas.width=320;canvas.height=180;
          const brush=canvas.getContext('2d');let count=0;
          setInterval(()=>{brush.fillStyle=++count%2?'#a51':'#19f';brush.fillRect(0,0,320,180)},50);
          const v=document.querySelector('video');v.srcObject=canvas.captureStream(20);await v.play();
          window.MediaRecorder=class {constructor(){throw Error('unexpected in-page encoder')}};
        }""")
        game = SimpleNamespace(browser=browser, ctx=SimpleNamespace(artifact_dir=tmp_path, log=Mock()))
        async with InspectionViewer(browser, tmp_path, open_window=False) as viewer:
            async with record_game_round(game, "viewer-round", "drive", viewer=viewer) as path:
                await browser.input.key_down("w")
                await browser.input.key_up("w")
                await asyncio.sleep(.8)
        rows = [json.loads(s) for s in (path/"timeline.jsonl").read_text().splitlines()]
        assert rows[0]["video_clock"] == "viewer_cfr_12"
        assert {"frame","keydown","keyup","recording_end"} <= {e["type"] for e in rows}
        cap = cv2.VideoCapture(str(path/"drive.webm"), cv2.CAP_FFMPEG)
        try:
            assert cap.get(cv2.CAP_PROP_FPS) == 12.
            assert cap.read()[0]
            duration = cap.get(cv2.CAP_PROP_FRAME_COUNT)/12.
            recorded = (rows[-1]["at"] - rows[0]["at"])/1000.
            assert duration == pytest.approx(recorded, abs=.35)
        finally:
            cap.release()


@pytest.mark.browser
async def test_round_recorders_release_their_tracks_and_preserve_a_crash(tmp_path):
    chrome = Settings().chrome_path
    if not chrome.exists():
        pytest.skip("Run scripts/prepare_runtime.py first")
    async with BrowserSession(chrome, tmp_path / "browser") as browser:
        page = browser.page
        await page.set_content('<div id="gameVideo"><video autoplay muted></video></div>')
        await page.evaluate("""async () => {
          const canvas=document.createElement('canvas');canvas.width=160;canvas.height=90;
          const brush=canvas.getContext('2d');let count=0;
          setInterval(()=>{brush.fillStyle=++count%2?'red':'white';brush.fillRect(0,0,160,90)},50);
          const v=document.querySelector('video');v.srcObject=canvas.captureStream(20);await v.play();
          window.savedTracks=[];
        }""")
        game = SimpleNamespace(browser=browser, ctx=SimpleNamespace(artifact_dir=tmp_path, log=Mock()))
        for i in range(2):
            async with record_game_round(game, f"round-{i}", "drive") as path:
                await page.evaluate("savedTracks.push(__heistGallery.tracks[0])")
                await browser.input.key_down('w')
                await browser.input.key_up('w')
                await asyncio.sleep(.25)
            values = [json.loads(line)['type'] for line in (path/'timeline.jsonl').read_text().splitlines()]
            assert {'frame','keydown','keyup','recording_end'} <= set(values)
        assert await page.evaluate("savedTracks.map(t=>t.readyState)") == ['ended','ended']
        assert await page.evaluate("document.querySelector('video').srcObject.getVideoTracks()[0].readyState") == 'live'

        # Exercise Chromium's documented renderer shutdown on this local test page.
        client = await browser.context.new_cdp_session(page)
        with pytest.raises(BrowserPageCrashed):
            async with record_game_round(game, 'interrupted', 'drive') as path:
                await browser.input.key_down('w')
                async with asyncio.timeout(8):
                    while (path/'drive.webm').stat().st_size < 100:
                        await asyncio.sleep(.1)
                async with page.expect_event('crash', timeout=5000):
                    injection = asyncio.create_task(client.send('Page.crash'))
                injection.cancel()
                await asyncio.gather(injection, return_exceptions=True)
                assert not browser.input.held
                await browser.input.key_down('d')
        timeline = [json.loads(line) for line in (path/'timeline.jsonl').read_text().splitlines()]
        assert timeline[-1]['type'] == 'recording_interrupted'
        assert timeline[-1]['reason'] == 'browser_page_crashed'
        assert not any(e.get('key') == 'KeyD' for e in timeline)
        assert (path/'drive.webm').stat().st_size > 100
