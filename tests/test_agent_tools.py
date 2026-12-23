import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import numpy as np
import pytest

from cloud_nte.game.agent.model import AgentError
from cloud_nte.game.agent.tools import build_registry
from cloud_nte.game.agent.tools.registry import Hud, ToolContext
from cloud_nte.game.common.visual import GameFrame, TextHit


def frame(color=0):
    return GameFrame(
        np.full((90, 160, 3), color, np.uint8), b"", 160, 90, time.monotonic(), video_frames=7
    )


def context(scene="world", *, risk=""):
    page = Mock(mouse=AsyncMock())
    page.locator.return_value.first.bounding_box = AsyncMock(
        return_value={"x": 11, "y": 13, "width": 101, "height": 51}
    )
    io = AsyncMock()
    io.require_fresh_frame = Mock()
    game = SimpleNamespace(
        browser=SimpleNamespace(input=io, page=page), texts=AsyncMock(return_value=[])
    )
    ctl = Mock(wait_for_approval=AsyncMock(return_value=True))
    return ToolContext(game, ctl, Hud(scene, frame(), risk=risk, input_ready=scene == "input"))


def test_all_layers_have_strict_provider_schemas():
    registry = build_registry()
    assert {s.level for s in registry.specs.values()} == {"L0", "L1", "L2", "L3"}
    assert len(registry.specs) == 28
    numbered_only = {t["name"] for t in registry.describe() if t["numbered_only"]}
    assert numbered_only == {
        "read_hud_state", "click_mark", "zoom_inspect", "click_text", "find_text", "check_frame_delta",
    }
    for vendor in ("gemini", "anthropic", "openai"):
        direct = registry.schemas(vendor, None)
        assert len(direct) == 22
        assert not any(name in str(direct) for name in numbered_only)
        assert {
            t.get("function", t)["name"] for t in direct
        } == registry.specs.keys() - numbered_only
    for spec in registry.specs.values():
        assert spec.params.model_config["strict"]
        assert spec.params.model_config["extra"] == "forbid"
    names = {t["name"] for t in registry.schemas("gemini", "input")}
    assert "type_text" in names and "turn_camera" not in names
    assert "move_direction" not in {t["name"] for t in registry.schemas("anthropic", "menu")}
    assert "type_text" not in {t["function"]["name"] for t in registry.schemas("openai", "world")}


@pytest.mark.parametrize(
    "name,args",
    [
        ("press_key", {"key": "F4"}),
        ("press_key", {"key": "Meta"}),
        ("press_key", {"key": "Alt+Tab"}),
        ("click_point", {"x": True, "y": 0.5}),
        ("click_point", {"x": 0.1, "y": 1.01}),
        ("turn_camera", {"dx": 501, "dy": 0}),
        ("turn_camera", {"dx": 0, "dy": -181}),
        ("move_direction", {"direction": "ws", "duration_ms": 200}),
        ("move_direction", {"direction": "w", "duration_ms": 149}),
        ("move_direction", {"direction": "w", "duration_ms": 6001}),
        ("move_direction", {"direction": "w", "duration_ms": "500"}),
        ("move_direction", {"direction": "w", "duration_ms": 1000, "camera_dx": 241}),
        ("walk_to_point", {"x": -0.01, "y": 0.6}),
        ("walk_to_point", {"x": 0.45, "y": True}),
        ("wait_ms", {"ms": 199}),
        ("wait_ms", {"ms": 120001}),
        ("read_hud_state", {"extra": 1}),
        ("find_text", {"query": "X", "region": [0.8, 0.2, 0.3, 0.2]}),
        ("click_text", {"query": " "}),
        ("highlight_region", dict(x=0.9, y=0.1, w=0.2, h=0.5, label="bad")),
        ("unknown", {}),
    ],
)
async def test_inputs_rejected_before_actions(name, args):
    ctx = context()
    with pytest.raises(AgentError):
        await build_registry().execute(name, args, ctx, "auto_play")
    assert not ctx.game.browser.input.mock_calls
    ctx.control.wait_for_approval.assert_not_called()


@pytest.mark.parametrize(
    "mode,key,scene,wait,mutated",
    [
        ("suggest", "q", "world", False, False),
        ("step", "f", "talk", True, True),
        ("copilot", "q", "world", True, True),
        ("auto_play", "q", "world", False, True),
        ("copilot", "Space", "dialogue", False, True),
        ("copilot", "f", "talk", False, True),
        ("auto_play", "Escape", "unknown", False, True),
        ("copilot", "Escape", "unknown", True, True),
    ],
)
async def test_autonomy_modes(mode, key, scene, wait, mutated):
    ctx = context(scene)
    result = await build_registry().execute("press_key", {"key": key}, ctx, mode)
    assert result.mutated is mutated and result.ok
    assert ctx.control.wait_for_approval.await_count == int(wait)
    assert ctx.game.browser.input.hold.await_count == int(mutated)
    if mutated:
        ctx.game.browser.input.hold.assert_awaited_once_with(key, 0.08)
    assert ctx.control.set_overlay.call_count == 2


async def test_click_maps_video_edges_not_viewport_and_draws_crosshair():
    ctx = context()
    args = dict(x=1, y=0, button="right")
    result = await build_registry().execute("click_point", args, ctx, "auto_play")
    assert result.overlay_shapes[0]["crosshair"] and result.mutated
    mouse = ctx.game.browser.page.mouse
    mouse.move.assert_awaited_once_with(111, 13)
    mouse.down.assert_awaited_once_with(button="right")
    mouse.up.assert_awaited_once_with(button="right")
    ctx.game.browser.page.locator.return_value.first.bounding_box.return_value = None
    with pytest.raises(AgentError, match="未点击"):
        await build_registry().execute("click_point", args, ctx, "auto_play")
    assert mouse.down.await_count == 1


@pytest.mark.parametrize("fail", [True, False])
async def test_release_movement_on_cancel_or_error(fail):
    ctx = context()
    io = ctx.game.browser.input
    started = asyncio.Event()

    async def press(key):
        if key == "a":
            started.set()
            if fail:
                raise RuntimeError("disconnected")

    io.key_down.side_effect = press
    task = asyncio.create_task(
        build_registry().execute(
            "move_direction", dict(direction="wa", duration_ms=3000, sprint=True), ctx, "copilot"
        )
    )
    await asyncio.wait_for(started.wait(), 1)
    if not fail:
        task.cancel()
    with pytest.raises(RuntimeError if fail else asyncio.CancelledError):
        await task
    assert io.key_down.await_args_list == [call("Shift"), call("w"), call("a")]
    io.release.assert_awaited_once()


async def test_turn_camera_preserves_exact_totals_and_bounds():
    from tests.test_agent_session import fake_game

    game, ctl = fake_game()
    ctx = ToolContext(game, ctl, Hud("world", await game.frame(fresh=True)))
    await build_registry().execute("turn_camera", {"dx": -497, "dy": 178}, ctx, "copilot")
    calls = ctx.game.browser.input.move_relative.await_args_list
    assert len(calls) > 1
    assert all(max(abs(v) for v in c.args) <= 60 for c in calls)
    assert (sum(c.args[0] for c in calls), sum(c.args[1] for c in calls)) == (-497, 178)


@pytest.mark.parametrize("x,y,side", [(0.23, 0.65, "a"), (0.29, 0.68, "a"), (0.77, 0.65, "d")])
async def test_walk_to_oblique_stair_entrance_blends_side_and_forward(x, y, side):
    from tests.test_agent_session import fake_game

    game, ctl = fake_game()
    ctl.wait_for_approval = AsyncMock()
    ctx = ToolContext(game, ctl, Hud("visual", await game.frame(fresh=True)))
    result = await build_registry().execute("walk_to_point", dict(x=x, y=y), ctx, "auto_play")
    io = ctx.game.browser.input
    assert result.ok and 300 < result.data["duration_ms"] < 1500
    assert result.overlay_shapes[0]["label"] == "落脚点"
    assert io.mock_calls == [call.key_down(side), call.key_down("w"), call.key_up(side), call.release()]
    assert not ctx.game.browser.page.mouse.mock_calls
    ctx.control.wait_for_approval.assert_not_awaited()


async def test_walk_to_point_dead_zone_and_cancel_while_sidestepping():
    ctx = context("visual")
    registry = build_registry()
    result = await registry.execute("walk_to_point", dict(x=0.5, y=0.84), ctx, "auto_play")
    assert not result.ok and not ctx.game.browser.input.mock_calls
    started = asyncio.Event()
    io = ctx.game.browser.input
    io.key_down.side_effect = lambda _: started.set()
    task = asyncio.create_task(
        registry.execute("walk_to_point", dict(x=0.23, y=0.65), ctx, "auto_play")
    )
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert io.mock_calls == [call.key_down("a"), call.release()]


async def test_camera_and_movement_share_one_continuous_hold():
    ctx = context()
    result = await build_registry().execute(
        "move_direction", dict(direction="w", duration_ms=180, camera_dx=-39), ctx, "copilot"
    )
    io = ctx.game.browser.input
    assert io.mock_calls[0] == call.key_down("w") and io.mock_calls[-1] == call.release()
    assert io.key_down.await_count == io.release.await_count == 1
    assert io.move_relative.await_count > 1
    assert (
        sum(c.args[0] for c in io.move_relative.await_args_list) == result.data["camera_dx"] == -39
    )


@pytest.mark.parametrize("word", ["支付", "抽卡", "确认", "消耗", "删除", "领取", "方斯"])
async def test_copilot_never_bypasses_sensitive_target_or_popup(word):
    registry = build_registry()
    ctx = context()
    ctx.control.wait_for_approval.return_value = False
    ctx.game.texts.return_value = [TextHit("立即" + word, 0.99, 0.5, 0.4, 0.10, 0.05)]
    for name, args in [("click_text", dict(query="立即")), ("click_point", dict(x=0.5, y=0.4))]:
        result = await registry.execute(name, args, ctx, "copilot")
        assert not result.ok and not result.mutated
    ctx.hud = Hud("world", frame(), risk=word)
    await registry.execute("move_direction", dict(direction="w", duration_ms=150), ctx, "copilot")
    assert ctx.control.wait_for_approval.await_count == 3
    assert not ctx.game.browser.page.mouse.mock_calls and not ctx.game.browser.input.mock_calls


async def test_ocr_overlay_and_unique_click_guard():
    ctx = context()
    registry = build_registry()
    hit = TextHit("地图", 0.91, 0.5, 0.4, 0.10, 0.05)
    ctx.game.texts.return_value = [hit, TextHit("地图", 0.95, 0.1, 0.85, 0.1, 0.1)]
    args = dict(query="地图", region=[0, 0, 1, 1])
    result = await registry.execute("find_text", args, ctx, "suggest")
    assert result.data["hits"] == [dict(text="地图", x=0.5, y=0.4, score=0.91)]
    assert result.overlay_shapes[0]["box"] == pytest.approx([0.45, 0.375, 0.1, 0.05])
    assert not result.mutated
    ctx.game.texts.return_value = [hit, hit]
    assert not (await registry.execute("click_text", args, ctx, "auto_play")).ok
    ctx.game.texts.return_value = [hit]
    assert (await registry.execute("click_text", args, ctx, "copilot")).mutated
    ctx.control.wait_for_approval.assert_awaited_once()
    ctx.game.browser.page.mouse.move.assert_awaited_once_with(61, 33)
    assert registry.stats["click_text"]["count"] == 2


@pytest.mark.parametrize("mode, approvals", [("auto_play", 0), ("copilot", 1)])
async def test_text_requires_positive_scene_and_obeys_mode(mode, approvals):
    registry = build_registry()
    with pytest.raises(AgentError):
        await registry.execute("type_text", dict(text="hello"), context(), "auto_play")
    ctx = context("input")
    with pytest.raises(AgentError):
        await registry.execute("type_text", dict(text="line\n2"), ctx, "auto_play")
    assert (await registry.execute("type_text", dict(text="测试 123"), ctx, mode)).mutated
    assert ctx.control.wait_for_approval.await_count == approvals
    ctx.game.browser.input.command.assert_awaited_once_with(dict(type="text", text="测试 123"))


async def test_read_only_hud_delta_highlight_finish_and_wait():
    registry = build_registry()
    ctx = context()
    ctx.previous = frame(100)
    delta = await registry.execute("check_frame_delta", {}, ctx, "step")
    assert delta.data["visual_delta"] == 100
    assert (await registry.execute("read_hud_state", {}, ctx, "step")).data["frame_id"] == 7
    marked = await registry.execute(
        "highlight_region", dict(x=0.1, y=0.2, w=0.3, h=0.4, label="目标"), ctx, "step"
    )
    assert marked.overlay_shapes == [dict(box=[0.1, 0.2, 0.3, 0.4], label="目标")]
    assert (await registry.execute("wait_ms", dict(ms=200), ctx, "step")).ok
    final = await registry.execute("finish_task", dict(reason="done", summary="完成"), ctx, "step")
    assert final.data == dict(reason="done", summary="完成")
    assert not ctx.game.browser.input.mock_calls
    ctx.control.wait_for_approval.assert_not_called()
