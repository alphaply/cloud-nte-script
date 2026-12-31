import base64
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image
from pydantic import ValidationError

from cloud_nte.game.common.visual import GameFrame, TextHit, load_template
from cloud_nte.game.modules.gifts import gifts
from cloud_nte.planning.routine import GiftTarget, RoutineConfig
from cloud_nte.runtime.browser import TaskError


def label(text, x=.811, y=.771, score=.96):
    return TextHit(text, score, x, y, .024, .02)


def phone_game(*rows):
    return SimpleNamespace(
        phone=AsyncMock(), tap=AsyncMock(), find=AsyncMock(return_value=None),
        texts=AsyncMock(side_effect=rows), wait_text=AsyncMock(), click_text=AsyncMock(),
    )


@pytest.mark.parametrize("entry", [label("羁 遇"), label("霸遇", .78, score=.75),
                                   label("霸遇", .84, score=.75)])
async def test_phone_gift_entry_uses_ocr_center_and_checks_destination(entry):
    row = [label("编队", .88, entry.y+.015, .75), entry, label("集市", .747, entry.y-.015, .75)]
    if "羁" in entry.text:
        row = [label("霸遇"), entry]
    game = phone_game(row)
    await gifts.open_gifts(game)
    game.phone.assert_awaited_once()
    game.texts.assert_awaited_once_with((.72, .747, .24, .05), fresh=True)
    game.tap.assert_awaited_once_with(entry.x, entry.y, settle=1.5)
    assert [c.args[0] for c in game.wait_text.await_args_list] == ["好感度", "角色喜爱"]
    game.click_text.assert_awaited_once_with("赠礼", (.74, .06, .12, .09))


@pytest.mark.parametrize("case", [
    "no_left", "no_right", "reversed", "wrong_left_row", "wrong_right_row", "outside_left",
    "outside_right", "low_center", "low_left", "low_right", "duplicate", "duplicate_exact",
    "exact_low", "one_character", "similar", "substring", "different_page", "intervening",
])
async def test_unconfirmed_phone_row_uses_one_deadline_and_never_taps(monkeypatch, case):
    row = [label("集市", .75), label("霸遇"), label("编队", .88)]
    if case == "no_left":
        row.pop(0)
    elif case == "no_right":
        row.pop()
    elif case == "reversed":
        row = [label("集市", .87), row[1], label("编队", .75)]
    elif case.startswith("wrong"):
        i = 0 if "left" in case else 2
        row[i] = label(row[i].text, row[i].x, .787)
    elif case.startswith("outside"):
        row[1] = label("霸遇", .779 if "left" in case else .841)
    elif case.startswith("low"):
        i = ["low_left", "low_center", "low_right"].index(case)
        row[i] = label(row[i].text, row[i].x, score=.749)
    elif case == "duplicate":
        row.append(label("霸遇", .82))
    elif case == "duplicate_exact":
        row = [label("羁遇"), label("羁遇", .82)]
    elif case == "exact_low":
        row[1] = label("羁遇", score=.74)
    elif case == "different_page":
        row = [label("背包"), label("霸遇")]
    elif case == "intervening":
        row.append(label("活动", .795))
    else:
        row[1] = label({"one_character": "遇", "similar": "羁通", "substring": "霸遇入口"}[case])
    now = 0

    async def sleep(delay):
        nonlocal now
        now += delay

    monkeypatch.setattr(gifts, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=sleep))
    game = phone_game()
    game.ctx = SimpleNamespace(ocr_profile="low_cpu")
    game.texts = AsyncMock(return_value=[*row, label("不应出现在详情中的无关文字", .93)])
    with pytest.raises(TaskError) as error:
        await gifts.open_gifts(game)
    assert now == 35 and error.value.code == "game_page_not_recognized"
    assert error.value.details["expected_text"] == "羁遇"
    assert "不应出现" not in str(error.value.details)
    assert error.value.details["entry_row"][0]["score"] == row[0].score
    game.tap.assert_not_awaited()
    game.click_text.assert_not_awaited()


@pytest.mark.parametrize("confirmed", [True, False])
async def test_gift_retry_requires_a_new_complete_row(monkeypatch, confirmed):
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    second = [label("集市", .751), label("霸遇", .819)]
    if confirmed:
        second.append(label("编队", .881))
    game = phone_game([label("霸遇")], [label("羁遇")], second)
    timeout = TaskError("game_page_not_recognized", "好感度")
    game.wait_text.side_effect = [timeout, True, True]
    if confirmed:
        await gifts.open_gifts(game)
        assert [call.args[0] for call in game.tap.await_args_list] == [.811, .819]
    else:
        with pytest.raises(TaskError) as err:
            await gifts.open_gifts(game)
        assert err.value is timeout
        assert [h["text"] for h in timeout.details["entry_row"]] == ["集市", "霸遇"]
        game.tap.assert_awaited_once()
        game.click_text.assert_not_awaited()
    assert game.texts.await_count == 3


@pytest.mark.parametrize("case", ["reuse", "reserve", "lost", "drift", "batch", "stock", "rare"])
async def test_three_gifts_only_rescan_on_invalid_selection(monkeypatch, case):
    from cloud_nte.game.modules.gifts import gift_batch

    game = SimpleNamespace(
        frame=AsyncMock(),
        ctx=Mock(),
        capture_evidence=AsyncMock(),
        tap=AsyncMock(),
        wait_text=AsyncMock(),
        find=AsyncMock(return_value=None),
    )
    for action in ("open_gifts", "select_character", "reset_inventory"):
        monkeypatch.setattr(gifts, action, AsyncMock())
    monkeypatch.setattr(gifts, "affection_level", AsyncMock(return_value=6))
    game.current = object()
    reuse = iter([case != "lost", True])
    monkeypatch.setattr(gifts, "selection_visible", lambda frame, slot: frame is game.current or next(reuse))
    monkeypatch.setattr(gifts, "current_character", AsyncMock(return_value="早雾"))
    batch = AsyncMock(return_value=None)
    monkeypatch.setattr(gift_batch, "try_batch", batch)

    def counters(sent):
        return {"special": False, "daily": 10 - sent, "character": 3 - sent}

    stock = 9 if case == "reserve" else 105
    switch_after = 2 if case == "reserve" else 1
    scan = AsyncMock(
        side_effect=[
            (2, counters(0), stock),
            (4, counters(switch_after), 50),
        ]
    )
    monkeypatch.setattr(gifts, "select_liked_normal", scan)
    monkeypatch.setattr(gifts, "select_gift", AsyncMock(return_value=counters(0)))
    inventory = AsyncMock()
    monkeypatch.setattr(gifts, "inventory_quantity", inventory)
    after = [1, 1, 2, 3] if case == "rare" else [1, 2, 3]
    readings = [counters(n) for pair in zip([0, *after[:-1]], after) for n in pair]
    monkeypatch.setattr(gifts, "selected_counters", AsyncMock(side_effect=readings))
    monkeypatch.setattr(
        gifts, "decline_rare_gift", AsyncMock(side_effect=[False, case == "rare", False, False])
    )
    target = GiftTarget(
        character="早雾", count=3, inventory_reserve=7, prefer_batch=case == "batch"
    )
    result = await gifts.gifts(game, RoutineConfig(gifts=[target]))
    receipts = result.details["gifts_sent"]
    assert [r["daily_after"] for r in receipts] == [9, 8, 7]
    assert [r["character_after"] for r in receipts] == [2, 1, 0]
    assert scan.await_count == (1 if case in {"reuse", "batch", "drift", "stock"} else 2)
    assert batch.await_count == int(case == "batch")
    gifts.select_character.assert_awaited_once()
    gifts.current_character.assert_not_awaited()
    inventory.assert_not_awaited()
    if scan.await_count == 1:
        assert [r["inventory_before"] for r in receipts] == [105, 104, 103]
    else:
        assert [r["gift_slot"] for r in receipts] == [2] * switch_after + [4] * (3 - switch_after)
    if case == "rare":
        assert scan.await_args.kwargs["excluded_slots"] == {2}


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


def test_known_character_shorthand_shares_the_same_daily_limit():
    assert GiftTarget(character=" 明音 ").character == "明音凛"
    assert GiftTarget(character="明").character == "明"
    with pytest.raises(ValidationError):
        RoutineConfig(
            gifts=[
                GiftTarget(character="明音", count=2),
                GiftTarget(character="明音凛", count=2),
            ]
        )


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
    before = {"special": False, "daily": 5, "character": 3}
    monkeypatch.setattr(
        gifts,
        "selected_counters",
        AsyncMock(side_effect=[before, {"special": False, "daily": daily, "character": character}]),
    )
    monkeypatch.setattr(gifts, "current_character", AsyncMock(return_value="A"))
    monkeypatch.setattr(gifts, "time", SimpleNamespace(monotonic=iter([0, 0, 20]).__next__))
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(tap=AsyncMock(), wait_text=AsyncMock(), find=AsyncMock(return_value=None))
    target = GiftTarget(character="A", gift="B")
    if confirmed:
        receipt = await gifts.give_once(game, target, before)
        assert receipt["verified"] and receipt["daily_after"] == 4
    else:
        with pytest.raises(TaskError, match="停止重复赠送"):
            await gifts.give_once(game, target, before)
    game.wait_text.assert_awaited_once_with("赠送3/3", gifts.SEND)
    game.tap.assert_awaited_once()


async def test_rare_gift_confirmation_is_cancelled_and_unspent_before_reselection(monkeypatch):
    before = {"special": False, "daily": 4, "character": 1}
    game = SimpleNamespace(tap=AsyncMock(), click_text=AsyncMock(), find=AsyncMock(return_value=True), wait_text=AsyncMock(),
                           capture_evidence=AsyncMock())
    monkeypatch.setattr(gifts, "selected_counters", AsyncMock(return_value=before))
    monkeypatch.setattr(gifts, "current_character", AsyncMock(return_value="薄荷"))
    confirm = AsyncMock()
    monkeypatch.setattr(gifts, "confirm_gift_debit", confirm)
    with pytest.raises(TaskError) as failure:
        await gifts.give_once(game, GiftTarget(character="薄荷"), before)
    assert failure.value.code == "gift_rare_prompt"
    game.wait_text.assert_any_await("赠送1/3", gifts.SEND)
    game.tap.assert_awaited_once()
    assert [call.args[0] for call in game.click_text.await_args_list] == ["取消"]
    confirm.assert_not_awaited()


@pytest.mark.parametrize("remaining,accepted", [(30, True), (7, False), (None, False)])
async def test_automatic_choice_excludes_special_and_falls_back_to_ordinary(
    monkeypatch, remaining, accepted
):
    target = GiftTarget(character="早雾", selection="liked_normal", inventory_reserve=7)
    monkeypatch.setattr(
        gifts, "inventory_quantity", AsyncMock(side_effect=[100, 80, remaining, None, 0])
    )
    monkeypatch.setattr(
        gifts, "liked_gift", AsyncMock(side_effect=lambda game, slot: slot in {0, 2})
    )
    counters = {"special": False, "daily": 10, "character": 3}
    select = AsyncMock(side_effect=[{"special": True}, counters, counters])
    monkeypatch.setattr(gifts, "select_gift", select)
    game = SimpleNamespace(frame=AsyncMock(), click_text=AsyncMock())
    result = await gifts.select_liked_normal(game, target)
    assert result == ((2, counters, remaining) if accepted else (1, counters, 80))
    assert [call.args[1] for call in select.await_args_list] == ([0, 2] if accepted else [0, 1])
    game.click_text.assert_not_awaited()


async def test_displayed_preference_order_wins_over_larger_inventory(monkeypatch):
    target = GiftTarget(character="早雾", selection="liked_normal")
    monkeypatch.setattr(gifts, "inventory_quantity", AsyncMock(side_effect=[5, 100, 0, 0, 0, 5]))
    monkeypatch.setattr(gifts, "liked_gift", AsyncMock(return_value=True))
    counters = {"special": False, "daily": 10, "character": 3}
    selected = AsyncMock(return_value=counters)
    monkeypatch.setattr(gifts, "select_gift", selected)
    result = await gifts.select_liked_normal(SimpleNamespace(frame=AsyncMock()), target)
    assert result == (0, counters, 5)
    assert selected.await_args.args[1] == 0


@pytest.mark.parametrize("skip_max", [True, False])
async def test_max_affection_is_skipped_even_with_legacy_opt_out(monkeypatch, skip_max):
    from unittest.mock import Mock

    monkeypatch.setattr(gifts, "open_gifts", AsyncMock())
    monkeypatch.setattr(gifts, "select_character", AsyncMock())
    monkeypatch.setattr(gifts, "reset_inventory", AsyncMock())
    monkeypatch.setattr(gifts, "affection_level", AsyncMock(return_value=10))
    monkeypatch.setattr(
        gifts,
        "select_liked_normal",
        AsyncMock(return_value=(2, {"special": False, "daily": 10, "character": 3}, 12)),
    )
    send = AsyncMock(return_value={"verified": True, "count": 1})
    monkeypatch.setattr(gifts, "give_once", send)
    game = SimpleNamespace(capture_evidence=AsyncMock(), ctx=SimpleNamespace(emit=Mock()))
    result = await gifts.gifts(
        game,
        RoutineConfig(
            gifts=[
                GiftTarget(character="早雾", selection="liked_normal", skip_max_affection=skip_max)
            ]
        ),
    )
    assert result.status == "skipped" and result.verified
    assert "早雾 已满级" in result.message
    send.assert_not_awaited()


async def test_repeated_auto_run_does_not_send_past_the_daily_target(monkeypatch):
    monkeypatch.setattr(gifts, "open_gifts", AsyncMock())
    monkeypatch.setattr(gifts, "select_character", AsyncMock())
    monkeypatch.setattr(gifts, "reset_inventory", AsyncMock())
    monkeypatch.setattr(gifts, "affection_level", AsyncMock(return_value=4))
    monkeypatch.setattr(
        gifts,
        "select_liked_normal",
        AsyncMock(return_value=(1, {"special": False, "daily": 9, "character": 2}, 30)),
    )
    send = AsyncMock()
    monkeypatch.setattr(gifts, "give_once", send)
    result = await gifts.gifts(
        SimpleNamespace(capture_evidence=AsyncMock()),
        RoutineConfig(gifts=[GiftTarget(character="早雾", selection="liked_normal", count=1)]),
    )
    assert result.status == "skipped" and result.verified
    send.assert_not_awaited()


@pytest.mark.parametrize("scale", [1, 2 / 3])
async def test_preference_badge_is_local_to_its_gift_card(scale):
    import cv2
    import numpy as np

    from cloud_nte.game.common.visual import GameFrame, VisualGame

    pixels = np.zeros((1080, 1920, 3), np.uint8)
    icon = load_template(Path("src/cloud_nte/game/assets/gift_liked.png"))
    h, w = icon.shape[:2]
    pixels[486 : 486 + h, 1100 : 1100 + w] = icon
    pixels = cv2.resize(pixels, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    height, width = pixels.shape[:2]
    game = object.__new__(VisualGame)
    game.frame = AsyncMock(return_value=GameFrame(pixels, b"", width, height, 0))
    assert await gifts.liked_gift(game, 0)
    assert not await gifts.liked_gift(game, 1)


@pytest.mark.parametrize("scale", [1, 2 / 3])
@pytest.mark.parametrize("offset", [0, 74])
def test_scrolled_portraits_use_visible_centers_instead_of_fixed_row_gaps(scale, offset):
    import cv2
    import numpy as np

    strip = load_template(Path("tests/fixtures/gift_sidebar.png"))
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    pixels[120 + offset : 930, 1750:1900] = strip[: 810 - offset]
    pixels = cv2.resize(pixels, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    h, w = pixels.shape[:2]
    found = gifts.avatar_centers(SimpleNamespace(pixels=pixels, width=w, height=h))
    expected = [190, 350, 512, 670, 828] if not offset else [264, 424, 586, 744]
    assert len(found) == len(expected)
    for (x, y), wanted in zip(found, expected):
        assert abs(x * 1920 - 1826) < 6
        assert abs(y * 1080 - wanted) < 6


async def test_character_search_skips_unrelated_unreadable_names_and_checks_all_new_rows(
    monkeypatch,
):
    unreadable = TaskError("gift_character_unreadable", "unknown name")
    monkeypatch.setattr(
        gifts,
        "current_character",
        AsyncMock(
            side_effect=[
                unreadable,
                "初始",
                "A",
                "B",
                "C",
                "D",
                "E",
                "F",
                unreadable,
                "浔",
                "浔",
                "黑羽",
                "黑羽",
            ]
        ),
    )
    points = [(0.95, y) for y in [0.2, 0.35, 0.5, 0.65, 0.8]]
    monkeypatch.setattr(gifts, "avatar_centers", lambda _: points)
    game = SimpleNamespace(drag=AsyncMock(), tap=AsyncMock(), frame=AsyncMock())
    assert await gifts.select_character(game, "黑羽") == "黑羽"
    assert game.tap.await_count == 8
    assert game.tap.await_args.args == points[2]


@pytest.mark.parametrize("second_mismatch", [False, True])
async def test_drift_before_send_reselects_once(monkeypatch, second_mismatch):
    from unittest.mock import Mock

    select = AsyncMock()
    monkeypatch.setattr(gifts, "open_gifts", AsyncMock())
    monkeypatch.setattr(gifts, "select_character", select)
    monkeypatch.setattr(gifts, "reset_inventory", AsyncMock())
    monkeypatch.setattr(gifts, "affection_level", AsyncMock(return_value=5))
    drift = TaskError("gift_character_changed", "当前读到浔")
    available = (1, {"special": False, "daily": 10, "character": 3}, 8)
    monkeypatch.setattr(gifts, "select_liked_normal", AsyncMock(side_effect=[
        drift, drift if second_mismatch else available, (1, dict(available[1], daily=9), 7),
    ]))
    send = AsyncMock(side_effect=[{"count": 1, "daily_after": n} for n in (9, 8)])
    monkeypatch.setattr(gifts, "give_once", send)
    game = SimpleNamespace(ctx=Mock(), capture_evidence=AsyncMock())
    config = RoutineConfig(gifts=[GiftTarget(character=name) for name in ("早雾", "伊洛伊")])
    if second_mismatch:
        with pytest.raises(TaskError, match="当前读到浔"):
            await gifts.gifts(game, config)
        send.assert_not_awaited()
    else:
        result = await gifts.gifts(game, config)
        assert result.status == "succeeded"
        assert [call.args[1].character for call in send.await_args_list] == ["早雾", "伊洛伊"]
    assert [call.args[1] for call in select.await_args_list][:2] == ["早雾", "早雾"]


async def test_automatic_recipients_stop_at_level_ten_and_daily_limit(monkeypatch):
    from unittest.mock import Mock

    game = SimpleNamespace(frame=AsyncMock(), drag=AsyncMock(), tap=AsyncMock(), capture_evidence=AsyncMock(),
                           ctx=SimpleNamespace(emit=Mock()))
    monkeypatch.setattr(gifts, "open_gifts", AsyncMock())
    monkeypatch.setattr(gifts, "avatar_centers", lambda frame: [(0.95, y) for y in (.2, .35, .5, .65)])
    monkeypatch.setattr(gifts, "read_portrait", AsyncMock(side_effect=["A", "B", "C"]))
    monkeypatch.setattr(gifts, "affection_level", AsyncMock(side_effect=[10, 9, 10, 8]))
    monkeypatch.setattr(gifts, "reset_inventory", AsyncMock())
    monkeypatch.setattr(gifts, "select_liked_normal", AsyncMock(side_effect=[
        (0, {"special": False, "daily": n, "character": 3}, 9) for n in (2, 1)
    ]))
    send = AsyncMock(side_effect=[{"count": 1, "daily_after": n} for n in (1, 0)])
    monkeypatch.setattr(gifts, "give_once", send)
    result = await gifts.gifts(game, RoutineConfig(auto_gift_recipients=True))
    assert [call.args[1].character for call in send.await_args_list] == ["B", "C"]
    assert game.tap.await_count == 3
    assert result.verified and [row["character"] for row in result.details["skipped_gifts"]] == ["A", "B"]


@pytest.mark.parametrize("empty", [True, False])
async def test_priority_then_top_up_excludes_named_roles_and_stops_on_empty_stock(monkeypatch, empty):
    from unittest.mock import Mock

    game = SimpleNamespace(ctx=Mock(), frame=AsyncMock(), drag=AsyncMock(), tap=AsyncMock(),
                           capture_evidence=AsyncMock())
    for action in ("open_gifts", "select_character", "reset_inventory"):
        monkeypatch.setattr(gifts, action, AsyncMock())
    monkeypatch.setattr(gifts, "avatar_centers", lambda _: [(.95, .2), (.95, .4), (.95, .6)])
    monkeypatch.setattr(gifts, "read_portrait", AsyncMock(side_effect=["甲", "乙", "丙"]))
    monkeypatch.setattr(gifts, "affection_level", AsyncMock(side_effect=[10, 4, 5]))
    available = [(1, {"special": False, "daily": n, "character": 3}, 12) for n in (2, 1)]
    monkeypatch.setattr(gifts, "select_liked_normal", AsyncMock(side_effect=[None] if empty else available))
    send = AsyncMock(side_effect=[{"count": 1, "daily_after": n} for n in (1, 0)])
    monkeypatch.setattr(gifts, "give_once", send)
    result = await gifts.gifts(game, RoutineConfig(auto_gift_recipients=True,
        gifts=[GiftTarget(character="甲"), GiftTarget(character="乙")]))
    assert "甲 已满级" in result.message
    if empty:
        assert "没有可确认库存" in result.message
        send.assert_not_awaited()
        game.tap.assert_not_awaited()
    else:
        assert [call.args[1].character for call in send.await_args_list] == ["乙", "丙"]
        assert "10/10" in result.message and result.details["daily_remaining"] == 0


async def test_unreadable_affection_is_optional_and_name_needs_only_one_match(monkeypatch):
    monkeypatch.setattr(gifts.asyncio, "sleep", AsyncMock())
    game = SimpleNamespace(texts=AsyncMock(side_effect=[[], [], [], [], [], [SimpleNamespace(text="早雾", score=.80)]]))
    assert await gifts.affection_level(game) is None
    assert await gifts.select_character(game, "早雾") == "早雾"
    assert game.texts.await_count == 6


@pytest.mark.parametrize("known", [False, True])
async def test_gift_transition_requires_exact_title_and_passive_hint(known):
    game = SimpleNamespace(find=AsyncMock(side_effect=[SimpleNamespace(y=.84), known, None]),
                           tap=AsyncMock(), wait_text=AsyncMock())
    if known:
        await gifts.settle_gift_transition(game)
        game.tap.assert_awaited_once_with(.36, .84 - .06, settle=.65)
        game.wait_text.assert_awaited_once()
    else:
        with pytest.raises(TaskError, match="未知弹窗"):
            await gifts.settle_gift_transition(game)
        game.tap.assert_not_awaited()


async def test_gift_unchanged_preserves_screenshot_without_replaying(monkeypatch):
    before = {"special": False, "daily": 6, "character": 2}
    monkeypatch.setattr(gifts, "selected_counters", AsyncMock(return_value=before))
    monkeypatch.setattr(gifts, "time", SimpleNamespace(monotonic=iter([0, 0, 20]).__next__))
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    game = SimpleNamespace(tap=AsyncMock(), wait_text=AsyncMock(), find=AsyncMock(return_value=None),
                           capture_evidence=AsyncMock(return_value="debit.png"))
    with pytest.raises(TaskError) as exc:
        await gifts.give_once(game, GiftTarget(character="浔"), before)
    assert exc.value.code == "gift_debit_unconfirmed"
    assert exc.value.details["unchanged"] and exc.value.details["debit_screenshot"] == "debit.png"
    game.tap.assert_awaited_once()
    assert game.tap.await_args.kwargs["press_ms"] >= 140


@pytest.mark.parametrize(
    "case",
    [
        "retry", "limit", "debit", "late", "daily", "character", "unreadable", "special",
        "stock", "stock_unknown", "name", "slot", "icon", "covered", "disabled", "stale",
        "frozen", "missing_likes", "final_changed", "passive",
    ],
)
async def test_single_gift_retry_requires_continuously_unchanged_selection(monkeypatch, case):
    """九原, slot 2, last daily gift. Any transient ambiguity vetoes the retry."""
    np = pytest.importorskip("numpy")
    now = 0
    captures = -1
    before = dict(special=False, daily=1, character=3)
    target = GiftTarget(character="九原")
    game = SimpleNamespace(ctx=Mock(ocr_profile="balanced"), tap=AsyncMock(),
                           capture_evidence=AsyncMock(return_value="last.png"))

    def hit(text, x=.654, y=.786):
        return TextHit(text, .99, x, y, .05, .025)

    def capture():
        nonlocal captures
        captures += 1
        # One bad read followed by a return to the original values must still block.
        fault = case if captures == 2 else None
        if captures == 3 and case == "final_changed":
            fault = "stock"
        pixels = np.zeros((540, 960, 3), dtype=np.uint8)
        x, y, _, _ = gifts.gift_region(3 if fault == "slot" else 2)
        x, y = round(x * 960), round(y * 540)
        pixels[y + 1:y + 4, x + 6:x + 50] = (145, 90, 245)
        pixels[y + 12:y + 40, x + 9:x + 32] = 38 if fault == "icon" else 201
        if fault != "disabled":
            pixels[421:429, 610:645] = 255
        game.current = GameFrame(
            pixels, b"", 960, 540, now, video_frames=captures - int(fault == "frozen"),
            stale=fault == "stale",
        )
        game.fault = fault

    def texts(region, *, fresh=False):
        if fresh:
            capture()
        fault = game.fault
        debit = (
            (case == "debit" and captures >= 1)
            or (case == "late" and captures >= 3)
            or (case == "retry" and game.tap.await_count == 2)
        )
        if region == gifts.SELECTED_INFO:
            if fault == "unreadable":
                return []
            if fault == "special":
                return [hit("不进入每日赠礼次数限制")]
            return [hit(f"今日还能赠送{0 if debit or fault == 'daily' else 1}次礼物")]
        if region == gifts.SEND:
            return [hit(f"赠送{2 if debit or fault == 'character' else 3}/3", .652 if captures else .654)]
        if region == gifts.NAME:
            return [hit("浔" if fault == "name" else "九原")]
        if region[0] == .36:
            return [hit("提示")] if fault == "covered" else []
        assert .68 < region[0] < .70
        return [] if fault == "stock_unknown" else [hit("0" if fault == "stock" else "1")]

    def find(label, *args, fresh=False, **kwargs):
        if fresh:
            capture()
        if label == "角色喜爱":
            return None if game.fault == "missing_likes" else hit(label)
        return None

    async def sleep(delay):
        nonlocal now
        # Two post-send observations followed by the final fresh read at timeout.
        now += 9 if delay == .5 else delay

    game.wait_text = AsyncMock(return_value=hit("赠送3/3"))
    game.texts, game.find = AsyncMock(side_effect=texts), AsyncMock(side_effect=find)
    monkeypatch.setattr(gifts, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=sleep))
    if case == "passive":
        monkeypatch.setattr(gifts, "settle_gift_transition", AsyncMock(return_value=True))
    capture()
    action = gifts.give_once(game, target, before, slot=2, quantity=1)
    if case in {"retry", "debit", "late"}:
        result = await action
        assert result["verified"] and result["count"] == 1
        assert (result["daily_after"], result["character_after"]) == (0, 2)
        assert result["send_retries"] == int(case == "retry")
    else:
        with pytest.raises(TaskError) as failure:
            await action
        assert failure.value.code == "gift_debit_unconfirmed"
        details = failure.value.details
        assert details["send_retries"] == int(case == "limit")
        assert details["unreadable_reads"] == int(case in {"unreadable", "stale"})
        assert details["debit_screenshot"] == "last.png"
    assert game.tap.await_count == (2 if case in {"retry", "limit"} else 1)
    if game.tap.await_count == 2:
        assert now >= 18
        assert game.tap.await_args.args == (.652, .786)


async def test_gift_stale_or_changed_selection_blocks_send(monkeypatch):
    before = {"special": False, "daily": 7, "character": 3}
    game = SimpleNamespace(
        current=SimpleNamespace(stale=True), wait_text=AsyncMock(), tap=AsyncMock(),
        texts=AsyncMock(side_effect=[
            [], [], [], [SimpleNamespace(text="今日还能赠送6次礼物", score=.98)],
            [SimpleNamespace(text="赠送3/3", score=.98)],
        ]),
    )
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    for stale, code in [(True, "gift_count_unreadable"), (False, "gift_count_changed")]:
        game.current.stale = stale
        with pytest.raises(TaskError) as exc:
            await gifts.give_once(game, GiftTarget(character="浔"), before)
        assert exc.value.code == code
    game.tap.assert_not_awaited()


async def test_gift_waits_for_selected_slot_without_clicking_a_different_one(monkeypatch):
    before = {"special": False, "daily": 7, "character": 3}
    game = SimpleNamespace(current=object(), wait_text=AsyncMock(), tap=AsyncMock())
    monkeypatch.setattr(gifts, "selected_counters", AsyncMock(return_value=before))
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    marker = Mock(return_value=False)
    monkeypatch.setattr(gifts, "selection_visible", marker)
    with pytest.raises(TaskError) as exc:
        await gifts.give_once(game, GiftTarget(character="浔"), before, slot=2)
    assert exc.value.code == "gift_selection_unconfirmed"
    assert marker.call_count == 3
    marker.assert_called_with(game.current, 2)
    game.tap.assert_not_awaited()


async def test_slow_gift_rechecks_late_popup_then_confirms_both_debits_without_resending(monkeypatch):
    before = {"special": False, "daily": 7, "character": 3}
    after = {"special": False, "daily": 6, "character": 2}
    game = SimpleNamespace(
        current=SimpleNamespace(stale=False), ctx=SimpleNamespace(ocr_profile="low_cpu"),
        wait_text=AsyncMock(), tap=AsyncMock(), find=AsyncMock(return_value=None),
    )
    read = AsyncMock(side_effect=[before, before, {**after, "character": 3},
                                  TaskError("gift_count_unreadable", "遮挡"), after])
    monkeypatch.setattr(gifts, "selected_counters", read)
    monkeypatch.setattr(gifts, "time", SimpleNamespace(monotonic=iter([0, 1, 7, 13, 20]).__next__))
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    overlay = AsyncMock()
    monkeypatch.setattr(gifts, "settle_gift_transition", overlay)
    receipt = await gifts.give_once(game, GiftTarget(character="浔"), before)
    assert receipt["daily_after"] == 6 and receipt["character_after"] == 2
    assert read.await_count == 5 and overlay.await_count == 2
    game.tap.assert_awaited_once()


async def test_late_rare_gift_is_cancelled_only_with_unchanged_counters(monkeypatch):
    before = {"special": False, "daily": 7, "character": 3}
    game = SimpleNamespace(wait_text=AsyncMock(), tap=AsyncMock(), find=AsyncMock(return_value=None))
    monkeypatch.setattr(gifts, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    monkeypatch.setattr(gifts, "selected_counters", AsyncMock(return_value=before))
    prompt = AsyncMock(side_effect=[False, True])
    monkeypatch.setattr(gifts, "decline_rare_gift", prompt)
    with pytest.raises(TaskError) as exc:
        await gifts.give_once(game, GiftTarget(character="浔"), before)
    assert exc.value.code == "gift_rare_prompt" and prompt.await_count == 2
    game.tap.assert_awaited_once()
