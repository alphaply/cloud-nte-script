"""Exercise YOLO story controls with a cut between every pair of frames."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from cloud_nte.game.agent import planner
from cloud_nte.game.agent.perception import DIALOGUE_BODY, DIALOGUE_SKIP
from cloud_nte.game.agent.providers import Decision
from cloud_nte.game.common.account_guard import NOTICE_REGION
from cloud_nte.game.common.visual import TextHit
from cloud_nte.runtime.browser import TaskError
from tests.test_agent_planner import advice, configured
from tests.test_agent_session import fake_game, fake_provider, hit, launch

SKIP = dict(x=0.965, y=0.063)
QUESTION = (0.30, 0.32, 0.42, 0.22)
BUTTONS = (0.52, 0.55, 0.22, 0.14)
ICON = TextHit("dialog_skip", 0.96, SKIP["x"], SKIP["y"], 0.03, 0.04)
OK = TextHit("确认", 0.95, 0.62, 0.64, 0.05, 0.04)


def animate(game):
    capture = game.frame

    async def frame(*, fresh):
        f = await capture(fresh=fresh)
        f.pixels[:] = 32 if f.video_frames % 2 else 220
        return f

    game.frame = frame


@pytest.mark.parametrize("vision", ["native", "compact", "som"])
async def test_yolo_sends_the_three_reported_clicks_once_each_even_across_cuts(vision):
    game, ctl = fake_game()
    animate(game)
    ctl.wait_for_approval = AsyncMock(side_effect=AssertionError("unexpected approval"))
    await ctl.dispatch(
        dict(
            type="agent_chat", tool_mode="classic", visual_window=1,
            mode="auto_play",
            text="继续，跳过啊",
            use_som=vision == "som",
            compact_vision=vision == "compact",
        )
    )
    worker = fake_provider(
        *[Decision("点击跳过", "click_point", SKIP) for _ in range(3)], Decision("核对新画面")
    )
    assert await ctl.agent_session.run(game, ctl.agent_request, provider=worker) == "模型已回复"
    mouse = game.browser.page.mouse
    assert mouse.move.await_args_list == [call(0.965 * 639, 0.063 * 359)] * 3
    assert mouse.down.await_count == mouse.up.await_count == 3
    assert worker.decide.await_count == 4
    assert all(m["kind"] not in {"interrupted", "notice"} for m in ctl.agent_session.messages)
    ctl.wait_for_approval.assert_not_awaited()
    if vision != "som":
        game.markers.assert_not_awaited()
        assert all(c.args == (NOTICE_REGION,) for c in game.texts.await_args_list)


async def test_visual_batch_does_not_abort_on_a_cut_between_click_and_key():
    game, ctl = fake_game()
    animate(game)
    commands = [
        dict(tool="click_point", args=SKIP),
        dict(tool="press_key", args={"key": "Space"}),
    ]
    worker = fake_provider(Decision("点击后按空格", "run_action_batch", dict(actions=commands)))
    await (await launch(game, ctl, worker, mode="auto_play", steps=1, use_som=False))
    game.browser.page.mouse.down.assert_awaited_once()
    game.browser.input.hold.assert_awaited_once_with("Space", 0.08)
    assert ctl.agent_session.messages[-2]["tool_result"]["data"]["executed_count"] == 2


async def test_skip_button_on_a_black_background_is_visible_to_the_worker_and_clickable():
    game, ctl = fake_game()
    capture = game.frame

    async def dark_shot(*, fresh):
        frame = await capture(fresh=fresh)
        if frame.video_frames > 1:
            frame.pixels[:] = 0
            frame.pixels[15:30, 605:630] = 230
        return frame

    game.frame = dark_shot
    worker = fake_provider(Decision("", "wait_ms", dict(ms=200)), Decision("", "click_point", SKIP))
    task = await launch(game, ctl, worker, mode="auto_play", steps=2, use_som=False)
    await asyncio.wait_for(task, timeout=3)
    game.browser.page.mouse.down.assert_awaited_once()
    game.browser.page.mouse.up.assert_awaited_once()


@pytest.mark.parametrize(
    "title,buttons,n",
    [
        ("是否跳过剧情？", [OK], 2),
        ("是否跳过剧情", [], 1),
        ("是否跳过剧情", [OK, OK], 1),
        ("是否跳过剧情", [hit("取消")], 1),
        ("是否确认购买", [OK], 1),
        ("是否跳过剧情并消耗道具", [OK], 1),
        ("", [OK], 1),
    ],
)
async def test_skip_only_confirms_the_story_question_and_never_changes_preferences(
    title, buttons, n
):
    game, ctl = fake_game()
    animate(game)
    game.markers.return_value = [ICON]
    game.tap = AsyncMock()
    game.texts.side_effect = lambda roi: {
        QUESTION: [hit(title), hit("今日不再提示")],
        BUTTONS: buttons,
    }.get(roi, [])
    provider = fake_provider(Decision("跳过剧情", "advance_dialogue", {}))
    await (await launch(game, ctl, provider, mode="auto_play", steps=1, use_som=False))
    game.markers.assert_awaited_once_with("dialog_skip", DIALOGUE_SKIP)
    assert [c.args for c in game.tap.await_args_list] == [(0.965, 0.063), (0.62, 0.64)][:n]
    receipt = ctl.agent_session.messages[-2]["tool_result"]
    assert receipt["ok"] and receipt["data"]["executed_count"] == n
    assert all(c.args != (DIALOGUE_BODY,) for c in game.texts.await_args_list)


async def test_no_marker_does_not_prevent_the_worker_from_clicking_visible_skip():
    game, ctl = fake_game()
    game.tap = AsyncMock()
    worker = fake_provider(
        Decision("跳过", "advance_dialogue", {}),
        Decision("全图可见，直接点跳过", "click_point", SKIP),
    )
    await (await launch(game, ctl, worker, mode="auto_play", steps=2, use_som=False))
    game.tap.assert_not_awaited()
    game.browser.page.mouse.down.assert_awaited_once()
    assert "未定位到跳过图标" in worker.decide.await_args.kwargs["prompt"]


@pytest.mark.parametrize("event", ["stop", "account", "steer"])
async def test_no_late_confirmation_after_stop_or_handoff(event):
    game, ctl = fake_game()
    started = asyncio.Event()
    game.markers.return_value = [ICON]
    game.tap = AsyncMock()

    async def read(roi):
        if roi == NOTICE_REGION and game.tap.await_count and event == "account":
            return [hit("账号已在其他设备登录，此客户端被强制下线")]
        if roi == QUESTION:
            if event == "stop":
                started.set()
                await asyncio.Event().wait()
            if event == "steer":
                await ctl.dispatch(dict(type="agent_steer", text="暂停跳过，重新看图"))
            return [hit("是否跳过剧情")]
        return [OK] if roi == BUTTONS else []

    game.texts.side_effect = read
    worker = fake_provider(Decision("点跳过", "advance_dialogue", {}), Decision("已收到"))
    task = await launch(game, ctl, worker, mode="auto_play", use_som=False)
    if event == "stop":
        await asyncio.wait_for(started.wait(), 2)
        await ctl.dispatch(dict(type="emergency"))
        assert task.cancelled()
    elif event == "account":
        with pytest.raises(TaskError, match="其他设备"):
            await task
    else:
        assert await task == "模型已回复"
        assert "暂停跳过" in worker.decide.await_args.kwargs["prompt"]
    game.tap.assert_awaited_once()
    partial = next(m for m in ctl.agent_session.messages if m["kind"] == "interrupted")
    assert not partial["tool_result"]["ok"]
    assert partial["tool_result"]["data"]["executed_count"] == 1
    game.browser.input.release.assert_awaited()


async def test_planner_and_worker_share_skip_preference_on_continue_and_steer(
    tmp_path, monkeypatch
):
    game, ctl, _ = configured(tmp_path)
    reviews = fake_provider(advice(), advice())
    monkeypatch.setattr(planner, "make_provider", lambda _: reviews)
    prompts = []

    async def decide(**kwargs):
        prompts.append(kwargs["prompt"])
        await asyncio.gather(*ctl.agent_session.planner.tasks)
        if len(prompts) == 1:
            await ctl.dispatch(dict(type="agent_steer", text="有跳过的按钮就跳过"))
            return Decision("逐句", "advance_dialogue", {"skip": False})
        return Decision("已收到")

    worker = SimpleNamespace(kind="openai", decide=decide)
    task = await launch(game, ctl, worker, goal="继续", mode="auto_play", steps=None, use_som=False)
    assert await task == "模型已回复"
    assert len(prompts) == reviews.decide.await_count == 2
    for pair in (prompts, [c.kwargs["prompt"] for c in reviews.decide.await_args_list]):
        assert all("看到右上角跳过按钮就优先跳过" in prompt for prompt in pair)
        assert "有跳过的按钮就跳过" in pair[-1]
    assert not game.browser.page.mouse.mock_calls
