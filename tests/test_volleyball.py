from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from cloud_nte.planning.plans import ModuleInstance, module_config
from cloud_nte.planning.routine import RoutineConfig, VolleyballConfig
from cloud_nte.runtime.browser import TaskError

cv2 = pytest.importorskip("cv2")
task = pytest.importorskip("cloud_nte.game.modules.volleyball.task")
vision = pytest.importorskip("cloud_nte.game.modules.volleyball.vision")


def test_independent_instances_and_roster():
    base = RoutineConfig()
    week = ModuleInstance(kind="volleyball")
    challenge = ModuleInstance(kind="volleyball", params={"volleyball": {"mode": "challenge", "matches": 5}})
    assert module_config(base, week).volleyball.mode == "weekly"
    assert module_config(base, week).volleyball.weekly_matches is None
    assert module_config(base, challenge).volleyball.mode == "challenge"
    assert module_config(base, challenge).volleyball.matches == 5
    with pytest.raises(ValidationError):
        VolleyballConfig(players=["ab" * 10, "ab" * 10])


@pytest.mark.parametrize("width,height", [(1920, 1080), (1280, 720)])
def test_star_icons_count_separately_and_ignore_unearned(width, height):
    import numpy as np

    frame = np.zeros((height, width, 3), dtype=np.uint8)
    icon = vision.template("star", width, height)
    h, w = icon.shape[:2]
    x = round(1806 * width / 1920)
    for index, reference_y in enumerate([563, 623, 683]):
        y = round(reference_y * height / 1080)
        frame[y : y + h, x : x + w] = icon
        assert len(vision.markers(frame, "star")) == index + 1
    frame[y : y + h, x : x + w] = cv2.cvtColor(
        cv2.cvtColor(icon, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR
    )
    assert len(vision.markers(frame, "star")) == 2


@pytest.mark.parametrize(("stars", "button"), [(2, (0.1, 0.81)), (3, (0.1, 0.73))])
async def test_retries_count_and_stop_before_next_click(monkeypatch, stars, button):
    game = SimpleNamespace(
        find=AsyncMock(return_value=None),
        tap=AsyncMock(),
        ctx=SimpleNamespace(log=Mock(), emit=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    for method in ("volleyball_open", "enter_court", "rookie_stage"):
        monkeypatch.setattr(task, method, AsyncMock(return_value="职业赛场01"))
    waiter = AsyncMock(return_value="playing")
    monkeypatch.setattr(task, "wait_for_play", waiter)
    monkeypatch.setattr(task, "match_result", AsyncMock(return_value=(object(), (0.1, 0.81))))
    monkeypatch.setattr(
        task, "markers", lambda frame, name: [1] * stars if name == "star" else [(0.1, 0.73)]
    )
    result = await task.volleyball(game, RoutineConfig(volleyball={"mode": "challenge", "matches": 3}))
    assert result.verified and result.details["matches"] == 3
    assert waiter.await_count == 3
    assert [call.args for call in game.tap.await_args_list] == [button, button]
    game.browser.input.release.assert_awaited_once()


@pytest.mark.parametrize(("stage", "x"), [("小组赛", .35), ("冠军赛", .66)])
async def test_weekly_schedule_waits_for_the_visible_highlighted_card(monkeypatch, stage, x):
    import numpy as np

    empty = np.zeros((180, 320, 3), dtype=np.uint8)
    card = empty.copy()
    center = round(320 * x)
    card[87:93, center-15:center+15] = (40, 180, 230)
    frame = AsyncMock(side_effect=[SimpleNamespace(pixels=image) for image in (empty, card, card)])

    async def find(label, *args, **kwargs):
        if label == "赛程进度" or (label == stage and frame.await_count == 3):
            return SimpleNamespace(x=x, y=.5)
        return None

    game = SimpleNamespace(frame=frame, find=find, tap=AsyncMock())
    monkeypatch.setattr(task, "markers", lambda *_: [])
    monkeypatch.setattr(task.asyncio, "sleep", AsyncMock())
    await task.open_week_schedule(game)
    assert frame.await_count == 3
    game.tap.assert_awaited_once_with(x, .5)


async def test_weekly_never_submits_start_twice(monkeypatch):
    game = SimpleNamespace(
        ctx=SimpleNamespace(log=Mock(), account_state={}),
        texts=AsyncMock(
            return_value=[
                SimpleNamespace(text="残虹", x=0.27, score=0.97),
                SimpleNamespace(text="「零」", x=0.37, score=0.96),
            ]
        ),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        find=AsyncMock(return_value=SimpleNamespace(text="选择参赛球员")),
        tap=AsyncMock(),
    )
    monkeypatch.setattr(task, "pick_team", AsyncMock())
    monkeypatch.setattr(
        task, "markers", lambda frame, name: [(0.4, 0.9)] if name == "wc_start" else []
    )
    monkeypatch.setattr(
        task,
        "wait_for_play",
        AsyncMock(side_effect=TaskError("volleyball_start_unknown", "结果未知")),
    )
    with pytest.raises(TaskError, match="结果未知"):
        await task.start_weekly(game)
    game.tap.assert_awaited_once_with(0.4, 0.9)
    task.pick_team.assert_awaited_once_with(game, task.DEFAULT_PLAYERS)


def test_serve_color_excludes_dim_controls():
    import numpy as np

    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[438:451, 1819:1852] = 235
    assert not vision.serving(frame)
    frame[438:451, 1819:1852] = 250
    assert vision.serving(frame)


def test_serve_strip_alone_cannot_authorize_jump_serve():
    import numpy as np

    frame = np.zeros((270, 480, 3), dtype=np.uint8)
    frame[109:114, 454:464] = 255
    frame[119:121, 250:252] = (0, 255, 255)
    frame[121:123, 250:252] = (255, 0, 0)
    assert vision.serving(frame)
    assert not vision.near_server_has_ball(frame)
    frame[115:120, 245:257] = (0, 255, 255)
    frame[120:124, 245:257] = (255, 0, 0)
    assert vision.near_server_has_ball(frame)
    frame[114:125, 244:258] = 0
    frame[116:118, 248:255] = (0, 255, 255)
    frame[118:120, 248:255] = (255, 0, 0)
    assert not vision.near_server_has_ball(frame)
    frame[104:143, 284:320] = (210, 130, 70)
    assert vision.near_server_has_ball(frame)


async def test_spike_fires_once_at_calibrated_airborne_delay(monkeypatch):
    # A brief jump cue precedes the airborne strike legend at 1.75 seconds.
    now = 0.0
    sent = []

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def hold(key, duration):
        sent.append((key, round(now, 3), duration))
        await sleep(duration)

    class FakeSampler:
        mean_latency_ms = 14.2

        async def sample(self):
            if now >= 2.10:
                return vision.RallyHudState(False, False, False, False, False, False, None)
            if 1.75 <= now < 2.0:
                return vision.RallyHudState(True, False, True, False, True, False, None)
            if 0.90 <= now < 1.00:
                return vision.RallyHudState(True, False, True, True, False, False, None)
            return vision.RallyHudState(True, False, True, False, False, False, None)

    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=sleep))
    game = SimpleNamespace(
        checkpoint=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold, key_down=AsyncMock(), key_up=AsyncMock())),
    )
    inputs = task.RallyInputs(auto_spike_checked=True, auto_spike_off=False)
    await task.play_rally(game, True, inputs, sampler=FakeSampler())
    k_hits = [item for item in sent if item[0] == "k"]
    j_hits = [item for item in sent if item[0] == "j"]
    k_hits = [item for item in k_hits if item[1] >= 0.9]
    assert len(k_hits) == 1
    jump = next(t for key, t, _ in sent if key == "Space")
    assert 0.9 <= jump < 1.0
    assert 1.75 <= k_hits[0][1] < 1.83
    # Must NOT press J during pre_spike or during the post-jump airborne wait!
    assert all(not (0.90 <= t < k_hits[0][1]) for _, t, _ in j_hits)
    assert inputs.spikes == 1 and "扣球 K 共 1 次" in game.ctx.log.call_args.args[0]


@pytest.mark.parametrize("scale", [1, 2])
def test_spike_controls_require_the_airborne_legend(scale):
    import numpy as np

    frame = np.zeros((540, 960, 3), dtype=np.uint8)
    frame[354:357, 899:919] = 240
    frame[372:375, 904:919] = 240

    def detected():
        return vision.spike_controls_active(
            np.repeat(np.repeat(frame, scale, axis=0), scale, axis=1)
        )

    assert detected()
    # Real airborne frames still show SPACE while both strike labels are available.
    frame[389:392, 884:900] = 240
    assert detected()
    frame[372:375, 904:919] = 0
    assert not detected()


async def test_auto_spike_is_disabled_on_new_match_and_manual_space_triggers_spike(monkeypatch):
    monkeypatch.setattr(task, "near_server_has_ball", lambda _: True)
    # First rally sees toast "已打开自动扣球" -> presses 'r' a second time -> sees "已关闭自动扣球" ->
    # Jump on the ring and send one strike once the airborne legend lights up.
    now = 0.0
    sent = []
    auto_on = False  # starts OFF, first R flips to ON, second R flips to OFF

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def hold(key, duration):
        nonlocal auto_on
        sent.append((key, round(now, 3), duration))
        if key == "r":
            auto_on = not auto_on
        await sleep(duration)

    async def texts(region, fresh=False):
        return [SimpleNamespace(text="已打开自动扣球" if auto_on else "已关闭自动扣球")]

    class FakeSampler:
        mean_latency_ms = 12.0

        async def sample(self):
            if now >= 2.75:
                return vision.RallyHudState(False, False, False, False, False, False, None)
            if now < 0.20:
                return vision.RallyHudState(True, True, False, False, False, False, None)
            if 2.15 <= now < 2.5:
                return vision.RallyHudState(True, False, True, False, True, False, None)
            if 1.40 <= now < 2.00:
                return vision.RallyHudState(True, False, True, True, False, False, None)
            return vision.RallyHudState(True, False, True, False, False, False, None)

    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=sleep))
    game = SimpleNamespace(
        checkpoint=AsyncMock(),
        texts=texts,
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold, key_down=AsyncMock(), key_up=AsyncMock())),
    )
    inputs = task.RallyInputs()
    await task.play_rally(game, True, inputs, sampler=FakeSampler())
    keys = [k for k, _, _ in sent]
    assert keys[:2] == ["r", "r"]
    space_hits = [(k, t) for k, t, _ in sent if k == "Space"]
    k_hits = [(k, t) for k, t, _ in sent if k == "k"]
    assert len(space_hits) == 1 and 1.40 <= space_hits[0][1] <= 1.50
    assert len([t for _, t in k_hits if 2.15 <= t < 2.32]) == 1
    assert inputs.auto_spike_checked and inputs.auto_spike_off and inputs.spikes == 1
    assert not any(k in ("a", "d", "w", "s") for k in keys)


async def test_auto_spike_single_press_when_initially_on(monkeypatch):
    sent = []

    async def hold(key, duration):
        sent.append(key)

    game = SimpleNamespace(
        checkpoint=AsyncMock(),
        texts=AsyncMock(return_value=[SimpleNamespace(text="自动扣球已关闭")]),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold, key_down=AsyncMock(), key_up=AsyncMock())),
    )
    assert await task._ensure_auto_spike_off(game) is True
    assert sent == ["r"]


def test_settlement_won_banner_and_zero_stars_on_loss():
    import numpy as np

    win_frame = np.zeros((540, 960, 3), dtype=np.uint8)
    win_frame[50:120, 650:920] = (40, 210, 240)  # gold in BGR
    assert vision.settlement_won(win_frame) is True

    lose_frame = np.zeros((540, 960, 3), dtype=np.uint8)
    lose_frame[50:120, 650:920] = (240, 210, 80)  # cyan in BGR
    assert vision.settlement_won(lose_frame) is False


async def test_serve_wait_hands_off_to_receive_when_hud_changes(monkeypatch):
    monkeypatch.setattr(task, "near_server_has_ball", lambda frame: True)
    now = 0.0
    sent = []

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def hold(key, duration):
        sent.append((key, round(now, 3)))
        await sleep(duration)

    class FakeSampler:
        mean_latency_ms = 10.0

        async def sample(self):
            if now >= 1.48:
                return vision.RallyHudState(False, False, False, False, False, False, None)
            if now < 1.30:
                return vision.RallyHudState(True, True, False, False, False, False, None)
            return vision.RallyHudState(True, False, True, False, False, False, (0.34, 0.82))

    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=sleep))
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        checkpoint=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold, key_down=AsyncMock(), key_up=AsyncMock())),
    )
    await task.play_rally(
        game, True, task.RallyInputs(auto_spike_checked=True), sampler=FakeSampler()
    )
    # Start the receive burst as soon as the serve prompt clears.
    assert [key for key, _ in sent] == ["j", "j", "j"]
    assert 1.30 <= sent[1][1] < 1.40
    game.browser.input.key_down.assert_not_awaited()


@pytest.mark.parametrize("near_ball", [True, False])
async def test_only_confirmed_near_server_hits_k_after_toss(monkeypatch, near_ball):
    monkeypatch.setattr(task, "near_server_has_ball", lambda frame: near_ball)
    monkeypatch.setattr(
        task, "read_rally_hud_from_frame",
        lambda _: vision.RallyHudState(True, True, False, False, False, False),
    )
    now = 0.0
    sent = []

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def hold(key, duration):
        sent.append((key, round(now, 3)))
        await sleep(duration)

    class FakeSampler:
        mean_latency_ms = 10.0

        async def sample(self):
            if now >= 3.50:
                return vision.RallyHudState(False, False, False, False, False, False, None)
            if now < 3.38:
                return vision.RallyHudState(True, True, False, False, False, False, None)
            return vision.RallyHudState(True, False, True, False, False, False, (0.34, 0.82))

    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=sleep))
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        checkpoint=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold, key_down=AsyncMock(), key_up=AsyncMock())),
    )
    await task.play_rally(
        game, True, task.RallyInputs(auto_spike_checked=near_ball), sampler=FakeSampler()
    )
    assert sent[0] == ("j", 0.0)
    if near_ball:
        assert sent[1][0] == "k" and 2.50 <= sent[1][1] <= 2.65
    else:
        assert len(sent) >= 5 and all(key == "j" for key, _ in sent)
        assert sent[1][1] - sent[0][1] == pytest.approx(task.RECEIVE_INTERVAL)


@pytest.mark.parametrize(("scenario", "keys", "error"), [
    ("retry", "jkjkjjj", None),
    ("retry_then_early_receive", "jkj", None),
    ("only_one_held_frame", "jk", None),
    ("prompt_disappears", "jk", None),
    ("opponent", "", None),
    ("late_detection", "jk", None),
    ("no_ball_after_k", "jk", "volleyball_serve_stalled"),
    ("always_held", "jkjkjk", "volleyball_serve_stalled"),
    ("stale_video", "j", "volleyball_video_stalled"),
])
async def test_serve_recovery_requires_fresh_held_ball_and_has_a_limit(monkeypatch, scenario, keys, error):
    import numpy as np

    now = 0.0
    sent = []
    observations = []
    held = np.zeros((1080, 1920, 3), dtype=np.uint8)
    icon = vision.template("exit_1", 1920, 1080)
    h, w = icon.shape[:2]
    held[25:25+h, 22:22+w] = icon
    held[438:451, 1819:1852] = 255
    empty = held.copy()
    held[460:480, 980:1028] = (0, 255, 255)
    held[480:496, 980:1028] = (255, 0, 0)
    serving = vision.read_rally_hud_from_frame(held)
    assert serving.serve_active and vision.near_server_has_ball(held)
    playing = vision.RallyHudState(True, False, True, False, False, False)
    ended = vision.RallyHudState(False, False, False, False, False, False)

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def hold(key, duration):
        sent.append((key, now))
        await sleep(duration)

    async def frame(*, fresh):
        assert fresh
        observations.append(now)
        if (scenario == "opponent"
                or (scenario == "late_detection" and len(observations) == 1)
                or (scenario == "no_ball_after_k" and sent)
                or (scenario == "only_one_held_frame" and len(observations) > 2)):
            return SimpleNamespace(pixels=empty)
        if scenario == "prompt_disappears" and len(observations) == 3:
            return SimpleNamespace(pixels=np.zeros_like(held))
        return SimpleNamespace(pixels=held)

    async def sample():
        if scenario == "stale_video" and sent:
            return None
        if scenario in ("always_held", "no_ball_after_k"):
            return serving
        handoff = 6.6 if scenario == "retry_then_early_receive" else 9.2
        if now < handoff:
            return serving
        return playing if now < handoff + 0.3 else ended

    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=sleep))
    game = SimpleNamespace(
        frame=frame, checkpoint=AsyncMock(), ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold)),
    )
    rally = task.play_rally(
        game, scenario == "retry", task.RallyInputs(auto_spike_checked=True),
        sampler=SimpleNamespace(sample=sample, mean_latency_ms=10.0),
    )
    if error:
        with pytest.raises(TaskError) as exc:
            await rally
        assert exc.value.code == error
        if error == "volleyball_serve_stalled":
            assert exc.value.details["serve_attempts"] == keys.count("j")
        assert now < 26
    else:
        await rally
    assert "".join(key for key, _ in sent) == keys
    if scenario == "retry":
        assert observations[1] >= sent[1][1] + task.SERVE_SETTLE
        assert sent[2][1] >= observations[2] >= observations[1] + 0.25
        assert any("第 2 次抛球后已切至接传" in call.args[0] for call in game.ctx.log.call_args_list)


async def test_settlement_outcome_parses_score_and_win_flag(monkeypatch):
    game = SimpleNamespace(
        find=AsyncMock(return_value=None),
        texts=AsyncMock(return_value=[SimpleNamespace(text="7 - 3", score=0.98)]),
    )
    monkeypatch.setattr(task, "markers", lambda *args: [1, 2, 3])
    stars, score, won = await task.settlement_outcome(game, object())
    assert stars == 3 and score == "7-3" and won is True


async def test_sampler_uses_frame_fallback_when_no_browser_page():
    import numpy as np

    frame = np.zeros((540, 960, 3), dtype=np.uint8)
    game = SimpleNamespace(
        browser=SimpleNamespace(),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=frame)),
    )
    sampler = task.VolleyballSampler(game)
    state = await sampler.sample()
    assert state is not None and not state.in_rally
    game.frame.assert_awaited_once_with(fresh=True)


def test_read_rally_hud_from_tiles_detects_serve_airborne_and_player_pos():
    import numpy as np

    from cloud_nte.game.combat.combat_capture import VideoTiles

    layout = {}
    w, h = 0, 0
    for name, region in vision.VOLLEYBALL_TILES.items():
        x, y, rw, rh, *dest = region
        dw, dh = dest or (rw, rh)
        layout[name] = (x, y, rw, rh, 0, h, *dest)
        w, h = max(w, dw), h + dh
    atlas = np.zeros((h, w, 3), dtype=np.uint8)
    # Draw exit_1 icon into exit tile
    icon = vision.template("exit_1", 1920, 1080)
    eh, ew = icon.shape[:2]
    atlas[16 : 16 + eh, 20 : 20 + ew] = icon
    # Draw OK-NTE cyan SPACE ring into ring tile
    _, _, _, _, rx, ry, *_ = layout["ring"]
    atlas[ry + 10 : ry + 60, rx + 20 : rx + 80] = (175, 165, 85)

    tiles = VideoTiles(atlas, 0.0, 1, 0.0, 12.0, "video_tiles", True, layout)
    state = vision.read_rally_hud_from_tiles(tiles)
    assert state.in_rally and state.rally_active and state.pre_spike and not state.serve_active
    assert not state.airborne_spike and state.player_pos is None


async def test_weekly_single_match_with_override_stops_at_receipt(monkeypatch):
    players = ["a" * 20, "b" * 20]
    names = ["残虹", "真红"]
    game = SimpleNamespace(
        tap=AsyncMock(),
        find=AsyncMock(return_value=None),
        ctx=SimpleNamespace(log=Mock(), emit=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    for name in ("volleyball_open", "enter_court", "open_week_schedule", "start_weekly"):
        monkeypatch.setattr(task, name, AsyncMock())
    monkeypatch.setattr(task, "wait_for_play", AsyncMock(return_value="lineup"))
    monkeypatch.setattr(task, "match_result", AsyncMock(return_value=(object(), (0.3, 0.7))))
    config = RoutineConfig(
        volleyball={
            "mode": "weekly",
            "weekly_matches": 1,
            "limit": "minutes",
            "override_players": players,
        }
    )
    result = await task.volleyball(game, config, expected_weekly_names=names)
    task.start_weekly.assert_awaited_once_with(game, players, names)
    assert result.details["matches"] == 1 and result.details["stop_reason"] == "matches"
    game.tap.assert_not_awaited()


async def test_historical_stars_on_loss_do_not_advance(monkeypatch):
    game = SimpleNamespace(find=AsyncMock(return_value=object()))
    monkeypatch.setattr(task, "markers", lambda *args: [1, 2, 3])
    assert await task.settlement_stars(game, object()) == 0


async def test_experience_restarts_after_each_settlement(monkeypatch):
    game = SimpleNamespace(
        tap=AsyncMock(),
        ctx=SimpleNamespace(log=Mock(), emit=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    for method in ("volleyball_open", "enter_court", "rookie_stage", "wait_for_play"):
        monkeypatch.setattr(task, method, AsyncMock(return_value="playing"))
    stop = TaskError("video_stalled", "测试断流")
    result = AsyncMock(side_effect=[(object(), (0.1, 0.81)), (object(), (0.1, 0.81)), stop])
    monkeypatch.setattr(task, "match_result", result)
    with pytest.raises(TaskError) as error:
        await task.volleyball(game, RoutineConfig(volleyball={"mode": "experience"}))
    assert error.value.details["matches"] == 2
    assert [call.args for call in game.tap.await_args_list] == [(0.1, 0.81), (0.1, 0.81)]
    game.browser.input.release.assert_awaited_once()


async def test_experience_probe_stops_on_first_settlement_without_restarting(monkeypatch):
    game = SimpleNamespace(
        tap=AsyncMock(),
        ctx=SimpleNamespace(log=Mock(), emit=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    for method in ("volleyball_open", "enter_court", "rookie_stage", "wait_for_play"):
        monkeypatch.setattr(task, method, AsyncMock(return_value="playing"))
    match = AsyncMock(return_value=(object(), (0.1, 0.81)))
    monkeypatch.setattr(task, "match_result", match)
    result = await task.volleyball(game, RoutineConfig(volleyball={"mode": "experience"}), experience_probe_rounds=1)
    assert result.details["matches"] == 1
    assert result.details["stop_reason"] == "inspection_limit"
    match.assert_awaited_once()
    game.tap.assert_not_awaited()
    game.browser.input.release.assert_awaited_once()


async def test_time_limit_releases_input_without_counting_live_match(monkeypatch):
    import asyncio

    game = SimpleNamespace(ctx=SimpleNamespace(account_state={}), browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())))

    async def waiting(*args):
        await asyncio.sleep(5)

    monkeypatch.setattr(task, "volleyball_open", waiting)
    config = SimpleNamespace(
        volleyball=SimpleNamespace(mode="challenge", limit="minutes", minutes=0.0001, players=[], override_players=[])
    )
    result = await task.volleyball(game, config)
    assert result.details["stop_reason"] == "minutes" and result.details["matches"] == 0
    game.browser.input.release.assert_awaited_once()


def test_week_slots_and_account_portraits(client, account, settings):
    from cloud_nte.game.modules.volleyball.roster import roster_path

    path = "/api/v1/accounts/" + account["id"]
    portrait_dir = settings.data_dir / "profiles" / account["id"]
    portrait_dir.mkdir(parents=True, exist_ok=True)
    roster_path(portrait_dir, account["expected_uid"]).write_text('{"face":"thumbnail"}', "utf8")
    assert client.get(path + "/volleyball-players").json() == {"face": "thumbnail"}
    other = client.post("/api/v1/accounts", json={"name": "另一个账号"}).json()
    assert client.get(f"/api/v1/accounts/{other['id']}/volleyball-players").json() == {}
    assert any(m["kind"] == "volleyball" for m in client.get("/api/v1/modules").json()["modules"])
    week = client.get(path + "/week-plan").json()
    draft = {k: week[k] for k in ("timezone", "revision", "slots", "module_defaults")}
    draft["module_defaults"]["volleyball"]["volleyball"]["players"] = ["a" * 20, "b" * 20]
    for day, mode in [(2, "challenge"), (4, "experience"), (6, "weekly")]:
        draft["slots"].append(
            {
                "id": f"{day:032x}",
                "name": mode,
                "weekday": day,
                "time": "18:00",
                "automatic": True,
                "defaults": week["base"],
                "modules": [{"kind": "volleyball", "params": {"volleyball": {"mode": mode}}}],
            }
        )
    updated = client.put(path + "/week-plan", json=draft)
    assert updated.is_success, updated.text
    assert [s["modules"][0]["params"]["volleyball"]["mode"] for s in updated.json()["slots"]] == [
        "challenge",
        "experience",
        "weekly",
    ]


async def test_wait_for_play_retries_restart_only_in_challenge(monkeypatch):
    now = 0.0
    step = 0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    def fake_markers(frame, name):
        nonlocal step
        if name == "exit_1":
            return [(0.02, 0.03)] if step >= 12 else []
        if name == "restart":
            return [(0.06, 0.81)]
        return []

    async def frame(fresh=False):
        nonlocal step
        step += 1
        return SimpleNamespace(pixels=object())

    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(task, "markers", fake_markers)
    game = SimpleNamespace(
        frame=frame,
        markers=AsyncMock(return_value=[]),
        find=AsyncMock(return_value=None),
        tap=AsyncMock(),
    )
    assert await task.wait_for_play(game, weekly=False, after_result=True) == "playing"
    game.tap.assert_awaited_once_with(0.06, 0.81)

    now = 0.0
    step = 0
    weekly_game = SimpleNamespace(
        frame=frame,
        markers=AsyncMock(return_value=[]),
        find=AsyncMock(return_value=None),
        tap=AsyncMock(),
    )
    assert await task.wait_for_play(weekly_game, weekly=True, after_result=True) == "playing"
    weekly_game.tap.assert_not_awaited()


async def test_intro_rechecks_skip_confirmation_even_with_skip_icon_behind_it(monkeypatch):
    now = 0.
    clicks = []
    skip = SimpleNamespace(x=.93, y=.07)
    confirm = SimpleNamespace(x=.60, y=.66)

    async def tap(x, y, **kwargs):
        clicks.append((x, y, now))

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def find(label, *args, **kwargs):
        if 1 <= len(clicks) <= 2 and (label == "是否跳过" or label == ["确认", "确定"]):
            return confirm

    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=object())),
        markers=AsyncMock(side_effect=lambda *args: [skip] if len(clicks) < 3 else []),
        ctx=SimpleNamespace(log=Mock()), find=find, tap=tap,
    )
    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(task, "markers", lambda frame, name: name == "exit_1" and len(clicks) == 3)
    assert await task.wait_for_play(game, weekly=False) == "playing"
    assert [(x, y) for x, y, _ in clicks] == [(.93, .07), (.60, .66), (.60, .66)]
    assert clicks[-1][2] - clicks[1][2] >= 3.


def test_hud_bright_sky_over_serve_does_not_block_rally_or_spike():
    import numpy as np

    # White sand / bright sky across the ring tile must NOT trigger cyan SPACE ring.
    ring_tile = np.full((80, 110, 3), (235, 240, 245), dtype=np.uint8)
    assert not vision.ring_in_tile(ring_tile)
    ring_tile[10:60, 20:80] = (175, 165, 85)
    assert vision.ring_in_tile(ring_tile)


async def test_auto_spike_off_polls_second_toast_before_giving_up():
    sent = []
    polls = iter(
        [
            [SimpleNamespace(text="已打开自动扣球")],
            [],
            [SimpleNamespace(text="已关闭自动扣球")],
        ]
    )

    async def hold(key, duration):
        sent.append(key)

    async def texts(region, fresh=False):
        return next(polls, [])

    game = SimpleNamespace(
        checkpoint=AsyncMock(),
        texts=texts,
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold, key_down=AsyncMock(), key_up=AsyncMock())),
    )
    assert await task._ensure_auto_spike_off(game) is True
    assert sent == ["r", "r"]


@pytest.mark.parametrize("move_during_receive", [True, False])
async def test_move_release_pass_groups_and_spike_preemption(monkeypatch, move_during_receive):
    now = 0.0
    sent = []

    async def sleep(seconds):
        nonlocal now
        now += seconds

    async def hold(key, duration):
        sent.append((key, round(now, 3), duration))
        await sleep(duration)

    class FakeSampler:
        mean_latency_ms = 10.0

        async def sample(self):
            if now >= 7.10:
                return vision.RallyHudState(False, False, False, False, False, False, None)
            if 6.00 <= now < 6.60:
                return vision.RallyHudState(True, False, True, True, False, False, None)
            return vision.RallyHudState(True, False, True, False, False, False, None)

    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=sleep))
    game = SimpleNamespace(
        checkpoint=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold, key_down=AsyncMock(), key_up=AsyncMock())),
    )
    held = set()

    async def down(key):
        assert not held
        held.add(key)
        sent.append((key + "_down", now, 0))

    async def up(key):
        held.remove(key)
        sent.append((key + "_up", now, 0))

    async def exclusive_hit(key, duration):
        assert not held or key == "j"
        await hold(key, duration)

    game.browser.input = SimpleNamespace(hold=exclusive_hit, key_down=down, key_up=up)
    inputs = task.RallyInputs(
        auto_spike_checked=True, auto_spike_off=True, move_during_receive=move_during_receive
    )
    await task.play_rally(game, True, inputs, sampler=FakeSampler())
    assert not held
    if move_during_receive:
        assert [key for key, _, _ in sent][:10] == [
            "j", "j", "j", "a_down", "j", "a_up", "j", "j", "j", "d_down",
        ]
        assert task.MOVE_HOLD <= sent[5][1] - sent[3][1] < task.MOVE_HOLD + .1
        assert sent[6][1] == pytest.approx(sent[5][1], abs=0.001)
    else:
        assert all(key in {"j", "k", "Space"} for key, _, _ in sent)
    passes = [(key, t) for key, t, _ in sent if key in {"j", "k"}]
    assert [key for key, _ in passes[:4]] == ["j", "j", "j", "j"]
    assert passes[1][1] - passes[0][1] == pytest.approx(task.RECEIVE_INTERVAL)
    assert [key for key, t, _ in sent if 6 <= t < 6.6 and not key.endswith("_up")] == ["Space"]


@pytest.mark.parametrize("delay", [.1, 25])
async def test_weekly_advances_rankings_promotion_and_bracket_before_lineup(monkeypatch, delay):
    scene = "rankings"
    clicks = []
    clock = [100.]
    monkeypatch.setattr(task, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    controls = {
        "rankings": {"继续比赛", "小组赛排名"},
        "promotion": {"晋级冠军赛"},
        "bracket": {"冠军赛", "获得冠军", "开始比赛"},
        "lineup": {"四分之一决赛", "开始比赛"},
    }

    async def find(query, *args, **kwargs):
        choices = [query] if isinstance(query, str) else query
        text = next((label for label in choices if label in controls[scene]), None)
        return SimpleNamespace(text=text, x=0.5, y=0.9) if text else None

    async def tap(*point, **kwargs):
        nonlocal scene
        clock[0] += delay
        clicks.append(scene)
        scene = {"rankings": "promotion", "promotion": "bracket", "bracket": "lineup"}[scene]

    monkeypatch.setattr(task, "markers", lambda _, kind: (
        [(0.5, 0.9)] if kind == "wc_start" and scene in {"bracket", "lineup"} else []
    ))
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        markers=AsyncMock(return_value=[]), find=find, wait_text=find, tap=tap,
        capture_evidence=AsyncMock(), ctx=SimpleNamespace(log=Mock()),
    )
    assert await task.wait_for_play(game, weekly=True, after_result=True) == "lineup"
    assert clicks == ["rankings", "promotion", "bracket"]


async def test_return_from_weekly_placement_banner_checks_rewards_before_tapping(monkeypatch):
    monkeypatch.setattr(task, "leave_settlement", AsyncMock())
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    banner = SimpleNamespace(text="获得亚军", x=.45, y=.38)
    game = SimpleNamespace(
        find=AsyncMock(side_effect=[banner, True, None, banner, None, banner, None]),
        current=SimpleNamespace(stale=False, video_frames=1),
        tap=AsyncMock(), ensure_map=AsyncMock(),
    )
    await task.return_from_match(game, "weekly_finished")
    await task.return_from_match(game, "weekly_finished")
    game.tap.assert_awaited_once_with(.45, .38, settle=.8)
    assert game.ensure_map.await_count == 2


async def test_weekly_full_continues_after_group_receipt_until_league_finishes(monkeypatch):
    from cloud_nte.planning.routine import RoutineConfig

    for name in ("volleyball_open", "enter_court", "open_week_schedule", "park_pointer"):
        monkeypatch.setattr(task, name, AsyncMock())
    monkeypatch.setattr(task, "markers", lambda *_: [])
    monkeypatch.setattr(task, "start_weekly", AsyncMock())
    wait = AsyncMock(side_effect=["lineup", "lineup", "finished"])
    monkeypatch.setattr(task, "wait_for_play", wait)
    monkeypatch.setattr(task, "match_result", AsyncMock(side_effect=[
        (object(), (0.05, 0.8), 0), (object(), (0.05, 0.7), 1),
    ]))
    monkeypatch.setattr(task, "settlement_outcome", AsyncMock(side_effect=[
        (0, "7-0", True), (0, "5-7", False),
    ]))
    game = SimpleNamespace(
        tap=AsyncMock(), capture_evidence=AsyncMock(return_value="evidence.png"),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=None)),
        find=AsyncMock(side_effect=[
            None, None, None, None, None, None, SimpleNamespace(text="小组赛排名"),
            SimpleNamespace(text="冠军赛"), SimpleNamespace(text="本周赛程已结束"),
        ]),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ctx=SimpleNamespace(log=Mock(), emit=Mock()),
    )
    diagnostics = {"results": []}
    config = RoutineConfig(volleyball={"mode": "weekly", "repeat_receive_pass": True})
    result = await task.volleyball(game, config, weekly_diagnostics=diagnostics)
    assert result.details["stop_reason"] == "weekly_finished"
    assert result.details["matches"] == 2
    assert [r["score"] for r in diagnostics["results"]] == ["7-0", "5-7"]
    assert [r["stage"] for r in diagnostics["results"]] == ["小组赛排名", "冠军赛"]
    assert diagnostics["finished_evidence"] == "evidence.png"
    assert [call.args for call in game.tap.await_args_list] == [(0.05, 0.8), (0.05, 0.7)]


@pytest.mark.parametrize("title,outcome", [
    ("获得冠军", "champion"), ("获得亚军", "runner_up"), ("止步四强", "top_four"),
    ("止步八强", "top_eight"), ("止步小组赛", "group_exit"),
])
@pytest.mark.parametrize("rewards_visible", [True, False])
async def test_weekly_placement_requires_reward_panel(rewards_visible, title, outcome):
    game = SimpleNamespace(find=AsyncMock(side_effect=[
        None, SimpleNamespace(text=title),
        SimpleNamespace(text="世界积分") if rewards_visible else None,
    ]))
    assert await task.weekly_completion(game) == (outcome if rewards_visible else None)


@pytest.mark.parametrize("label,outcome", [
    ("获得冠军", "champion"), ("止步小组赛", "group_exit"), ("本周联赛已结束", "finished"),
])
async def test_finished_week_ends_at_hub_before_travel_or_talent(monkeypatch, label, outcome):
    for name in ("volleyball_open", "enter_court", "upgrade_weekly_talents", "start_weekly"):
        monkeypatch.setattr(task, name, AsyncMock())
    game = SimpleNamespace(
        ctx=SimpleNamespace(account_state={}), browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        find=AsyncMock(return_value=SimpleNamespace(text=label)), capture_evidence=AsyncMock(return_value="hub.png"),
    )
    config = RoutineConfig(volleyball={"mode": "weekly", "upgrade_talent": True})
    assert config.volleyball.weekly_matches is None and config.volleyball.repeat_receive_pass
    result = await task.volleyball(game, config)
    assert result.verified and result.details["matches"] == 0
    assert result.details["stop_reason"] == "weekly_finished" and result.details["completion"] == outcome
    assert result.details["already_finished"] and result.details["evidence"] == "hub.png"
    task.volleyball_open.assert_awaited_once()
    task.enter_court.assert_not_awaited()
    task.upgrade_weekly_talents.assert_not_awaited()
    task.start_weekly.assert_not_awaited()


@pytest.mark.parametrize("cap", [None, 2])
async def test_weekly_group_exit_finishes_with_default_team_even_at_match_cap(monkeypatch, cap):
    for name in ("volleyball_open", "enter_court", "open_week_schedule", "start_weekly", "park_pointer"):
        monkeypatch.setattr(task, name, AsyncMock())
    monkeypatch.setattr(task, "wait_for_play", AsyncMock(side_effect=["lineup", "lineup"]))
    monkeypatch.setattr(task, "match_result", AsyncMock(side_effect=[(object(), (.1, .8)), (object(), None)]))
    monkeypatch.setattr(task, "weekly_completion", AsyncMock(return_value="group_exit"))
    game = SimpleNamespace(
        ctx=SimpleNamespace(log=Mock(), emit=Mock(), account_state={}),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        find=AsyncMock(return_value=None), capture_evidence=AsyncMock(return_value="placing.png"), tap=AsyncMock(),
    )
    result = await task.volleyball(game, RoutineConfig(volleyball={"mode": "weekly", "weekly_matches": cap}))
    assert result.details["matches"] == 2 and result.details["stop_reason"] == "weekly_finished"
    assert result.details["completion"] == "group_exit"
    assert [c.args[1] for c in task.start_weekly.await_args_list] == [task.DEFAULT_PLAYERS] * 2
    game.tap.assert_awaited_once_with(.1, .8)


async def test_upgrade_weekly_talents_skips_immediately_when_bread_is_zero(monkeypatch):
    from cloud_nte.game.modules.volleyball import talent

    tab = AsyncMock()
    monkeypatch.setattr(talent, "open_talent_tab", tab)
    clicked = []
    pressed = []

    async def find(label, region, fresh=False):
        return SimpleNamespace(text=label, x=0.92, y=0.84) if label == "球员档案" else None

    async def click_text(label, region, **kwargs):
        clicked.append(label)

    async def press(key):
        pressed.append(key)

    async def texts(region, fresh=False):
        return [SimpleNamespace(text="0", x=0.88, y=0.05)]

    game = SimpleNamespace(
        ctx=SimpleNamespace(log=Mock()),
        find=find,
        click_text=click_text,
        wait_text=AsyncMock(),
        texts=texts,
        press=press,
    )
    result = await talent.upgrade_weekly_talents(game, ["a" * 20, "b" * 20])
    assert result == {"skipped": "no_bread", "bread": 0, "upgraded": 0}
    assert clicked == ["球员档案"]
    assert pressed == ["Escape"]
    tab.assert_awaited_once_with(game)


def test_pick_next_talent_stat_skips_max_and_respects_priority():
    from cloud_nte.game.modules.volleyball import talent

    hits = [
        SimpleNamespace(text="发球", x=0.50, y=0.39),
        SimpleNamespace(text="Max", x=0.80, y=0.39),
        SimpleNamespace(text="扣球", x=0.50, y=0.46),
        SimpleNamespace(text="Max", x=0.80, y=0.46),
        SimpleNamespace(text="传球", x=0.50, y=0.53),
        SimpleNamespace(text="Max", x=0.80, y=0.53),
        SimpleNamespace(text="接球", x=0.50, y=0.60),
        SimpleNamespace(text="Max", x=0.80, y=0.60),
        SimpleNamespace(text="拦网", x=0.50, y=0.67),
        SimpleNamespace(text="救球", x=0.50, y=0.74),
    ]
    picked = talent.pick_next_talent_stat(hits)
    assert picked is not None and picked.text == "救球"


async def test_volleyball_config_upgrade_talent_default_and_weekly_hook(monkeypatch):
    from cloud_nte.planning.routine import VolleyballConfig

    assert VolleyballConfig().upgrade_talent is False
    called = []

    async def fake_upgrade(game, players):
        called.append(list(players))
        return {"skipped": "no_bread", "upgraded": 0}

    monkeypatch.setattr(task, "upgrade_weekly_talents", fake_upgrade)
    for name in ("volleyball_open", "enter_court", "open_week_schedule"):
        monkeypatch.setattr(task, name, AsyncMock())
    monkeypatch.setattr(task, "wait_for_play", AsyncMock(return_value="finished"))
    game = SimpleNamespace(
        ctx=SimpleNamespace(log=Mock(), emit=Mock(), account_state={}),
        find=AsyncMock(return_value=None), capture_evidence=AsyncMock(),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    players = ["a" * 20, "b" * 20]
    cfg = RoutineConfig(
        volleyball={"mode": "weekly", "upgrade_talent": True, "override_players": players}
    )
    await task.volleyball(game, cfg)
    assert called == [players]


async def test_confirmed_ball_view_leaves_z_untouched(monkeypatch):
    monkeypatch.setattr(task, "court_camera", lambda _: "排球视角")
    hit = AsyncMock()
    monkeypatch.setattr(task, "hit_key", hit)
    game = SimpleNamespace(browser=SimpleNamespace())
    await task.ensure_ball_camera(game, object())
    assert game.browser.volleyball_ball_camera
    hit.assert_not_awaited()


async def test_camera_stops_at_ball_after_intermediate_far_view(monkeypatch):
    monkeypatch.setattr(task, "court_camera", lambda _: "主控视角")
    hit = AsyncMock()
    monkeypatch.setattr(task, "hit_key", hit)
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(
        browser=SimpleNamespace(),
        ctx=SimpleNamespace(log=Mock()),
        wait_text=AsyncMock(),
        texts=AsyncMock(
            side_effect=[
                [SimpleNamespace(text="已切换到主控固定远视角")],
                [SimpleNamespace(text="已切换到排球视角")],
            ]
        ),
    )
    await task.ensure_ball_camera(game, object())
    assert [call.args[1] for call in hit.await_args_list] == ["z", "z"]
    assert game.browser.volleyball_ball_camera


async def test_camera_confirms_landmarks_after_missed_toast(monkeypatch):
    monkeypatch.setattr(task, "court_camera", Mock(side_effect=["主控视角", "排球视角"]))
    hit = AsyncMock()
    monkeypatch.setattr(task, "hit_key", hit)
    monkeypatch.setattr(task, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(
        browser=SimpleNamespace(),
        ctx=SimpleNamespace(log=Mock()),
        wait_text=AsyncMock(),
        texts=AsyncMock(return_value=[]),
        frame=AsyncMock(return_value=SimpleNamespace(pixels=object())),
    )
    await task.ensure_ball_camera(game, object())
    hit.assert_awaited_once()
    assert game.browser.volleyball_ball_camera


async def test_open_talent_tab_confirms_selected_fill():
    import numpy as np

    from cloud_nte.game.modules.volleyball import talent

    before = np.zeros((540, 960, 3), np.uint8)
    after = before.copy()
    after[113:136, 716:850] = 215
    game = SimpleNamespace(
        wait_text=AsyncMock(return_value=SimpleNamespace(x=0.817, y=0.23)),
        tap=AsyncMock(),
        frame=AsyncMock(
            side_effect=[SimpleNamespace(pixels=before), SimpleNamespace(pixels=after)]
        ),
    )
    await talent.open_talent_tab(game)
    game.tap.assert_awaited_once_with(0.817, 0.23, settle=0.35)


@pytest.mark.parametrize("after", ["0", "1"])
async def test_talent_upgrade_counts_confirmed_cost_once(monkeypatch, after):
    from cloud_nte.game.modules.volleyball import talent

    monkeypatch.setattr(talent, "select_talent_row", AsyncMock())
    monkeypatch.setattr(talent, "open_talent_tab", AsyncMock())
    monkeypatch.setattr(talent, "selected_portraits", lambda *_: {})
    monkeypatch.setattr(talent, "roster_path", lambda *args: None)
    monkeypatch.setattr(talent, "_find_player_with_scroll", AsyncMock(return_value=(0.93, 0.2)))
    monkeypatch.setattr(talent, "asyncio", SimpleNamespace(sleep=AsyncMock()))

    modal_counts = iter(["1", after, after, after, after])

    async def texts(region, **kwargs):
        if region == talent.MODAL_STATS_ROI:
            return [
                SimpleNamespace(text=stat, x=0.62, y=0.38 + i * 0.05)
                for i, stat in enumerate(talent.TALENT_PRIORITY)
            ]
        return [SimpleNamespace(text="1" if region == talent.ARCHIVE_BREAD_ROI else next(modal_counts), x=0.82)]

    game = SimpleNamespace(
        ctx=SimpleNamespace(log=Mock(), expected_uid="test"),
        browser=SimpleNamespace(profile=None),
        texts=texts,
        tap=AsyncMock(),
        find=AsyncMock(return_value=True),
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        press=AsyncMock(),
    )
    if after == "0":
        result = await talent.upgrade_weekly_talents(game, ["lead", "partner"])
        assert result["upgraded"] == 1 and result["bread_remaining"] == 0
        assert result["changes"][0]["talent"] == "扣球"
    else:
        with pytest.raises(TaskError, match="未确认余额"):
            await talent.upgrade_weekly_talents(game, ["lead", "partner"])
    assert [call.args[0] for call in game.click_text.await_args_list].count("确认提升") == 1


@pytest.mark.parametrize("height", [720, 1080])
def test_talent_row_requires_its_own_selected_radio(height):
    import numpy as np

    from cloud_nte.game.modules.volleyball.talent import talent_row_selected

    width = height * 16 // 9
    frame = np.full((height, width, 3), 48, np.uint8)
    cv2.circle(frame, (round(width * .502), round(height * .62)), round(height * .008),
               (121, 58, 228), -1)
    assert talent_row_selected(frame, .62)
    assert not talent_row_selected(frame, .55)


@pytest.mark.parametrize("still_home", [True, False])
async def test_archive_only_retries_icon_on_confirmed_lobby(still_home):
    from cloud_nte.game.modules.volleyball import talent

    button = SimpleNamespace(x=.93, y=.884)
    game = SimpleNamespace(ctx=Mock(), click_text=AsyncMock(), tap=AsyncMock(),
                           find=AsyncMock(side_effect=[button, None, still_home, button]),
                           wait_text=AsyncMock(side_effect=[TaskError("game_page_not_recognized", "timeout"), True]))
    if still_home:
        await talent.open_archive(game)
        game.tap.assert_awaited_once_with(.93, pytest.approx(.824), settle=1)
        assert game.wait_text.await_args.args[0] == "球员才能"
    else:
        with pytest.raises(TaskError):
            await talent.open_archive(game)
        game.tap.assert_not_awaited()


def test_saved_canhong_picker_uses_archive_pose():
    import hashlib

    import numpy as np

    from cloud_nte.game.modules.volleyball import roster, talent

    encoded = roster.default_portraits()["canhong"]
    key = hashlib.sha256(encoded.encode()).hexdigest()[:20]
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    core = talent.canhong_template("archive")[7:33, 7:33]
    frame[420:468, 1790:1838] = cv2.resize(core, (48, 48), interpolation=cv2.INTER_AREA)
    assert talent.locate_archive_player(frame, {key: encoded}, key) == pytest.approx((1814 / 1920, 444 / 1080))
    assert talent.locate_archive_player(frame, {key: roster.default_portraits()["zero"]}, key) is None
