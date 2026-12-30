from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.game.common.visual import load_template
from cloud_nte.game.modules.heist.routes import browser, vision


async def test_wp4_compressed_prompt_is_within_the_upstream_acceptance_band():
    tile = load_template(Path(__file__).parent / "fixtures" / "heist_wp4_safe_prompt.png")
    frame = SimpleNamespace(tile={"prompt": tile}.__getitem__)
    playback = SimpleNamespace(tiles=AsyncMock(return_value=frame))
    assert vision.REGIONS["prompt"] == (1162, 522, 35, 136)
    assert not vision.match(tile, "heist_interac_lock_pick", .80)
    assert await browser.BrowserHeist.safe_prompt(playback)


@pytest.mark.parametrize("waits", [(True, True), (False, True), (True, False)])
async def test_optional_safe_returns_pause_time_to_the_walk(monkeypatch, waits):
    now = 0.
    keys = []

    class Timer:
        def __init__(self, duration):
            self.end = now + duration

        def expired(self):
            return now >= self.end

        def extend(self, seconds):
            self.end += seconds

    async def advance(seconds):
        nonlocal now
        now += seconds

    async def direction_down(key):
        keys.append(("down", key, now))

    async def direction_up(key):
        keys.append(("up", key, now))

    outcomes = iter(waits)

    async def wait_until(predicate, *, settle_time):
        assert settle_time == .5
        outcome = next(outcomes)
        await advance(1 if outcome else 10)
        return outcome

    monkeypatch.setattr(browser, "Timer", Timer)
    monkeypatch.setattr(browser, "time", SimpleNamespace(monotonic=lambda: now))
    playback = SimpleNamespace(
        send_key_down=direction_down, send_key_up=direction_up, result_log=Mock(),
        next_frame=lambda: advance(.25), safe_prompt=AsyncMock(side_effect=lambda: now == .75),
        is_lock_pick_active=Mock(), lock_pick_finished=Mock(), wait_until=wait_until,
        sleep=advance,
    )
    await browser.BrowserHeist.loot_safes_while_walking(playback, direction="s", time_out=2.37)
    assert [(action, key) for action, key, _ in keys] == [
        ("down", "s"), ("up", "s"), ("down", "s"), ("up", "s"),
    ]
    pause = sum(1 if matched else 10 for matched in waits) + .5
    assert keys[2][2] - keys[1][2] == pause
    # Simulated frames are spaced 0.25 s apart; movement stops on the first frame past 2.37 s.
    assert keys[3][2] - pause == 2.5
