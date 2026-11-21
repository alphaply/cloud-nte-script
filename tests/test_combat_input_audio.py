import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from playwright.async_api import async_playwright

from cloud_nte.game.combat.audio_dodge import RTC_INIT, audio_probe, dodge_sample, score
from cloud_nte.game.combat.basic_attack import basic_attack
from cloud_nte.runtime.browser import TaskError


def test_audio_match_ignores_silence_and_unrelated_noise():
    sample = dodge_sample().ravel()
    assert score(np.zeros(8192)) == 0
    assert score(np.random.default_rng(9).normal(size=8192)) < .45
    assert score(np.pad(sample, (300, 300))) > .95
    t = np.arange(8192) / 16000
    chord = sum(.07 * np.sin(2*np.pi*f*t) for f in (220, 277, 330))
    assert score(chord) < .45
    cue = sample / np.max(np.abs(sample))
    chord[500:500+len(cue)] += cue
    assert score(chord) >= .45


async def test_audio_repeated_window_and_reconnect(monkeypatch):
    from cloud_nte.game.combat import audio_dodge

    cue = np.pad(dodge_sample().ravel(), (500, 500)).tolist()
    windows = iter([
        {"status": "reading", "id": "a", "clock": 1, "pcm": cue},
        {"status": "reading", "id": "a", "clock": 1, "pcm": cue},
        {"status": "reading", "id": "a", "clock": 2, "pcm": cue},
        {"status": "no_live_audio"}, {"status": "reading", "id": "b", "clock": 1, "pcm": cue},
    ])
    async def evaluate(_):
        return next(windows)

    clock = [10., 10.1, 11.]
    monkeypatch.setattr(audio_dodge, "time", SimpleNamespace(monotonic=lambda: clock.pop(0)))
    listener = audio_dodge.AudioDodge()
    game = SimpleNamespace(browser=SimpleNamespace(page=SimpleNamespace(evaluate=evaluate)),
                           ctx=SimpleNamespace(log=Mock()))
    worker = asyncio.create_task(listener.listen(game))
    try:
        async with asyncio.timeout(3):
            while listener.hits < 2:
                await asyncio.sleep(.01)
    finally:
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
    assert listener.windows == 3
    assert "闪避音轨状态 stalled" in [call.args[0] for call in game.ctx.log.call_args_list]


@pytest.mark.browser
async def test_game_input_and_received_webrtc_audio():
    binary = Path(".runtime/chrome-win64/chrome.exe")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(binary.resolve()) if binary.exists() else None,
                                           args=["--autoplay-policy=no-user-gesture-required"])
        try:
            page = await browser.new_page()
            await page.add_init_script(RTC_INIT)
            await page.route("http://localhost/probe", lambda route: route.fulfill(
                content_type="text/html", body='<button>进入</button><div id="gameVideo"><canvas width="640" height="360"></canvas></div>'))
            await page.goto("http://localhost/probe")
            await page.get_by_role("button").click()
            await page.evaluate("""() => {window.events=[]; for(const type of ['pointerdown','pointerup'])
            document.addEventListener(type,e=>events.push([e.type,e.target.tagName]),true)}""")
            game = SimpleNamespace(browser=SimpleNamespace(page=page),ctx=SimpleNamespace(emit=Mock()))
            await basic_attack(game,.02)
            assert await page.evaluate("events") == [["pointerdown","CANVAS"],["pointerup","CANVAS"]]
            await page.evaluate("document.body.insertAdjacentHTML('beforeend','<div style=\"position:fixed;inset:0\"></div>')")
            with pytest.raises(TaskError):
                await basic_attack(game,.02)
            await page.evaluate("""async () => {
              const a=new RTCPeerConnection(), b=new RTCPeerConnection(), ctx=new AudioContext();
              window.keep=[a,b,ctx];b.ontrack=e=>{const el=document.createElement("audio");
              el.srcObject=new MediaStream([e.track]);el.autoplay=true;document.body.append(el);}; const osc=ctx.createOscillator(), dest=ctx.createMediaStreamDestination();
              osc.connect(dest);osc.start();await ctx.resume();a.addTrack(dest.stream.getAudioTracks()[0]);
              for(const [src,dst] of [[a,b],[b,a]]) src.onicecandidate=e=>{if(e.candidate)dst.addIceCandidate(e.candidate)};
              await a.setLocalDescription(await a.createOffer());await b.setRemoteDescription(a.localDescription);
              await b.setLocalDescription(await b.createAnswer());await a.setRemoteDescription(b.localDescription);
            }""")
            await asyncio.sleep(.5)
            result = await audio_probe(game,{})
            assert result["clock_advanced"] and result["non_silent"]
        finally:
            await browser.close()
