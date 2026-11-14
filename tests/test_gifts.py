import base64
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from pydantic import ValidationError

from cloud_nte.browser import TaskError
from cloud_nte.game import gifts
from cloud_nte.routine import GiftTarget, RoutineConfig


@pytest.mark.parametrize("daily,character", [(0, 3), (10, 3), (4, 1)])
def test_named_gift_counters(daily, character):
    assert gifts.parse_counters([f"今日还能赠送{daily}次礼物", f"赠送{character}/3"]) == {
        "special": False,
        "daily": daily,
        "character": character,
    }


@pytest.mark.parametrize(
    "texts",
    [
        ["今日还能赠送11次礼物", "赠送3/3"],
        ["今日还能赠送10次礼物", "赠送4/3"],
        ["10", "3/3"],
        ["今日还能赠送10次礼物", "今日还能赠送9次礼物", "赠送3/3"],
    ],
)
def test_ambiguous_gift_counters_stop(texts):
    with pytest.raises(TaskError, match="剩余赠礼次数"):
        gifts.parse_counters(texts)


def test_special_gift_is_blocked_even_with_visible_counter():
    assert gifts.parse_counters(["该礼物为特殊礼物，不进入每日赠礼次数限制", "赠送3/3"])["special"]


def test_template_has_bounded_verified_png_dimensions():
    for size in [(96, 96), (960, 960)]:
        buffer = BytesIO()
        Image.new("RGB", size).save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode()
        if size == (96, 96):
            assert GiftTarget(character="A", gift="B", template_png=encoded).template_png == encoded
        else:
            with pytest.raises(ValidationError):
                GiftTarget(character="A", gift="B", template_png=encoded)
    with pytest.raises(ValidationError):
        GiftTarget(character="A", gift="B", template_png="not an image")


async def test_unconfigured_gifts_do_not_navigate(monkeypatch):
    navigate = AsyncMock()
    monkeypatch.setattr(gifts, "open_gifts", navigate)
    result = await gifts.gifts(SimpleNamespace(), RoutineConfig())
    assert result.status == "skipped"
    navigate.assert_not_awaited()


async def test_max_affection_never_selects_or_sends_a_gift(monkeypatch):
    monkeypatch.setattr(gifts, "open_gifts", AsyncMock())
    monkeypatch.setattr(gifts, "select_character", AsyncMock())
    monkeypatch.setattr(gifts, "affection_level", AsyncMock(return_value=10))
    select = AsyncMock()
    monkeypatch.setattr(gifts, "select_gift", select)
    game = SimpleNamespace(capture_evidence=AsyncMock())
    result = await gifts.gifts(game, RoutineConfig(gifts=[GiftTarget(character="A", gift="B")]))
    assert result.status == "skipped" and result.verified
    select.assert_not_awaited()


@pytest.mark.parametrize("daily,character,confirmed", [(4, 2, True), (4, 3, False), (3, 2, False)])
async def test_send_requires_both_counter_debits_and_is_never_retried(
    monkeypatch, daily, character, confirmed
):
    monkeypatch.setattr(
        gifts,
        "selected_counters",
        AsyncMock(return_value={"special": False, "daily": daily, "character": character}),
    )
    monkeypatch.setattr(gifts, "current_character", AsyncMock(return_value="A"))
    monkeypatch.setattr(gifts, "time", SimpleNamespace(monotonic=iter([0, 0, 20]).__next__))
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(click_text=AsyncMock())
    target = GiftTarget(character="A", gift="B")
    before = {"special": False, "daily": 5, "character": 3}
    if confirmed:
        receipt = await gifts.give_once(game, target, before)
        assert receipt["verified"] and receipt["daily_after"] == 4
    else:
        with pytest.raises(TaskError, match="停止重复赠送"):
            await gifts.give_once(game, target, before)
    assert game.click_text.await_count == 1
