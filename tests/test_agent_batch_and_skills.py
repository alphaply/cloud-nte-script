"""No screenshots, clients or live accounts: real registry and arbiter, synthetic video."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from cloud_nte.game.agent.calibration import CameraCalibration, angle_to_deltas
from cloud_nte.game.agent.model import AgentError
from cloud_nte.game.agent.perception import DIALOGUE_BODY, DIALOGUE_OPTIONS, Observer, WatchdogTrip
from cloud_nte.game.agent.providers import Decision
from cloud_nte.game.agent.tools import build_registry
from cloud_nte.game.agent.tools.registry import Hud, ToolContext
from cloud_nte.game.combat import automatic_combat
from cloud_nte.game.common.account_guard import NOTICE_REGION
from cloud_nte.game.common.results import complete
from cloud_nte.game.inspection.demo_recorder import DemoRecorder
from cloud_nte.game.inspection.presets import save_preset
from cloud_nte.game.modules.daily import daily
from cloud_nte.runtime.browser import TaskError
from tests.test_agent_session import fake_game, fake_provider, hit, launch, pending


async def context(scene="world", *, line="", data_dir=None):
    game, ctl = fake_game()
    game.ctx = SimpleNamespace(combat_party=None, remote_catalog=None, cancel_requested=None)
    ctl.data_dir = data_dir
    observer = Observer(game)
    hud = Hud(scene, await observer.read(), line=line)
    ctx = ToolContext(
        game, ctl, hud, read_frame=observer.read, ask=AsyncMock(return_value=(True, ""))
    )
    ctx.verify = AsyncMock(side_effect=lambda: ctx.hud)
    return ctx


KEY = dict(tool="press_key", args=dict(key="q"))
TURN = dict(tool="turn_camera_angle", args=dict(yaw_deg=10))


async def batch(ctx, *steps, mode="auto_play", stop=True):
    return await build_registry().execute(
        "run_action_batch", dict(actions=list(steps), stop_on_scene_change=stop), ctx, mode
    )


async def test_calibrated_angle_smooth_exact_totals_and_bad_file_defaults(tmp_path):
    assert CameraCalibration.load(tmp_path) == CameraCalibration(12.75, 5)
    cal = CameraCalibration(7.5, 4)
    cal.save(tmp_path)
    assert CameraCalibration.load(tmp_path) == cal
    ctx = await context(data_dir=tmp_path)
    result = await build_registry().execute(
        "turn_camera_angle", dict(yaw_deg=-75, pitch_deg=35), ctx, "copilot"
    )
    deltas = angle_to_deltas(-75, 35, cal, max_step_px=24)
    assert ctx.game.browser.input.move_relative.await_args_list == [call(*step) for step in deltas]
    assert all(max(abs(x), abs(y)) <= 24 for x, y in deltas)
    assert [sum(axis) for axis in zip(*deltas)] == [-562, 140]
    assert result.data == dict(dx=-562, dy=140, segments=24)
    assert not ctx.ask.await_count
    for bad in ["broken", '{"px_per_deg_pitch":1e999}', '{"px_per_deg_yaw":-1}']:
        (tmp_path / "agent_calibration.json").write_text(bad)
        assert CameraCalibration.load(tmp_path) == CameraCalibration()
    with pytest.raises(AgentError):
        await build_registry().execute("turn_camera_angle", dict(yaw_deg=181), ctx, "auto_play")


async def test_batch_reuses_registry_for_every_step_no_blanket_approval():
    ctx = await context()
    result = await batch(ctx, KEY, TURN, mode="step")
    assert result.ok and result.mutated
    assert result.data["executed_count"] == result.data["total_count"] == 2
    assert not result.data["stopped_reason"]
    assert [s["tool"] for s in result.data["steps"]] == [KEY["tool"], TURN["tool"]]
    assert [c.args[1] for c in ctx.ask.await_args_list] == [KEY["tool"], TURN["tool"]]
    assert ctx.verify.await_count == 2 and ctx.hud.frame.video_frames == 3
    ctx.game.browser.input.hold.assert_awaited_once_with("q", 0.08)
    deltas = angle_to_deltas(10, 0, CameraCalibration(), max_step_px=24)
    assert ctx.game.browser.input.move_relative.await_args_list == [call(*step) for step in deltas]
    ctx.game.browser.input.release.assert_awaited()


@pytest.mark.parametrize(
    "event", ["delta", "dialogue", "combat", "risk", "steer", "cancel", "account", "cloud"]
)
async def test_batch_trips_immediately_after_first_step(event):
    ctx = await context()
    game = ctx.game

    async def transition(*args):
        if event == "delta":
            game.color = 30
        elif event == "steer":
            ctx.control.steer_queue.put_nowait("先停")
        elif event == "cancel":
            game.ctx.cancel_requested = lambda: True
        elif event == "cloud":
            game.browser.page.locator.return_value.count.return_value = 1
        elif event == "account":
            game.texts.side_effect = lambda roi: (
                [hit("账号已在其他设备登录，此客户端被强制下线")] if roi == NOTICE_REGION else []
            )
        elif event == "dialogue":
            game.markers.return_value = [hit("skip")]
            game.texts.side_effect = lambda roi: (
                [hit("普通对白")] if roi in (DIALOGUE_BODY, (0.42, 0.70, 0.16, 0.10)) else []
            )
        else:
            game.texts.return_value = [hit("剩余敌人数" if event == "combat" else "确认购买")]

    game.browser.input.hold.side_effect = transition
    result = await batch(ctx, KEY, TURN, KEY, stop=False)
    assert not result.ok and result.mutated
    assert result.data["executed_count"] == 1 and result.data["total_count"] == 3
    assert result.data["stopped_reason"]
    game.browser.input.move_relative.assert_not_awaited()
    game.browser.input.release.assert_awaited()
    if event in ("cloud", "account"):
        assert ctx.fatal_error.code in {"provider_notice", "account_in_use"}
    if event == "steer":
        assert ctx.control.steer_queue.get_nowait() == "先停"


async def test_long_movement_interrupts_on_new_frame_without_holding_for_full_duration():
    ctx = await context()
    ctx.game.color = 0
    with pytest.raises(WatchdogTrip, match="突变|变黑"):
        await asyncio.wait_for(
            build_registry().execute(
                "move_direction", dict(direction="w", duration_ms=3000), ctx, "auto_play"
            ),
            timeout=1.5,
        )
    ctx.game.browser.input.key_down.assert_awaited_once_with("w")
    ctx.game.browser.input.release.assert_awaited()


@pytest.mark.parametrize(
    "bad",
    [
        "run_action_batch",
        "type_text",
        "run_daily_module",
        "run_auto_combat",
        "advance_dialogue",
        "replay_recorded_skill",
    ],
)
async def test_nested_confirm_and_skill_are_rejected_before_any_input(bad):
    ctx = await context()
    with pytest.raises(AgentError):
        await batch(ctx, KEY, dict(tool=bad, args={}))
    assert not ctx.game.browser.input.mock_calls
    ctx.ask.assert_not_awaited()


async def test_suggestion_batch_never_dispatches_or_releases_input():
    ctx = await context()
    result = await batch(ctx, KEY, TURN, mode="suggest")
    assert result.data == {"suggestion": True}
    assert not ctx.game.browser.input.mock_calls
    ctx.ask.assert_not_awaited()


async def test_batch_preflight_rejects_late_bad_arguments_and_sensitive_preview():
    ctx = await context()
    bad = dict(tool="move_direction", args=dict(direction="w", duration_ms=9999))
    assert (await batch(ctx, KEY, bad)).data["executed_count"] == 0
    ctx.game.texts.return_value = [hit("领取奖励")]
    target = dict(tool="click_point", args=dict(x=0.3, y=0.4))
    result = await batch(ctx, KEY, target)
    assert result.data["executed_count"] == 0 and "确认" in result.data["stopped_reason"]
    ctx.game.browser.input.hold.assert_not_awaited()
    ctx.game.browser.page.mouse.down.assert_not_awaited()
    ctx.ask.assert_not_awaited()


async def test_batch_rechecks_dynamic_sensitivity_and_denial_before_next_input():
    ctx = await context()

    def become_risky(*args):
        ctx.game.texts.side_effect = lambda roi: [hit("确认")] if roi[2] == 0.24 else []

    ctx.game.browser.input.hold.side_effect = become_risky
    result = await batch(ctx, KEY, dict(tool="click_point", args=dict(x=0.3, y=0.4)), TURN)
    assert not result.ok and not result.data["steps"][-1]["ok"]
    ctx.ask.assert_not_awaited()
    ctx.game.browser.page.mouse.down.assert_not_awaited()
    ctx.game.browser.input.move_relative.assert_not_awaited()
    ctx = await context()
    ctx.ask.side_effect = [(True, ""), (False, "停止")]
    result = await batch(ctx, KEY, TURN, KEY, mode="step")
    assert not result.ok and "拒绝" in result.summary and result.data["executed_count"] == 1
    ctx.game.browser.input.hold.assert_awaited_once()
    ctx = await context()
    ctx.hud.frame.captured_at -= 12
    result = await batch(ctx, KEY, TURN)
    assert result.ok and result.data["executed_count"] == 2
    ctx.game.browser.input.move_relative.assert_awaited()


async def test_interrupted_hold_is_not_reported_as_approved_but_unsent():
    ctx = await context()

    def steer(key):
        ctx.control.steer_queue.put_nowait("停下")

    ctx.game.browser.input.key_down.side_effect = steer
    move = dict(tool="move_direction", args=dict(direction="w", duration_ms=1500))
    result = await asyncio.wait_for(batch(ctx, move, KEY), 1)
    assert not result.ok and result.mutated
    assert result.data["executed_count"] == 0 and result.data["steps"][0]["mutated"]
    assert "禁止重放" in result.summary
    ctx.game.browser.input.release.assert_awaited()
    ctx.game.browser.input.hold.assert_not_awaited()


async def test_emergency_cancels_batch_and_keeps_partial_receipts():
    game, ctl = fake_game()
    move = dict(tool="move_direction", args=dict(direction="w", duration_ms=3000))
    started = asyncio.Event()
    game.browser.input.key_down.side_effect = lambda _: started.set()
    provider = fake_provider(
        Decision(tool_name="run_action_batch", tool_args=dict(actions=[KEY, move, TURN]))
    )
    task = await launch(game, ctl, provider, mode="auto_play")
    await asyncio.wait_for(started.wait(), 1)
    await ctl.dispatch(dict(type="emergency"))
    assert task.cancelled() and ctl.paused_agent
    partial = next(m for m in ctl.agent_session.messages if m["kind"] == "interrupted")[
        "tool_result"
    ]
    assert partial["data"]["executed_count"] == 1 and partial["data"]["steps"][1]["mutated"]
    assert not partial["ok"] and "禁止重放" in partial["summary"]
    game.browser.input.move_relative.assert_not_awaited()
    game.browser.input.release.assert_awaited()


async def test_batch_interrupts_pending_approval_on_steering():
    game, ctl = fake_game()
    provider = fake_provider(
        Decision(tool_name="run_action_batch", tool_args=dict(actions=[KEY, TURN])),
        Decision("收到"),
    )
    task = await launch(game, ctl, provider, mode="step")
    await pending(ctl)
    await ctl.dispatch(dict(type="agent_steer", text="暂停"))
    assert "回复" in await asyncio.wait_for(task, 1)
    assert not ctl.approval and not ctl.approval_id
    assert '"executed_count": 0' in provider.decide.await_args.kwargs["prompt"]
    game.browser.input.hold.assert_not_awaited()
    game.browser.input.release.assert_awaited()


async def test_batch_preserves_sanitized_failure_receipt_on_browser_error():
    ctx = await context()
    ctx.game.browser.input.hold.side_effect = RuntimeError("private-page-data")
    result = await batch(ctx, KEY, TURN)
    assert not result.ok and "private-page-data" not in str(result)
    assert result.data["executed_count"] == 0 and not result.data["steps"][0]["ok"]
    assert ctx.fatal_error.code == "agent_batch_interrupted"
    ctx.game.browser.input.release.assert_awaited()
    ctx.game.browser.input.move_relative.assert_not_awaited()


async def test_session_batch_receipt_and_steering_reach_next_decision():
    game, ctl = fake_game()

    async def steer(*args):
        await ctl.dispatch(dict(type="agent_steer", text="改往东走"))

    game.browser.input.hold.side_effect = steer
    provider = fake_provider(
        Decision(tool_name="run_action_batch", tool_args=dict(actions=[KEY, TURN])),
        Decision("收到"),
    )
    task = await launch(game, ctl, provider, mode="auto_play")
    assert "回复" in await task
    prompt = provider.decide.await_args.kwargs["prompt"]
    assert '"executed_count": 1' in prompt and "改往东走" in prompt
    game.browser.input.move_relative.assert_not_awaited()


@pytest.mark.parametrize(
    "slot,cached,prepare", [(None, True, False), (None, False, False), (2, True, True)]
)
async def test_combat_handoff_to_local_loop_with_v2_catalog(
    tmp_path, monkeypatch, slot, cached, prepare
):
    ctx = await context("combat", data_dir=tmp_path)
    if cached:
        ctx.game.ctx.combat_party = ("角色",)
    prep = AsyncMock()

    async def fight(game, config, **kwargs):
        assert config.mode == "automatic" and config.timeout_seconds == 120
        assert game.ctx.remote_catalog == tmp_path / "remote-catalog"
        assert kwargs == dict(evidence_prefix="agent_combat", strict_party_read=False)
        return dict(
            elapsed_seconds=7.4,
            attack_clicks=35,
            performance={"hud_hz": 10.0},
            profiles=dict(sources={1: "v2", 2: "generic"}, resolved_profiles=["private-name"]),
        )

    monkeypatch.setattr(automatic_combat, "prepare", prep)
    monkeypatch.setattr(automatic_combat, "fight", AsyncMock(side_effect=fight))
    result = await build_registry().execute(
        "run_auto_combat", dict(team_slot=slot), ctx, "auto_play"
    )
    assert prep.await_count == int(prepare)
    if prepare:
        assert prep.await_args.kwargs["team_slot"] == slot
    assert result.data["hud_hz"] == 10 and result.data["attack_clicks"] == 35
    assert result.data["profiles"] == dict(sources={1: "v2", 2: "generic"})
    assert ctx.game.ctx.remote_catalog is None
    ctx.game.browser.input.release.assert_awaited()


async def test_combat_timeout_returns_redacted_battle_report_without_retry(monkeypatch):
    ctx = await context("combat")
    ctx.game.ctx.combat_party = ("角色",)
    error = TaskError(
        "combat_timeout",
        "timeout",
        details={
            "combat": dict(
                attack_clicks=12,
                elapsed_seconds=120.2,
                hud_artifact="private-path",
                hud={"name": "private"},
            )
        },
    )
    fight = AsyncMock(side_effect=error)
    monkeypatch.setattr(automatic_combat, "fight", fight)
    result = await build_registry().execute("run_auto_combat", {}, ctx, "auto_play")
    assert not result.ok and result.mutated and result.data["attack_clicks"] == 12
    assert result.data["stopped_reason"] == "combat_timeout" and "private" not in str(result)
    fight.assert_awaited_once()
    ctx.game.browser.input.release.assert_awaited()


async def test_combat_does_not_swallow_cancel_or_strict_party_errors(monkeypatch):
    ctx = await context("combat")
    monkeypatch.setattr(
        automatic_combat,
        "prepare",
        AsyncMock(side_effect=TaskError("party_open_failed", "not ready")),
    )
    started = asyncio.Event()

    async def fight(*args, **kwargs):
        started.set()
        await asyncio.sleep(20)

    monkeypatch.setattr(automatic_combat, "fight", fight)
    registry = build_registry()
    with pytest.raises(TaskError):
        await registry.execute("run_auto_combat", {"strict_party_read": True}, ctx, "auto_play")
    assert not started.is_set()
    task = asyncio.create_task(registry.execute("run_auto_combat", {}, ctx, "auto_play"))
    await asyncio.wait_for(started.wait(), 1)
    ctx.game.ctx.cancel_requested = lambda: True
    with pytest.raises(WatchdogTrip):
        await asyncio.wait_for(task, 1)
    assert ctx.game.browser.input.release.await_count >= 2


@pytest.mark.parametrize("event", ["choice", "risk", "exit", "same"])
async def test_dialogue_only_clicks_body_and_stops_on_first_boundary(event):
    ctx = await context("dialogue", line="向导\n你好")
    game = ctx.game
    game.tap = AsyncMock()
    game.markers.return_value = [] if event == "exit" else [hit("skip")]
    labels = {
        (0.42, 0.70, 0.16, 0.10): [hit("向导")],
        DIALOGUE_BODY: [hit("你好" if event == "same" else "下一句")],
    }
    if event == "choice":
        labels[DIALOGUE_OPTIONS] = [hit("接受任务")]
    elif event == "risk":
        labels[DIALOGUE_BODY] = [hit("确认消耗")]
    game.texts.side_effect = lambda roi: labels.get(roi, [])
    result = await build_registry().execute("advance_dialogue", {}, ctx, "copilot")
    assert result.data["executed_count"] == 1 and result.data["stopped_reason"]
    game.tap.assert_awaited_once_with(0.50, 0.84, settle=0.65)
    ctx.ask.assert_not_awaited()


async def test_yolo_daily_runs_once_without_waiting_for_an_approval(monkeypatch):
    game, ctl = fake_game()
    action = AsyncMock(return_value=complete("已检查邮件"))
    monkeypatch.setattr(daily, "mail", action)
    ctl.wait_for_approval = AsyncMock(side_effect=AssertionError("不应弹出审批"))
    call = Decision(tool_name="run_daily_module", tool_args=dict(module="mail"))
    provider = fake_provider(call, call)
    reason = await (await launch(game, ctl, provider, mode="auto_play", goal="收邮件"))
    assert "禁止自动重放" in reason and provider.decide.await_count == 1
    action.assert_awaited_once()
    ctl.wait_for_approval.assert_not_awaited()
    assert not any(m["kind"] == "approval_request" for m in ctl.agent_session.messages)


@pytest.mark.parametrize("approved", [True, False])
async def test_copilot_daily_requires_approval_and_ends_turn_without_replay(monkeypatch, approved):
    game, ctl = fake_game()
    action = AsyncMock(return_value=complete("已检查邮件", private="not-for-model"))
    monkeypatch.setattr(daily, "mail", action)
    call_mail = Decision(tool_name="run_daily_module", tool_args=dict(module="mail"))
    provider = fake_provider(call_mail, call_mail)
    task = await launch(game, ctl, provider, mode="copilot")
    approval = await pending(ctl)
    action.assert_not_awaited()
    await ctl.dispatch(dict(type="agent_approval", approved=approved, approval_id=approval))
    assert "禁止自动重放" in await task
    assert provider.decide.await_count == 1 and action.await_count == int(approved)
    receipt = ctl.agent_session.messages[-2]
    assert receipt["tool_level"] == "L2" and "not-for-model" not in str(receipt)
    if approved:
        assert receipt["tool_result"]["data"] == dict(
            module="mail", status="succeeded", verified=True
        )


@pytest.mark.parametrize("name", ["../secret", "..\\secret", "/tmp/demo", "a.b", "a/b", "a\x00"])
async def test_replay_refuses_paths_before_approval(tmp_path, name):
    ctx = await context(data_dir=tmp_path)
    with pytest.raises(AgentError):
        await build_registry().execute("replay_recorded_skill", dict(name=name), ctx, "auto_play")
    ctx.ask.assert_not_awaited()
    assert not ctx.game.browser.input.mock_calls


@pytest.mark.parametrize("source", ["export", "demos", "presets"])
async def test_replay_validated_data_only_and_releases(tmp_path, source):
    ctx = await context(data_dir=tmp_path)
    recorder = DemoRecorder(tmp_path, clock=lambda: 0.0)
    key = "KeyW" if source == "export" else "w"
    recorder.append(dict(type="key_down", key=key), stamp=0)
    recorder.append(dict(type="key_up", key=key), stamp=0.02)
    recorder.append(dict(type="move", dx=10, dy=-5), stamp=0.02)
    if source == "export":
        recorder.export("前进")
    elif source == "demos":
        (tmp_path / "demos").mkdir()
        (tmp_path / "demos/前进.json").write_text(json.dumps(recorder.sequence()))
    else:
        save_preset(tmp_path / "game-inspection", "前进", [recorder.sequence()])
    result = await build_registry().execute(
        "replay_recorded_skill", dict(name="前进"), ctx, "auto_play"
    )
    assert result.ok and result.data["executed_count"] == 2
    ctx.ask.assert_not_awaited()
    ctx.game.browser.input.hold.assert_awaited_once_with("w", 0.02)
    ctx.game.browser.input.move_relative.assert_awaited_once_with(10, -5)
    ctx.game.browser.input.release.assert_awaited()


async def test_replay_rejects_unbalanced_input_and_interrupts_chord_on_steer(tmp_path):
    ctx = await context(data_dir=tmp_path)
    (tmp_path / "demos").mkdir()
    path = tmp_path / "demos/a.json"
    steps = [dict(type="key_down", key="ShiftLeft", at_ms=0)]
    path.write_text(json.dumps(steps))
    registry = build_registry()
    result = await registry.execute("replay_recorded_skill", dict(name="a"), ctx, "auto_play")
    assert not result.ok and not ctx.ask.await_count
    steps.extend(
        [dict(type="key", key="KeyW", at_ms=1000), dict(type="key_up", key="ShiftLeft", at_ms=1200)]
    )
    path.write_text(json.dumps(steps))
    ctx.game.browser.input.key_down.side_effect = lambda _: ctx.control.steer_queue.put_nowait(
        "停下"
    )
    with pytest.raises(WatchdogTrip):
        await asyncio.wait_for(
            registry.execute("replay_recorded_skill", dict(name="a"), ctx, "auto_play"), 0.8
        )
    ctx.game.browser.input.key_down.assert_awaited_once_with("Shift")
    ctx.game.browser.input.release.assert_awaited()
    ctx.game.browser.input.hold.assert_not_awaited()


async def test_replay_rejects_symlinks_late_unsafe_actions_and_edits_after_approval(tmp_path):
    ctx = await context(data_dir=tmp_path)
    folder = tmp_path / "demos"
    folder.mkdir()
    path = folder / "a.json"
    valid = [dict(type="hold", key="w", seconds=0.1)]
    other = tmp_path / "outside.json"
    other.write_text(json.dumps(valid))
    path.symlink_to(other)

    async def run():
        return await build_registry().execute(
            "replay_recorded_skill", dict(name="a"), ctx, "copilot"
        )

    assert not (await run()).ok
    path.unlink()
    path.write_text(json.dumps([*valid, dict(type="key", key="Meta")]))
    assert not (await run()).ok
    ctx.ask.assert_not_awaited()
    path.write_text(json.dumps(valid))

    async def change(*args):
        path.write_text(json.dumps([dict(type="key", key="q")]))
        return True, ""

    ctx.ask = change
    with pytest.raises(AgentError, match="旧建议"):
        await run()
    assert not ctx.game.browser.input.mock_calls
