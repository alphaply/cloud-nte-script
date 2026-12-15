from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import GameFrame, TextHit
from cloud_nte.game.modules.gifts import gift_batch, gifts
from cloud_nte.planning.routine import GiftTarget
from cloud_nte.runtime.browser import TaskError


def proposal_frame(*, checked=True, extra=False, different=False, scale=1):
    pixels = np.full((1080, 1920, 3), 210, np.uint8)
    pattern = np.random.default_rng(2).integers(0, 255, (48, 48, 3), dtype=np.uint8)
    reference = cv2.resize(pattern, (96, 96))
    card = cv2.resize(255 - reference if different else reference, (110, 110))
    pixels[584:694, 778:888] = card
    pixels[1015:1033, 841:859] = (80, 40, 40)
    if checked:
        cv2.line(pixels, (843, 1022), (849, 1028), (140, 30, 250), 4)
        cv2.line(pixels, (849, 1028), (857, 1017), (140, 30, 250), 4)
    if extra:
        pixels[584:694, 918:1028] = card
    pixels = cv2.resize(pixels, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    h, w = pixels.shape[:2]
    return GameFrame(pixels, b"", w, h, 0), reference


@pytest.mark.parametrize("scale", [1, 2 / 3])
@pytest.mark.parametrize("kind", ["safe", "unchecked", "extra", "different"])
async def test_batch_proposal_requires_checked_daily_and_only_the_verified_item(scale, kind):
    frame, reference = proposal_frame(
        checked=kind != "unchecked",
        extra=kind == "extra",
        different=kind == "different",
        scale=scale,
    )
    game = SimpleNamespace(
        frame=AsyncMock(return_value=frame),
        texts=AsyncMock(
            return_value=[
                TextHit("2", 0.99, 0.434, 0.655, 0.02, 0.02),
            ]
        ),
    )
    assert await gift_batch.proposal_count(game, reference, 3) == (2 if kind == "safe" else None)


@pytest.mark.parametrize("count,limit", [(3, 2), (4, 3), (1, 3), (2, 1)])
async def test_bulk_proposal_cannot_exceed_remaining_daily_target_or_reserve(count, limit):
    frame, reference = proposal_frame()
    game = SimpleNamespace(
        frame=AsyncMock(return_value=frame),
        texts=AsyncMock(
            return_value=[
                TextHit(str(count), 0.99, 0.434, 0.655, 0.02, 0.02),
            ]
        ),
    )
    assert await gift_batch.proposal_count(game, reference, limit) is None


@pytest.mark.parametrize("proposal", ["valid", "unsafe", "changing", "unconfirmed"])
async def test_batch_submission_is_single_and_fallback_happens_only_before_send(
    monkeypatch, proposal
):
    frame, _ = proposal_frame()
    before = {"special": False, "daily": 10, "character": 3}
    game = SimpleNamespace(
        frame=AsyncMock(return_value=frame),
        click_text=AsyncMock(),
        tap=AsyncMock(),
        find=AsyncMock(side_effect=lambda label, *args, **kwargs: label == "批量赠送"),
        wait_text=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
    )
    monkeypatch.setattr(gift_batch, "daily_checked", lambda _: True)
    monkeypatch.setattr(gift_batch, "close_batch", AsyncMock())
    monkeypatch.setattr(
        gift_batch,
        "proposal_count",
        AsyncMock(
            side_effect=(
                [None] if proposal == "unsafe" else [2, None] if proposal == "changing" else [2, 2]
            )
        ),
    )
    monkeypatch.setattr(gifts, "select_gift", AsyncMock(return_value=before))
    confirm = AsyncMock(return_value={"count": 2, "verified": True})
    if proposal == "unconfirmed":
        confirm.side_effect = TaskError("gift_debit_unconfirmed", "扣减未确认")
    monkeypatch.setattr(gifts, "confirm_gift_debit", confirm)
    call = gift_batch.try_batch(
        game, GiftTarget(character="早雾", inventory_reserve=4), before, 2, 7, 3
    )
    if proposal == "unconfirmed":
        with pytest.raises(TaskError):
            await call
    else:
        result = await call
        assert result == (
            {"count": 2, "verified": True, "delivery": "batch"} if proposal == "valid" else None
        )
    sends = [c for c in game.click_text.await_args_list if c.args[0] == "赠送"]
    assert len(sends) == (1 if proposal in {"valid", "unconfirmed"} else 0)
    if proposal in {"valid", "unconfirmed"}:
        assert confirm.await_args.args[-1] == 2


async def test_reserve_that_allows_one_item_never_opens_bulk_dialog():
    game = SimpleNamespace(click_text=AsyncMock())
    result = await gift_batch.try_batch(
        game,
        GiftTarget(character="早雾", inventory_reserve=4),
        {"special": False, "daily": 10, "character": 3},
        2,
        5,
        3,
    )
    assert result is None
    game.click_text.assert_not_awaited()


@pytest.mark.parametrize("after,confirmed", [((8, 1), True), ((9, 2), False), ((8, 2), False)])
async def test_bulk_receipt_requires_both_exact_count_debits(monkeypatch, after, confirmed):
    monkeypatch.setattr(
        gifts,
        "selected_counters",
        AsyncMock(
            return_value={
                "special": False,
                "daily": after[0],
                "character": after[1],
            }
        ),
    )
    monkeypatch.setattr(gifts, "current_character", AsyncMock(return_value="早雾"))
    monkeypatch.setattr(gifts, "time", SimpleNamespace(monotonic=iter([0, 0, 20]).__next__))
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    call = gifts.confirm_gift_debit(
        SimpleNamespace(),
        GiftTarget(character="早雾"),
        {"special": False, "daily": 10, "character": 3},
        2,
    )
    if confirmed:
        assert (await call)["count"] == 2
    else:
        with pytest.raises(TaskError, match="停止重复赠送"):
            await call


@pytest.mark.parametrize("extra", ["gradient", "saturated", "outline"])
def test_batch_distinguishes_compression_from_additional_icons(extra):
    frame, reference = proposal_frame()
    rest = frame.pixels[580:725, 900:1600]
    rest[:] = np.linspace(170, 215, 700, dtype=np.uint8)[None, :, None]
    if extra == "saturated":
        rest[15:95, 190:280] = (90, 200, 55)
    if extra == "outline":
        cv2.circle(rest, (345, 50), 30, (50, 50, 50), 3)
    assert gift_batch.only_matching_item(frame, reference) == (extra == "gradient")
