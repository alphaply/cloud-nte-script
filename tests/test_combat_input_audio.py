import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest
from playwright.async_api import async_playwright

from cloud_nte.game.combat.audio_dodge import (
    OUTPUT_INIT,
    RTC_INIT,
    audio_probe,
    dodge_sample,
    matched_cue,
    score,
)
from cloud_nte.game.combat.automatic_combat import DODGE_KEYS, dodge_key_receipt, execute_input
from cloud_nte.game.combat.basic_attack import basic_attack
from cloud_nte.game.combat.rotation import Decision
from cloud_nte.runtime.browser import InputController, TaskError


@pytest.mark.asyncio
@pytest.mark.parametrize("after", ["centered", "locked", "covered", "uncentered"])
async def test_confirm_mouse_landing_before_attack(after):
    surface = dict(x=100, y=60, target="gamePlayLayer", locked=False, centered=False)
    final = None if after == "covered" else {**surface, "locked": after == "locked", "centered": after == "centered"}
    page = SimpleNamespace(mouse=AsyncMock(), evaluate=AsyncMock(side_effect=[surface, surface, final, {}]))
    game = SimpleNamespace(browser=SimpleNamespace(page=page), ctx=SimpleNamespace(emit=Mock()))
    if after in {"covered", "uncentered"}:
        with pytest.raises(TaskError) as error:
            await basic_attack(game, .01, sleep=AsyncMock())
        assert error.value.code == "combat_surface_changed"
        page.mouse.down.assert_not_awaited()
    else:
        await basic_attack(game, .01, sleep=AsyncMock())
        page.mouse.down.assert_awaited_once()
        page.mouse.up.assert_awaited_once()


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


@pytest.mark.parametrize("kind", ["dodge", "counter"])
def test_cue_type_selects_distinct_input(kind):
    pcm = dodge_sample(kind).ravel()
    windows = [pcm[i:i+3200] for i in range(0, len(pcm)-3199, 400)]
    assert kind in {matched_cue(window) for window in windows}
    assert matched_cue(np.zeros_like(pcm)) is None


def test_matched_cue_details_applies_dodge_weight_priority(monkeypatch):
    from cloud_nte.game.combat import audio_dodge

    # Dodge ratio (0.14/0.13 * 1.25 = 1.346) beats close counter ratio (0.125/0.12 * 1.0 = 1.042).
    monkeypatch.setattr(audio_dodge, "cue_scores", lambda _pcm: {"dodge": 0.14, "counter": 0.125})
    kind, score_val, _ = audio_dodge.matched_cue_details(np.zeros(3200))
    assert kind == "dodge" and score_val == 0.14

    # Strongly dominant counter (0.30/0.12 * 1.0 = 2.50 > 1.26) wins over borderline dodge.
    monkeypatch.setattr(audio_dodge, "cue_scores", lambda _pcm: {"dodge": 0.131, "counter": 0.30})
    kind, score_val, _ = audio_dodge.matched_cue_details(np.zeros(3200))
    assert kind == "counter" and score_val == 0.30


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
    immediate = []

    async def dodge(at):
        assert listener.interrupt.is_set() and listener.until == 0
        immediate.append(at)

    worker = asyncio.create_task(listener.listen(game, dodge))
    try:
        async with asyncio.timeout(3):
            while listener.hits < 2:
                await asyncio.sleep(.01)
    finally:
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
    assert listener.windows == 3
    assert immediate == [10., 11.]
    assert "闪避音轨状态 stalled" in [call.args[0] for call in game.ctx.log.call_args_list]


async def test_dodge_waits_for_the_browser_to_accept_direction():
    direction_received = False

    async def down(key):
        nonlocal direction_received
        assert key == "d"
        await asyncio.sleep(.05)
        direction_received = True

    async def press(key, delay):
        assert direction_received
        assert key == "ShiftLeft" and delay == 40

    keyboard = SimpleNamespace(down=down, press=AsyncMock(side_effect=press), up=AsyncMock())
    game = SimpleNamespace(browser=SimpleNamespace(page=SimpleNamespace(keyboard=keyboard), input=None))
    await execute_input(game, Decision("dodge", "d", "声音闪避", 1))
    assert keyboard.press.await_count == 2
    keyboard.up.assert_awaited_once_with("d")


@pytest.mark.browser
async def test_game_input_and_received_webrtc_audio():
    binary = Path(".runtime/chrome-win64/chrome.exe")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=str(binary.resolve()) if binary.exists() else None,
                                           args=["--autoplay-policy=no-user-gesture-required"])
        try:
            page = await browser.new_page()
            await page.add_init_script(RTC_INIT)
            await page.add_init_script(OUTPUT_INIT)
            await page.route("http://localhost/probe", lambda route: route.fulfill(
                content_type="text/html", body='<button>进入</button><div id="gameVideo"><canvas width="640" height="360"></canvas></div>'))
            await page.goto("http://localhost/probe")
            await page.get_by_role("button").click()
            await page.evaluate("""() => {window.events=[]; for(const type of ['pointerdown','pointerup'])
            document.addEventListener(type,e=>events.push([e.type,e.target.tagName]),true)}""")
            game = SimpleNamespace(browser=SimpleNamespace(page=page),ctx=SimpleNamespace(emit=Mock()))
            game.browser.input = InputController(page)
            await page.evaluate(DODGE_KEYS)
            await execute_input(game, Decision("dodge", "d", "声音闪避", 1))
            receipt = await dodge_key_receipt(page)
            assert receipt["browser_sequence_verified"]
            assert receipt["direction_to_shift_ms"] >= 12
            assert all(e["location"] == 1 for e in receipt["browser_events"] if e["code"] == "ShiftLeft")
            assert not game.browser.input.held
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
            # A normal URL-backed player exposes no srcObject or WebRTC track.
            await page.goto("http://localhost/probe")
            await page.route("**/cue.wav", lambda route: route.fulfill(
                content_type="audio/wav",
                body=Path("src/cloud_nte/game/assets/dodge.wav").read_bytes(),
            ))
            await page.evaluate("""async () => {
                const audio = document.body.appendChild(document.createElement('audio'));
                audio.src='/cue.wav'; audio.loop=true; await audio.play();
            }""")
            result = await audio_probe(game, {})
            assert result["clock_advanced"] and result["non_silent"]
            assert any(r.get("source") == "element_capture" for r in result["samples"])
            assert await page.evaluate("""() => !document.querySelector('audio').paused
                && !window.__nteAudioReader && !window.__nteMediaCaptures.size""")
            await page.goto("http://localhost/probe")
            await page.evaluate("""async () => {
                const ctx=new AudioContext(), osc=ctx.createOscillator(), gain=ctx.createGain();
                osc.connect(gain); gain.connect(ctx.destination); osc.start(); await ctx.resume();
                window.testAudio={ctx,gain};
            }""")
            result = await audio_probe(game, {})
            assert result["non_silent"] and result["samples"][-1]["source"] == "web_audio_output"
            await page.evaluate("testAudio.gain.disconnect(testAudio.ctx.destination)")
            assert await page.evaluate("window.__nteOutput.read() === null")
        finally:
            await browser.close()
