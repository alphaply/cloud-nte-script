import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest
from playwright.async_api import async_playwright

from cloud_nte.core.config import Settings
from cloud_nte.game.combat.audio_dodge import (
    OUTPUT_INIT,
    READ,
    RTC_INIT,
    audio_probe,
    close_reader,
    dodge_sample,
    matched_cue,
    score,
)
from cloud_nte.game.combat.automatic_combat import DODGE_KEYS, dodge_key_receipt, execute_input
from cloud_nte.game.combat.basic_attack import basic_attack
from cloud_nte.game.combat.combat_trace import CombatTrace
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
        assert listener.interrupt.is_set() and listener.detected_at == at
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
    assert not listener.interrupt.is_set()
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


async def start_loopback_audio(page):
    # Expose numeric host candidates only to this local origin with fake devices.
    # The source is an oscillator. No microphone stream is opened.
    await page.context.grant_permissions(["microphone"], origin="http://localhost")
    async with asyncio.timeout(8):
        await page.evaluate("""async () => {
          const sender = new RTCPeerConnection(), receiver = new RTCPeerConnection();
          const ctx = new AudioContext(), tone = ctx.createOscillator();
          const dest = ctx.createMediaStreamDestination();
          window.testAudio = {sender, receiver, ctx, tone, dest};
          tone.connect(dest);
          tone.start();
          await ctx.resume();
          sender.addTrack(dest.stream.getAudioTracks()[0]);
          receiver.ontrack = ({track}) => {
            const el = document.body.appendChild(document.createElement("audio"));
            el.srcObject = new MediaStream([track]);
            el.autoplay = true;
          };
          async function exchange(from, to, description) {
            const loopback = new Promise(resolve => {
              from.onicecandidate = ({candidate}) => {
                if (!candidate || candidate.address === '127.0.0.1') resolve(candidate);
              };
            });
            await from.setLocalDescription(description);
            await to.setRemoteDescription(description);
            const candidate = await loopback;
            if (!candidate) throw new Error("No loopback ICE candidate");
            await to.addIceCandidate(candidate);
          }
          await exchange(sender, receiver, await sender.createOffer());
          await exchange(receiver, sender, await receiver.createAnswer());
        }""")
        await page.wait_for_function("""() => testAudio.receiver.connectionState === 'connected'
            && [...window.__nteRemoteAudio].some(t => t.readyState === 'live' && !t.muted)""")


@pytest.fixture
async def audio_game():
    binary = Settings().chrome_path
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            executable_path=str(binary.resolve()) if binary.exists() else None,
            args=["--autoplay-policy=no-user-gesture-required", "--allow-loopback-in-peer-connection",
                  "--use-fake-device-for-media-stream", "--mute-audio"],
        )
        try:
            page = await browser.new_page()
            await page.add_init_script(RTC_INIT)
            await page.add_init_script(OUTPUT_INIT)
            await page.route("http://localhost/probe", lambda route: route.fulfill(
                content_type="text/html", body='<button>进入</button><div id="gameVideo"><canvas width="640" height="360"></canvas></div>'))
            await page.goto("http://localhost/probe")
            await page.get_by_role("button").click()
            yield SimpleNamespace(
                browser=SimpleNamespace(page=page, input=InputController(page)),
                ctx=SimpleNamespace(emit=Mock()),
            )
        finally:
            await browser.close()


@pytest.mark.browser
async def test_game_input_and_received_webrtc_audio(audio_game):
    page = audio_game.browser.page
    await page.evaluate("""() => {window.events=[]; for(const type of ['pointerdown','pointerup'])
    document.addEventListener(type,e=>events.push([e.type,e.target.tagName]),true)}""")
    await page.evaluate(DODGE_KEYS)
    await execute_input(audio_game, Decision("dodge", "d", "声音闪避", 1))
    receipt = await dodge_key_receipt(page)
    assert receipt["browser_sequence_verified"]
    assert receipt["direction_to_shift_ms"] >= 12
    assert all(e["location"] == 1 for e in receipt["browser_events"] if e["code"] == "ShiftLeft")
    assert not audio_game.browser.input.held
    await basic_attack(audio_game, .02)
    assert await page.evaluate("events") == [["pointerdown","CANVAS"],["pointerup","CANVAS"]]
    await page.evaluate("document.body.insertAdjacentHTML('beforeend','<div style=\"position:fixed;inset:0\"></div>')")
    with pytest.raises(TaskError):
        await basic_attack(audio_game, .02)
    await start_loopback_audio(page)
    result = await audio_probe(audio_game, {})
    assert result["clock_advanced"] and result["non_silent"]
    assert result["samples"][-1]["source"] == "media_stream"
    assert await page.evaluate("""async () => [...(await testAudio.receiver.getStats()).values()]
        .some(r => r.type === 'inbound-rtp' && r.kind === 'audio' && r.packetsReceived > 0)""")


@pytest.mark.browser
async def test_muted_video_stream_without_rtc_keeps_its_audio_track(audio_game):
    page = audio_game.browser.page
    # A muted video can expose a live audio track without any peer connection.
    await page.evaluate("""async () => {
        const ctx = new AudioContext(), tone = ctx.createOscillator();
        const dest = ctx.createMediaStreamDestination();
        const video = document.body.appendChild(document.createElement("video"));
        window.testAudio = {ctx, tone, dest, video};
        tone.connect(dest);
        tone.start();
        await ctx.resume();
        video.muted = true;
        video.srcObject = dest.stream;
        await video.play();
    }""")
    result = await audio_probe(audio_game, {})
    assert result["clock_advanced"] and result["non_silent"]
    assert result["samples"][-1]["source"] == "media_stream"
    assert await page.evaluate("""() => window.__nteRemoteAudio.size === 0
        && testAudio.video.muted && !testAudio.video.paused
        && testAudio.video.srcObject.getAudioTracks()[0].readyState === 'live'""")


@pytest.mark.browser
async def test_url_audio_capture_keeps_the_player_running(audio_game):
    page = audio_game.browser.page
    # A normal URL-backed player exposes no srcObject or WebRTC track.
    await page.route("**/cue.wav", lambda route: route.fulfill(
        content_type="audio/wav",
        body=Path("src/cloud_nte/game/assets/dodge.wav").read_bytes(),
    ))
    await page.evaluate("""async () => {
        const audio = document.body.appendChild(document.createElement('audio'));
        audio.src='/cue.wav'; audio.loop=true; await audio.play();
    }""")
    result = await audio_probe(audio_game, {})
    assert result["clock_advanced"] and result["non_silent"]
    assert any(r.get("source") == "element_capture" for r in result["samples"])
    assert await page.evaluate("""() => !document.querySelector('audio').paused
        && !window.__nteAudioReader && !window.__nteMediaCaptures.size""")


@pytest.mark.browser
@pytest.mark.parametrize("alternate", ["web_audio_output", "element_stream", "silent"])
async def test_silent_placeholder_is_bypassed_only_after_an_audible_reprobe(audio_game, alternate):
    page = audio_game.browser.page
    await page.evaluate("""async alternate => {
        const ctx = new AudioContext(), tone = ctx.createOscillator();
        window.testAudio = {ctx, tone, videos:[]};
        async function stream() {
            const dest = ctx.createMediaStreamDestination();
            const video = document.body.appendChild(document.createElement('video'));
            testAudio.videos.push(video);
            video.muted = true;
            video.srcObject = dest.stream;
            await video.play();
            return dest;
        }
        await ctx.resume();
        await stream();
        const target = alternate === 'element_stream' ? await stream() : ctx.destination;
        const gain = ctx.createGain(); gain.gain.value = alternate === 'silent' ? 0 : .05;
        tone.connect(gain); gain.connect(target); tone.start();
    }""", alternate)
    rows = []
    try:
        for _ in range(19):
            row = await page.evaluate(READ)
            rows.append((row["path"] if row.get("path") else row["source"], row["id"],
                         max(map(abs, row["pcm"])), row.get("reason")))
            await asyncio.sleep(.085)
    finally:
        await close_reader(page)
    assert rows[0][0] == "element_stream" and rows[0][2] < .001
    if alternate == "silent":
        assert all(row[1] == rows[0][1] and row[2] < .001 for row in rows)
    else:
        assert all(row[0] == alternate and row[2] > .001 for row in rows[-3:])
        assert len({row[1] for row in rows}) == 2
        assert [row[3] for row in rows if row[3]] == ["silent_track"]
    assert await page.evaluate("""() => !window.__nteAudioReader && testAudio.ctx.state === 'running'
        && testAudio.videos.every(v => v.muted && !v.paused &&
            v.srcObject.getAudioTracks()[0].readyState === 'live')""")


@pytest.mark.browser
async def test_diagnostic_timing_uses_trusted_first_shift_not_dispatch_or_completion(audio_game):
    page = audio_game.browser.page
    trace = CombatTrace(time.monotonic())
    await page.evaluate(DODGE_KEYS)
    await trace.calibrate(page)
    trace.window({"source": "media_stream", "path": "rtc_track", "id": "private", "clock": 2}, 1,
                 False, time.monotonic())
    at = time.monotonic()
    trace.hit("dodge", at, .37, 100, 1893.75, "detected")
    await asyncio.sleep(.02)
    action = Decision("dodge", "d", "声音闪避", 1)
    dispatch = time.monotonic()
    await execute_input(audio_game, action)
    sent = time.monotonic()
    receipt = await dodge_key_receipt(page)
    timing = trace.sent(at, at, dispatch, dispatch, sent, action, receipt)
    assert receipt["browser_sequence_verified"]
    assert timing["hit_to_dispatch_ms"] >= 18
    assert timing["hit_to_shift_ms"] - timing["hit_to_key_ms"] >= 12
    assert timing["hit_to_shift_ms"] < timing["hit_to_completion_ms"]
    summary = trace.summary()["audio"]
    assert summary["cues"][0]["source"] == "rtc_track" and "private" not in str(summary)


@pytest.mark.browser
async def test_web_audio_output_follows_speaker_disconnect(audio_game):
    page = audio_game.browser.page
    await page.evaluate("""async () => {
        const ctx=new AudioContext(), osc=ctx.createOscillator(), gain=ctx.createGain();
        osc.connect(gain); gain.connect(ctx.destination); osc.start(); await ctx.resume();
        window.testAudio={ctx,gain};
    }""")
    result = await audio_probe(audio_game, {})
    assert result["clock_advanced"] and result["non_silent"]
    assert result["samples"][-1]["source"] == "web_audio_output"
    await page.evaluate("testAudio.gain.disconnect(testAudio.ctx.destination)")
    assert await page.evaluate("window.__nteOutput.read() === null")
