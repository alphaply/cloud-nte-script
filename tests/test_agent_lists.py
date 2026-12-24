"""Drive the same list and approval path as the live Agent without a model bill."""

import asyncio
import json
from unittest.mock import AsyncMock, call

import pytest

from cloud_nte.game.agent.model import AgentError, ChatRequest
from cloud_nte.game.agent.providers import Decision
from cloud_nte.game.agent.runtime import weekly_goal
from cloud_nte.game.agent.tools import build_registry
from cloud_nte.game.agent.tools.list_tools import WEEKLY_BUTTONS, WEEKLY_NAMES_AREA
from cloud_nte.game.agent.tools.vision_tools import scan_hud
from cloud_nte.game.common.visual import GUIDE_TITLE, TextHit
from tests.test_agent_session import direct, fake_game, fake_provider, hit, launch
from tests.test_agent_tools import context

CENTER = (0.20, 0.22, 0.60, 0.56)
GOAL = "打开周本，找到「审判官」，停在列表"


def label(text, x=0.517, y=0.231):
    return TextHit(text, 0.99, x, y, 0.12, 0.026)


def guide():
    game, ctl = fake_game()
    game.map_ready.return_value = False
    game.scroll = AsyncMock()
    game.drag = AsyncMock()
    game.find = AsyncMock(return_value=True)
    game.tap = AsyncMock()
    game.guide = AsyncMock()
    game.click_text = AsyncMock()
    game.labels = {
        CENTER: [label("本周可领取奖励次数：0/3")],
        GUIDE_TITLE: [hit("探索指南")],
        WEEKLY_NAMES_AREA: [label("墨菲克斯", 0.46, 0.36)],
        WEEKLY_BUTTONS: [label("前往", 0.91, 0.47)],
    }
    game.texts.side_effect = lambda region, **kw: game.labels.get(region, [])
    ctl.wait_for_approval = AsyncMock(return_value=False)
    return game, ctl


def show_target(game):
    game.labels[WEEKLY_NAMES_AREA] = [label("审判官", 0.46, 0.50)]


@pytest.mark.parametrize(
    "heading",
    [
        [label("本周可领取奖励次数：0/3")],
        [label("本周领取奖励次数"), label("2/3", 0.58)],
        [label("本周可"), label("领取奖励次数:", 0.54), label("1/3", 0.6)],
    ],
)
async def test_weekly_counter_does_not_ask_to_click_or_scroll(heading):
    game, ctl = guide()
    game.labels[CENTER] = heading
    provider = fake_provider(
        Decision("查看菜单", "click_point", dict(x=0.993, y=0.78)),
        Decision("向下滚动", "scroll", dict(direction="down")),
        Decision("查看结束"),
    )
    await direct(game, ctl, provider, "auto_play", steps=None)
    ctl.wait_for_approval.assert_not_awaited()
    game.browser.page.mouse.down.assert_awaited_once()
    game.scroll.assert_awaited_once_with(360, x=0.53, y=0.59, settle=0.42)
    assert provider.decide.await_count == 3


@pytest.mark.parametrize(
    "body",
    [
        [label("本周可领取奖励次数：2/3"), hit("确认购买")],
        [label("领取奖励")],
        [label("立即领取"), label("本周可领取奖励次数：2/3")],
        [label("本周可领取奖励次数：2/3", y=0.5)],
    ],
)
async def test_actual_dialog_and_claim_remain_sensitive(body):
    game, _ = guide()
    game.labels[CENTER] = body
    assert (await scan_hud(game, await game.frame(fresh=True))).risk


async def test_no_counter_exemption_outside_the_guide():
    game, _ = guide()
    game.labels[GUIDE_TITLE] = []
    assert (await scan_hud(game, await game.frame(fresh=True))).risk


@pytest.mark.parametrize(
    "args",
    [
        dict(direction="left"),
        dict(direction="up", notches=0),
        dict(direction="down", y=1.01),
        dict(direction="up", notches=True),
    ],
)
def test_wheel_bounds(args):
    with pytest.raises(AgentError):
        build_registry().validate("scroll", args, "menu")


@pytest.mark.parametrize(
    "mode,approvals,sent",
    [("suggest", 0, 0), ("step", 1, 1), ("copilot", 1, 1), ("auto_play", 0, 1)],
)
async def test_drag_obeys_mode_and_reports_new_frame(mode, approvals, sent):
    ctx = context("menu")
    ctx.game.drag = AsyncMock()
    ctx.read_frame = AsyncMock(return_value=context("menu").hud.frame)
    args = dict(start_x=0.54, start_y=0.68, end_x=0.54, end_y=0.33)
    result = await build_registry().execute("drag", args, ctx, mode)
    assert ctx.control.wait_for_approval.await_count == approvals
    assert ctx.game.drag.await_count == ctx.read_frame.await_count == sent
    assert result.mutated == bool(sent)
    if sent:
        assert result.data["visual_delta"] == 0
    with pytest.raises(AgentError):
        build_registry().validate("drag", {**args, "end_y": 0.68}, "menu")


def test_unlimited_default_for_yolo_and_named_target_binding():
    assert ChatRequest(goal=GOAL, mode="auto_play").max_steps is None
    assert ChatRequest(goal=GOAL, mode="auto_play", max_steps=2).max_steps == 2
    assert ChatRequest(goal=GOAL).max_steps == 8
    assert weekly_goal(GOAL) == {"target": "审判官"}
    assert weekly_goal("往下翻找到一个审判官") == {"target": "审判官"}
    for goal in (
        "不要去周本找审判官",
        "找到审判官之后追踪",
        "打开周本，找一个不存在的名字",
        "周本里有审判官吗",
    ):
        assert weekly_goal(goal) is None


@pytest.mark.parametrize("method", ["wheel", "drag", "already_visible"])
async def test_find_weekly_target_is_local_and_never_activates_travel(method):
    game, ctl = guide()
    if method == "already_visible":
        show_target(game)
    else:

        def update(*args, **kwargs):
            show_target(game)

        (game.scroll if method == "wheel" else game.drag).side_effect = update
    provider = fake_provider()
    await ctl.dispatch(dict(type="agent_chat", tool_mode="classic", visual_window=1, text=GOAL, mode="auto_play"))
    assert ctl.agent_request.max_steps is None
    reason = await ctl.agent_session.run(game, ctl.agent_request, provider=provider)
    assert "周本列表已核实" in reason
    provider.decide.assert_not_awaited()
    ctl.wait_for_approval.assert_not_awaited()
    assert game.scroll.await_count == int(method != "already_visible")
    assert game.drag.await_count == int(method == "drag")
    for tool in [game.tap, game.click_text, game.guide, game.browser.page.mouse.down]:
        tool.assert_not_awaited()
    receipt = next(m for m in ctl.agent_session.messages if m["kind"] == "tool_result")
    assert receipt["tool_result"]["data"]["travel_button"] == {"x": 0.91, "y": 0.47}


async def test_compound_goal_receives_only_the_matched_row_then_keeps_going():
    game, ctl = guide()
    show_target(game)
    game.labels[WEEKLY_BUTTONS].append(label("前往", 0.91, 0.32))
    provider = fake_provider(
        Decision("查找", "open_weekly_list", {"target": "审判官"}),
        Decision("", "finish_task", {"summary": "已找到", "reason": "done"}),
    )
    await (
        await launch(
            game,
            ctl,
            provider,
            mode="auto_play",
            goal="找到审判官之后告诉我奖励",
            steps=None,
            use_som=False,
        )
    )
    assert provider.decide.await_count == 2
    prompt = json.loads(provider.decide.await_args.kwargs["prompt"].splitlines()[-1])
    assert prompt["recent_history"][-1]["tool_result"]["data"]["travel_button"] == {
        "x": 0.91,
        "y": 0.47,
    }
    game.tap.assert_not_awaited()


async def test_general_search_stops_when_list_unchanged_and_on_takeover():
    game, ctl = guide()
    provider = fake_provider(Decision("查找", "scroll_to_text", {"query": "审判官"}))
    await direct(game, ctl, provider, "auto_play")
    game.scroll.assert_awaited_once()
    game.drag.assert_not_awaited()
    assert any("未继续移动" in m["text"] for m in ctl.agent_session.messages)
    game, ctl = guide()
    started = asyncio.Event()

    async def hold(*args, **kwargs):
        started.set()
        await asyncio.sleep(20)

    game.scroll.side_effect = hold
    task = await launch(
        game, ctl, fake_provider(), mode="auto_play", goal=GOAL, steps=None, use_som=False
    )
    await asyncio.wait_for(started.wait(), 3)
    await ctl.dispatch(dict(type="emergency"))
    await asyncio.gather(task, return_exceptions=True)
    assert game.scroll.await_count == 1 and not game.drag.await_count
    game.browser.input.release.assert_awaited()
    assert ctl.paused_agent and ctl.paused_agent.max_steps is None


async def test_scroll_never_continues_through_a_new_confirmation():
    game, ctl = guide()

    def popup(*args, **kwargs):
        game.labels[CENTER].append(hit("是否确认领取奖励"))

    game.scroll.side_effect = popup
    reason = await (
        await launch(
            game, ctl, fake_provider(), mode="auto_play", goal=GOAL, steps=None, use_som=False
        )
    )
    assert "敏感" in reason
    assert game.scroll.await_args_list == [call(360, x=0.53, y=0.59)]
    game.drag.assert_not_awaited()
    game.tap.assert_not_awaited()


@pytest.mark.browser
async def test_real_chrome_wheel_drag_and_continuous_keys(tmp_path):
    from cloud_nte.core.config import Settings
    from cloud_nte.game.agent.tools.registry import Hud, ToolContext
    from cloud_nte.game.common.visual import VisualGame
    from cloud_nte.runtime.browser import BrowserSession
    from tests.test_agent_tools import frame

    settings = Settings()
    if not settings.chrome_path.exists():
        pytest.skip("Prepare Chrome first")
    async with BrowserSession(settings.chrome_path, tmp_path / "gestures") as browser:
        await browser.context.set_offline(True)
        page = browser.page
        await page.set_content("""
          <div id="gameVideo"><video style="width:960px;height:540px"></video></div>
          <script>
          window.log = []
          for (const type of ['wheel', 'mousedown', 'mousemove', 'mouseup', 'keydown', 'keyup']) {
            document.addEventListener(type, e => log.push([type, e.code, e.deltaY,
              e.clientX, e.clientY, e.buttons, e.target.tagName]))
          }
          </script>""")
        game = object.__new__(VisualGame)
        game.browser = browser
        game.checkpoint = AsyncMock()
        game.markers = AsyncMock(return_value=[])
        game.texts = AsyncMock(return_value=[])
        game.map_ready = AsyncMock(return_value=True)
        ctx = ToolContext(
            game,
            context().control,
            Hud("menu", frame()),
            read_frame=AsyncMock(return_value=frame(20)),
        )
        ctrl = build_registry()
        for direction in ["down", "up"]:
            await ctrl.execute("scroll", {"direction": direction, "notches": 2}, ctx, "auto_play")
        log = await page.evaluate("log.splice(0)")
        wheels = [e for e in log if e[0] == "wheel"]
        assert [e[2] for e in wheels] == [120, 120, -120, -120]
        assert all(e[-1] == "VIDEO" for e in wheels)
        assert not any(e[0] == "mousedown" for e in log)
        args = dict(start_x=0.54, start_y=0.68, end_x=0.54, end_y=0.34)
        await ctrl.execute("drag", args, ctx, "auto_play")
        log = await page.evaluate("log.splice(0)")
        moves = [e[4] for e in log if e[0] == "mousemove" and e[5] == 1]
        assert len(moves) == 16 and moves == sorted(moves, reverse=True)
        assert log[-1][0] == "mouseup" and log[-1][5] == 0
        task = asyncio.create_task(ctrl.execute("drag", args, ctx, "auto_play"))
        await page.wait_for_function("log.some(e => e[0] === 'mousedown')")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await page.evaluate("log.splice(0)"))[-1][0] == "mouseup"
        ctx.hud = Hud("world", frame(20))
        route = dict(
            direction="w",
            duration_ms=160,
            sprint=True,
            follow=[
                dict(direction="wd", duration_ms=160, sprint=True),
                dict(direction="w", duration_ms=160, sprint=True),
            ],
        )
        result = await ctrl.execute("move_direction", route, ctx, "auto_play")
        log = await page.evaluate("log.splice(0)")
        keys = [(e[0], e[1]) for e in log if e[0].startswith("key")]
        assert keys[:4] == [
            ("keydown", "ShiftLeft"),
            ("keydown", "KeyW"),
            ("keydown", "KeyD"),
            ("keyup", "KeyD"),
        ]
        assert sorted(keys[4:]) == [("keyup", "KeyW"), ("keyup", "ShiftLeft")]
        assert result.data["segments"] == 3 and not browser.input.held
        ctx.control.wait_for_approval.assert_not_awaited()


async def test_path_keeps_shared_keys_and_rejects_invalid_tail_before_moving():
    game, ctl = fake_game()
    args = dict(
        direction="w",
        duration_ms=170,
        camera_dx=30,
        follow=[
            dict(direction="wd", duration_ms=160, camera_dx=-18),
            dict(direction="w", duration_ms=170),
        ],
    )
    provider = fake_provider(Decision("沿路转弯", "move_direction", args))
    await direct(game, ctl, provider, "auto_play")
    io = game.browser.input
    assert io.key_down.await_args_list == [call("w"), call("d")]
    io.key_up.assert_awaited_once_with("d")
    assert sum(c.args[0] for c in io.move_relative.await_args_list) == 12
    for bad in [
        [dict(direction="w", duration_ms=3000)] * 2,
        [dict(direction="w", duration_ms=150)] * 4,
        [dict(direction="xx", duration_ms=200)],
    ]:
        with pytest.raises(AgentError):
            build_registry().validate("move_direction", {**args, "follow": bad}, "world")


@pytest.mark.parametrize("alert", [None, "确认消耗", "领取"])
async def test_only_verified_map_tracking_ignores_reward_information(alert):
    from cloud_nte.game.agent.tools.vision_tools import MAP_DETAIL
    from cloud_nte.game.inspection.pause import PHONE_REGION

    game, ctl = guide()
    game.labels[GUIDE_TITLE] = []
    body = [label("收取奖励消耗", 0.752, 0.285), label("本周可领取奖励次数：0/3", 0.779, 0.365)]
    game.labels[CENTER] = body + ([hit(alert)] if alert else [])
    game.labels[PHONE_REGION] = body
    game.labels[MAP_DETAIL] = body + [
        label("审判官", 0.85, 0.09),
        label("异象巡礼", 0.84, 0.16),
        label("×60", 0.95, 0.285),
        label("追踪", 0.91, 0.87),
    ]
    view = await scan_hud(game, await game.frame(fresh=True))
    assert view.menu == "map" and bool(view.risk) == bool(alert)
    provider = fake_provider(Decision("追踪", "click_point", dict(x=0.91, y=0.87)))
    await direct(game, ctl, provider, "auto_play")
    ctl.wait_for_approval.assert_not_awaited()
    game.browser.page.mouse.down.assert_awaited_once()
    game.labels[MAP_DETAIL][-1] = label("领取", 0.91, 0.87)
    unverified = await scan_hud(game, await game.frame(fresh=True))
    assert unverified.menu != "map" and unverified.risk


@pytest.mark.parametrize("action,expected", [("追踪", "可追踪"), ("取消追踪", "已追踪")])
async def test_clipped_center_uses_selected_weekly_pin_but_not_an_unrelated_dialog(
    action, expected
):
    from cloud_nte.game.agent.tools.vision_tools import MAP_DETAIL
    from cloud_nte.game.common.navigation import weekly_tracking_allowance
    from cloud_nte.game.inspection.pause import PHONE_REGION

    game, _ = guide()
    game.labels[GUIDE_TITLE] = []
    # The center crop ends at 80% width. Real 1080p OCR gives these two fragments.
    game.labels[CENTER] = [label("收取奖励消", 0.771, 0.317), label("本周领取奖", 0.771, 0.362)]
    game.labels[PHONE_REGION] = [label("本周领取奖励次数：", 0.789, 0.362)]
    panel = game.labels[MAP_DETAIL] = [
        label("审判官", 0.830, 0.095),
        label("异象巡礼", 0.835, 0.149),
        label("收取奖励消耗", 0.781, 0.316),
        label("x60", 0.971, 0.317),
        label("本周领取奖励次数：", 0.790, 0.362),
        label("0/3", 0.973, 0.362),
        label(action, 0.859, 0.890),
    ]
    hud = await scan_hud(game, await game.frame(fresh=True))
    assert hud.menu == "map" and not hud.risk and hud.prompt == "审判官 · " + expected
    # The production travel check still requires 追踪, never 取消追踪.
    assert weekly_tracking_allowance(panel, "审判官") == (0 if action == "追踪" else None)
    game.labels[CENTER].append(hit("确认领取"))
    assert (await scan_hud(game, await game.frame(fresh=True))).risk
