"""Exercise two independent model roles without a cloud account or paid requests."""

import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import Mock, call

import cv2
import httpx
import numpy as np
import pytest

from cloud_nte.game.agent import planner, runtime
from cloud_nte.game.agent.model import AgentError, ChatRequest
from cloud_nte.game.agent.profile_actions import profile_action
from cloud_nte.game.agent.providers import AgentProfileStore, Decision, make_provider
from cloud_nte.game.agent.tools.registry import ToolResult
from tests.test_agent_session import fake_game, fake_provider, launch

MODEL = dict(
    name="执行",
    base_url="https://test.invalid/v1",
    api_key="offline-planner-secret",
    model="group/deepseek",
    effort="medium",
    effort_format="reasoning",
)


def configured(tmp_path):
    game, ctl = fake_game()
    store = AgentProfileStore(tmp_path)
    ctl.agent_provider = store.save(MODEL)
    ctl.agent_session.profile_store = store
    store.save(dict(MODEL, name="规划", effort="high"), planner=True)
    return game, ctl, store


def advice(verdict="guide", stage="寻找入口"):
    return Decision(
        tool_name="guide_worker",
        tool_args=dict(
            verdict=verdict,
            stage=stage,
            evidence="台阶在花坛左侧",
            route=["绕开侧墙", "走向最下一级台阶"],
            checkpoint="看见二层平台",
        ),
        input_tokens=17,
    )


def finish(reason="done"):
    return Decision(tool_name="finish_task", tool_args=dict(reason=reason, summary="报告当前位置"))


def walk(direction="w"):
    return Decision(
        tool_name="move_direction", tool_args=dict(direction=direction, duration_ms=150)
    )


async def test_role_selection_persists_and_edits_cannot_overwrite_the_other_role(tmp_path):
    game, ctl, store = configured(tmp_path)
    file = store.path
    first, second = store.selected, store.planner_id
    assert first != second and MODEL["api_key"] not in file.read_text()
    restored = AgentProfileStore(tmp_path)
    assert restored.get(first).effort == "medium" and restored.planner.effort == "high"
    assert restored.selected == first and restored.planner_id == second
    restored.select(first, planner=True)
    copy = restored.save(dict(MODEL, id=first, api_key="", effort="high"), planner=True)
    assert copy.api_key == MODEL["api_key"] and copy.id != first
    assert restored.get(first).effort == "medium"
    restored.delete(copy.id)
    assert AgentProfileStore(tmp_path).planner is None and restored.selected == first
    restored.select(first, planner=True)
    worker = restored.save(dict(MODEL, id=first, api_key="", effort="low"))
    assert worker.id != first and restored.planner.effort == "medium"
    with pytest.raises(AgentError):
        restored.select("env", planner=True)
    with pytest.raises(AgentError):
        await profile_action(restored, dict(type="agent_profile_select", role="typo", id=first))
    legacy = json.loads(file.read_text())
    legacy.pop("planner")
    file.write_text(json.dumps(legacy))
    assert AgentProfileStore(tmp_path).selected == worker.id
    assert not AgentProfileStore(tmp_path).planner


async def test_background_supervision_worker_can_act_and_finish_checked_with_actual_payloads(
    tmp_path, monkeypatch
):
    game, ctl, store = configured(tmp_path)
    planned, walked = asyncio.Event(), asyncio.Event()
    calls = {"high": [], "medium": []}
    errors = []
    game.browser.input.key_down.side_effect = lambda _: walked.set()

    async def endpoint(request):
        body = json.loads(request.content)
        effort = body["reasoning"]["effort"]
        calls[effort].append(body)
        if effort == "high":
            if len(calls[effort]) == 1:
                try:
                    await asyncio.wait_for(walked.wait(), 2)
                except TimeoutError:
                    errors.append("planner blocked the worker")
                planned.set()
                choice = advice()
            else:
                choice = advice("verified")
        else:
            choice = walk() if len(calls[effort]) == 1 else finish()
        tool = dict(name=choice.tool_name, arguments=json.dumps(choice.tool_args))
        msg = dict(tool_calls=[dict(type="function", function=tool)])
        return httpx.Response(
            200,
            json=dict(
                choices=[dict(finish_reason="tool_calls", message=msg)],
                usage=dict(prompt_tokens=20),
            ),
        )

    def adapter(profile, **kwargs):
        return make_provider(profile, transport=httpx.MockTransport(endpoint), **kwargs)

    monkeypatch.setattr(planner, "make_provider", adapter)
    monkeypatch.setattr(runtime, "make_provider", adapter)
    task = await launch(game, ctl, None, mode="auto_play", steps=None, use_som=False)
    assert "已结束" in await task
    assert planned.is_set() and not errors
    assert len(calls["medium"]) == len(calls["high"]) == 2
    for body in calls["high"]:
        assert body["model"] == "group/deepseek"
        assert [t["function"]["name"] for t in body["tools"]] == ["guide_worker"]
        prompt, photo = body["messages"][0]["content"]
        assert "靠近目标" in prompt["text"] and MODEL["api_key"] not in prompt["text"]
        data = base64.b64decode(photo["image_url"]["url"].split(",")[1])
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        assert frame[10, 50].mean() > 190 and frame[-6:].max() < 8 and frame[-40, 20].max() < 8
    assert "绕开侧墙" in calls["medium"][1]["messages"][0]["content"][0]["text"]
    assert all("guide_worker" not in str(b["tools"]) for b in calls["medium"])
    assert "报告当前位置" in calls["high"][1]["messages"][0]["content"][0]["text"]
    assert game.browser.input.key_down.await_args_list == [call("w")]
    assert [m["review"] for m in ctl.agent_session.messages if m["kind"] == "plan"] == [
        "目标规划",
        "收尾核对",
    ]
    assert ctl.agent_session.usage == dict(
        calls=4,
        pictures=4,
        planner_calls=2,
        input_tokens=80,
        planner_input_tokens=40,
        reported=4,
    )
    assert not ctl.status()["planner"]["busy"] and not ctl.approval_id


async def test_collision_triggers_fresh_review_before_next_worker_decision(tmp_path, monkeypatch):
    game, ctl, _ = configured(tmp_path)
    capture = game.frame

    async def frame(**kwargs):
        result = await capture(**kwargs)
        result.pixels[:] = np.random.default_rng(8).integers(0, 255, result.pixels.shape, np.uint8)
        return result

    game.frame = frame
    reviews = fake_provider(advice(), advice("reroute", "离开扶手外侧"))
    monkeypatch.setattr(planner, "make_provider", lambda _: reviews)
    worker = fake_provider(walk(), walk(), Decision("已看到台阶"))
    await (await launch(game, ctl, worker, mode="auto_play", steps=None, use_som=False))
    assert reviews.decide.await_count == 2
    assert "受阻改道" in reviews.decide.await_args.kwargs["prompt"]
    assert "离开扶手外侧" in worker.decide.await_args.kwargs["prompt"]
    assert game.browser.input.key_down.await_args_list == [call("w"), call("w")]


@pytest.mark.parametrize("reason,expected", [("done", 3), ("重要分支，需确认", 2)])
async def test_missing_evidence_allows_one_recheck_but_never_overrides_a_boundary(
    tmp_path, monkeypatch, reason, expected
):
    game, ctl, _ = configured(tmp_path)
    supervisor = fake_provider(advice(), advice("reroute"), advice("reroute"))
    monkeypatch.setattr(planner, "make_provider", lambda _: supervisor)
    worker = fake_provider(walk(), finish(reason), finish(reason))
    await (await launch(game, ctl, worker, mode="auto_play", steps=None, use_som=False))
    assert worker.decide.await_count == expected
    game.browser.input.key_down.assert_awaited_once_with("w")
    assert (
        sum(
            m.get("tool_name") == "finish_task" and m["kind"] == "tool_result"
            for m in ctl.agent_session.messages
        )
        == 1
    )


@pytest.mark.parametrize("mode,limit", [("suggest", None), ("step", 3), ("auto_play", 1)])
async def test_planner_skips_suggestions_and_single_step_modes(tmp_path, monkeypatch, mode, limit):
    game, ctl, _ = configured(tmp_path)
    factory = Mock()
    monkeypatch.setattr(planner, "make_provider", factory)
    task = await launch(
        game, ctl, fake_provider(Decision("观察")), mode=mode, steps=limit, use_som=False
    )
    await task
    factory.assert_not_called()
    assert not ctl.agent_session.planner.tasks


@pytest.mark.parametrize(
    "bad",
    [
        Decision(tool_name="click_point", tool_args=dict(x=0.9, y=0.5)),
        Decision("未按规范返回"),
        advice("reroute", MODEL["api_key"]),
        RuntimeError(MODEL["api_key"]),
    ],
)
async def test_planner_cannot_send_input_or_leak_untrusted_responses(tmp_path, monkeypatch, bad):
    game, ctl, _ = configured(tmp_path)
    bad_provider = fake_provider(bad)
    monkeypatch.setattr(planner, "make_provider", lambda _: bad_provider)
    worker = fake_provider(walk(), finish())
    await (await launch(game, ctl, worker, mode="auto_play", steps=None, use_som=False))
    assert ctl.status()["planner"]["failed"]
    assert bad_provider.decide.await_count == 1
    assert not game.browser.page.mouse.mock_calls
    assert MODEL["api_key"] not in str(ctl.agent_session.messages) + str(ctl.status())
    assert not ctl.agent_session.planner.plan
    assert not ctl.approval_id


@pytest.mark.parametrize("event", ["correction", "emergency", "disable", "agent_stop"])
async def test_steer_handover_and_disabling_cancel_late_guidance(tmp_path, monkeypatch, event):
    game, ctl, store = configured(tmp_path)
    started, cleared, done = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def planning(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cleared.set()
            return advice("reroute", "过期建议")

    async def act(**kwargs):
        await done.wait()
        return Decision("看到了")

    supervisor = SimpleNamespace(kind="openai", decide=planning)
    worker = SimpleNamespace(kind="openai", decide=act)
    monkeypatch.setattr(planner, "make_provider", lambda _: supervisor)
    task = await launch(game, ctl, worker, mode="auto_play", steps=None, use_som=False)
    await asyncio.wait_for(started.wait(), 2)
    if event == "correction":
        await ctl.dispatch(dict(type="agent_steer", text="换去右侧入口"))
    elif event == "disable":
        await profile_action(
            store, dict(type="agent_profile_select", role="planner", id=""), control=ctl
        )
        assert not store.planner and ctl.agent_provider.effort == "medium"
    else:
        await ctl.dispatch(dict(type=event))
    await asyncio.wait_for(cleared.wait(), 1)
    done.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)
    assert not ctl.agent_session.planner.tasks
    assert "过期建议" not in str(ctl.agent_session.messages)
    assert not game.browser.input.key_down.await_count
    game.browser.input.release.assert_awaited()


async def test_checkpoints_are_sparse_and_do_not_stack(tmp_path, monkeypatch):
    game, ctl, _ = configured(tmp_path)
    s = ctl.agent_session
    request = ChatRequest(goal="去二楼", mode="auto_play", max_steps=None, tool_mode="classic")
    s.begin(request)
    reviews = fake_provider(advice(), advice("guide", "已走到入口"))
    monkeypatch.setattr(planner, "make_provider", lambda _: reviews)
    frame = await game.frame(fresh=True)
    await s.planner.before(request, frame, 1, "")
    await s.planner.job
    for i in range(6):
        s.planner.after_action(
            "walk_to_point", ToolResult(True, "已走", mutated=True), navigation=True
        )
        assert not await s.planner.before(request, frame, i + 2, "背景有变化")
        assert bool(s.planner.job) == (i == 5)
    await s.planner.job
    assert reviews.decide.await_count == 2
    assert "阶段复查" in reviews.decide.await_args.kwargs["prompt"]
    s.clear()
    assert not s.planner.plan and not s.messages
