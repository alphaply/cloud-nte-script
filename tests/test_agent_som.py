"""Use native synthetic video only; provider payloads never leave MockTransport."""

import base64
import json
import time
from unittest.mock import Mock

import cv2
import httpx
import numpy as np
import pytest

from cloud_nte.game.agent.model import ChatRequest
from cloud_nte.game.agent.providers import AgentProfile, Decision, make_provider
from cloud_nte.game.agent.som import build_som_map, render_som_image
from cloud_nte.game.agent.tools import build_registry
from cloud_nte.game.agent.tools.registry import Hud, ToolContext
from cloud_nte.game.common.visual import GameFrame
from tests.test_agent_session import fake_game, fake_provider, launch, pending


def reading(*items):
    return dict(
        texts=[s for s, *_ in items],
        scores=[score for _, score, *_ in items],
        boxes=[[[x, y], [x + 60, y], [x + 60, y + 20], [x, y + 20]] for _, _, x, y in items],
    )


def decode(data):
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def native(secret=255):
    image = np.full((1080, 1920, 3), 123, np.uint8)
    image[1026:] = secret
    image[853:, :442] = secret
    return image


def test_mask_before_full_ocr_render_and_stable_numbering():
    items = [
        ("地图", 0.92, 1100, 200),
        ("背包", 0.93, 500, 200),
        ("地图", 0.85, 1101, 201),
        ("菜单", 0.99, 1450, 100),
        ("低分", 0.79, 600, 60),
        ("UID", 0.99, 1720, 1040),
        ("聊天", 0.98, 100, 900),
    ]
    pixels = native()
    vision = Mock()
    vision.text.side_effect = [reading(*items), reading(*reversed(items))]
    first = build_som_map(pixels, vision)
    second = build_som_map(native(17), vision)
    assert first == second
    for call in vision.text.call_args_list:
        image = call.args[0]
        assert image.shape == pixels.shape and image[1026:].max() == image[853:, :442].max() == 0
    assert pixels[-1, -1, 0] == pixels[920, 100, 0] == 255
    assert [(m.id, m.text) for m in first.marks] == [(1, "菜单"), (2, "背包"), (3, "地图")]
    assert first.lookup(3).score == 0.92 and first.lookup(4) is None
    legend = json.loads(json.dumps(first.legend()))
    assert set(legend[1]) == {"id", "text", "box", "center"}
    assert legend[1]["center"] == pytest.approx([530 / 1920, 210 / 1080], abs=1e-6)
    jpeg = render_som_image(pixels, first)
    assert jpeg == render_som_image(native(42), second)
    decoded = decode(jpeg)
    assert decoded.shape == (720, 1280, 3)
    assert decoded[-20:].max() < 5 and decoded[630, 50].max() < 5
    assert decoded[110:160, 280:390].max() > 200


def test_limit_prefers_high_confidence_and_keeps_distinct_matching_labels():
    vision = Mock()
    vision.text.return_value = reading(*[("地图", 0.81 + i / 200, i * 70, 100) for i in range(27)])
    som = build_som_map(native(), vision)
    assert [m.id for m in som.marks] == list(range(1, 25))
    assert [som.marks[0].score, som.marks[-1].score] == pytest.approx([0.825, 0.94])


@pytest.mark.parametrize("change", [False, True])
async def test_mark_uses_moderate_policy_and_rechecks_exact_label_after_approval(change):
    game, ctl = fake_game()
    game.vision = Mock()
    game.vision.text.return_value = reading(("地图", 0.96, 290, 170))
    provider = fake_provider(
        Decision(tool_name="click_mark", tool_args=dict(mark_id=1, button="right"))
    )
    task = await launch(game, ctl, provider, mode="copilot", steps=1)
    approval = await pending(ctl)
    assert ctl.overlay[1]["crosshair"] and ctl.overlay[0]["label"] == "[1] 地图"
    assert '"som": [{"id": 1, "text": "地图"' in provider.decide.await_args.kwargs["prompt"]
    if change:
        game.vision.text.return_value = reading(("确认购买", 0.97, 290, 170))
    await ctl.dispatch(dict(type="agent_approval", approval_id=approval, approved=True))
    reason = await task
    mouse = game.browser.page.mouse
    if change:
        assert "已丢弃" in reason
        mouse.down.assert_not_awaited()
    else:
        mouse.move.assert_awaited_once_with(319.5, 179.5)
        mouse.down.assert_awaited_once_with(button="right")
        mouse.up.assert_awaited_once_with(button="right")


async def test_mark_risk_escalates_in_auto_and_bad_id_never_clicks():
    game, ctl = fake_game()
    game.vision = Mock()
    game.vision.text.return_value = reading(("立 即 领 取", 0.99, 150, 30))
    provider = fake_provider(Decision(tool_name="click_mark", tool_args={"mark_id": 1}))
    task = await launch(game, ctl, provider, mode="auto_play", steps=1)
    approval = await pending(ctl)
    assert "敏感" in ctl.agent_session.messages[-1]["text"]
    await ctl.dispatch(dict(type="agent_approval", approval_id=approval, approved=False))
    await task
    ctx = ToolContext(game, ctl, Hud("world", game.current or await game.frame(fresh=True)))
    assert not (await build_registry().execute("click_mark", {"mark_id": 2}, ctx, "auto_play")).ok
    game.browser.page.mouse.down.assert_not_awaited()


async def test_zoom_masks_before_native_crop_ocr_then_caps_jpeg_only():
    game, ctl = fake_game()
    game.vision = Mock()
    game.vision.text.return_value = reading(
        ("目标", 0.98, 600, 24), ("私聊", 0.99, 40, 55), ("UID", 0.97, 670, 212)
    )
    frame = GameFrame(native(), b"", 1920, 1080, time.monotonic())
    ctx = ToolContext(game, ctl, Hud("menu", frame))
    args = dict(x=0.0, y=0.75, w=0.5, h=0.25, label="核对")
    result = await build_registry().execute("zoom_inspect", args, ctx, "suggest")
    assert result.ok and not result.mutated and result.overlay_shapes[0]["label"] == "核对"
    crop = game.vision.text.call_args.args[0]
    assert game.vision.text.call_args.kwargs == {"keep_scale": True}
    assert crop.shape == (270, 960, 3) and crop[43:, :442].max() == crop[216:].max() == 0
    assert crop[42, 0].min() == 123 and crop[215, 442].min() == 123
    assert result.data["native_size"] == [960, 270] and result.data["texts"] == ["目标"]
    (jpeg,) = ctx.extra_images
    assert decode(jpeg).shape == (216, 768, 3)
    assert decode(jpeg)[-20:].max() < 5 and decode(jpeg)[80, 20].max() < 5
    assert not game.browser.input.mock_calls


@pytest.mark.parametrize("use_som", [False, True])
async def test_crop_sent_once_not_serialized_or_reused(use_som):
    game, ctl = fake_game()
    game.vision = Mock()
    game.vision.text.return_value = reading(("地图", 0.99, 60, 20))
    provider = fake_provider(
        Decision(tool_name="zoom_inspect", tool_args=dict(x=0.0, y=0.0, w=0.25, h=0.5)),
        Decision(tool_name="read_hud_state"),
        Decision("完成"),
    )
    request = ChatRequest(goal="核对", use_som=use_som)
    assert "回复" in await ctl.agent_session.run(game, request, provider=provider)
    first, second, third = [c.kwargs for c in provider.decide.await_args_list]
    assert ("地图" in first["prompt"]) is use_som
    assert game.vision.text.call_count == (4 if use_som else 1)
    assert "extra_images" not in first and "extra_images" not in third
    (crop,) = second["extra_images"]
    assert decode(crop).shape == (180, 160, 3)
    assert base64.b64encode(crop).decode() not in json.dumps(ctl.agent_session.messages)


@pytest.mark.parametrize("kind", ["openai", "anthropic", "gemini"])
async def test_serializes_full_then_supplemental_images(kind):
    def respond(request):
        body = json.loads(request.content)
        if kind == "gemini":
            blocks = body["contents"][0]["parts"]
            images = [b["inlineData"]["data"] for b in blocks[1:]]
            result = dict(
                candidates=[dict(finishReason="STOP", content=dict(parts=[dict(text="ok")]))]
            )
        elif kind == "anthropic":
            blocks = body["messages"][0]["content"]
            images = [b["source"]["data"] for b in blocks[1:] if b["type"] == "image"]
            result = dict(stop_reason="end_turn", content=[dict(type="text", text="ok")])
        else:
            blocks = body["messages"][0]["content"]
            images = [b["image_url"]["url"].split(",")[1] for b in blocks[1:]]
            result = dict(choices=[dict(finish_reason="stop", message=dict(content="ok"))])
        assert blocks[0]["text"] == "test"
        assert [base64.b64decode(s) for s in images] == [b"full", b"crop1", b"crop2"]
        return httpx.Response(200, json=result)

    profile = AgentProfile("http://localhost:9999/v1", "fake", "", kind=kind)
    provider = make_provider(profile, transport=httpx.MockTransport(respond))
    result = await provider.decide(
        prompt="test", jpeg=b"full", tools=[], extra_images=[b"crop1", b"crop2"]
    )
    assert result.text == "ok"
