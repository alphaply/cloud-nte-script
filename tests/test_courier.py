from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.common.visual import TextHit, load_template
from cloud_nte.game.modules.daily import courier
from cloud_nte.runtime.browser import TaskError


def hit(text):
    return TextHit(text, 0.99, 0.8, 0.85, 0.1, 0.03)


@pytest.mark.parametrize("phase", ["entry", "selected_order"])
async def test_login_conflict_is_not_replaced_by_followup_capture_failure(monkeypatch, phase):
    original = TaskError("account_in_use", "other device active", "waiting_login")
    game = SimpleNamespace(
        capture_evidence=AsyncMock(side_effect=TaskError("no_video", "video gone")),
        texts=AsyncMock(return_value=[hit("图书货运")]),
        frame=AsyncMock(), tap=AsyncMock(),
    )
    if phase == "entry":
        monkeypatch.setattr(courier, "run_courier", AsyncMock(side_effect=original))
    else:
        monkeypatch.setattr(courier, "require_orders", AsyncMock())
        monkeypatch.setattr(courier, "order_stars", Mock(return_value=1))
        monkeypatch.setattr(courier, "selected_order", AsyncMock(side_effect=original))

        async def dispatch(_game):
            return await courier.dispatch_page(_game, set())

        monkeypatch.setattr(courier, "run_courier", dispatch)
    with pytest.raises(TaskError) as error:
        await courier.courier(game)
    assert error.value is original
    assert error.value.status == "waiting_login"
    game.capture_evidence.assert_not_awaited()
    assert game.tap.await_count == (1 if phase == "selected_order" else 0)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("请先亲自完成一次派送", "requires_personal_delivery"),
        ("派遣司机数量已达上限", "dispatch_limit"),
        ("同类订单派遣次数已达上限", "order_limit"),
        ("派遣中", None),
        ("派遣奖励", None),
        ("本周都市活力消耗上限", None),
    ],
)
def test_rejections_distinguish_order_restrictions_from_driver_capacity(text, expected):
    assert courier.dispatch_reason(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("刷新: 1/1", 1),
        ("刷新：0/1", 0),
        ("刷新1/1", None),
        ("刷新:2/1", None),
        ("刷新 100环石", None),
        ("刷新:1/1 消耗10", None),
    ],
)
def test_only_explicit_available_refresh_counter_is_accepted(text, expected):
    assert courier.refresh_allowance(text) == expected


async def test_all_settlement_confirms_a_batch_once_and_counts_orders(monkeypatch):
    monkeypatch.setattr(courier, "require_orders", AsyncMock())
    game = SimpleNamespace(
        frame=AsyncMock(),
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        texts=AsyncMock(return_value=[hit("结算"), hit("结算")]),
        capture_evidence=AsyncMock(),
        find=AsyncMock(return_value=hit("今日派送")),
        ctx=SimpleNamespace(log=Mock()),
    )
    assert await courier.settle_all(game) == 2
    clicks = [call.args[0] for call in game.click_text.await_args_list]
    assert clicks == ["派遣管理", "全部结算", "确认"]


async def test_batch_confirmation_does_not_reopen_management(monkeypatch):
    monkeypatch.setattr(courier, "require_orders", AsyncMock())
    game = SimpleNamespace(
        frame=AsyncMock(),
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        press=AsyncMock(),
        texts=AsyncMock(return_value=[hit("结算")]),
        capture_evidence=AsyncMock(),
        find=AsyncMock(return_value=hit("结算")),
        ctx=SimpleNamespace(log=Mock()),
    )
    assert await courier.settle_all(game) == 1
    assert [call.args[0] for call in game.click_text.await_args_list].count("派遣管理") == 1
    assert [call.args[0] for call in game.click_text.await_args_list].count("全部结算") == 1


@pytest.mark.parametrize("status", ["in_progress", "completed"])
async def test_existing_order_never_submits_again(status, monkeypatch):
    monkeypatch.setattr(courier, "selected_title_matches", AsyncMock(return_value=True))
    game = SimpleNamespace(
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        texts=AsyncMock(return_value=[]),
        find=AsyncMock(
            side_effect=[hit("派遣中")] if status == "in_progress" else [None, hit("已完成")]
        ),
        tap=AsyncMock(),
    )
    assert await courier.selected_order(game, "图书货运") == status
    game.tap.assert_not_awaited()
    assert [c.args[0] for c in game.click_text.await_args_list] == ["派遣司机"]


def test_order_identity_ignores_only_decorative_stars():
    assert courier.order_name("*加急*大型货物运送") == courier.order_name("加急*大型货物运送")
    assert courier.order_name("*加急*大型货物运送") != courier.order_name("大型货物运送")
    assert courier.order_name("医疗物资派送") != courier.order_name("高价值物品派送")


async def test_capacity_limit_never_triggers_refresh(monkeypatch):
    monkeypatch.setattr(courier, "open_leisure", AsyncMock())
    monkeypatch.setattr(courier, "require_orders", AsyncMock())
    monkeypatch.setattr(courier, "settle_all", AsyncMock(return_value=0))
    monkeypatch.setattr(
        courier,
        "dispatch_page",
        AsyncMock(return_value=[{"order": "图书货运", "status": "dispatch_limit"}]),
    )
    game = SimpleNamespace(scroll=AsyncMock(), find=AsyncMock(), tap=AsyncMock())
    result = await courier.courier(game)
    assert result.status == "skipped"
    assert result.details["refreshed"] == 0
    game.find.assert_not_awaited()
    game.tap.assert_not_awaited()


async def test_rejected_order_closes_driver_picker_before_next_order(monkeypatch):
    monkeypatch.setattr(courier, "require_orders", AsyncMock())
    game = SimpleNamespace(
        find=AsyncMock(side_effect=[None, hit("司机列表"), hit("本单预估"), hit("今日派送")]),
        press=AsyncMock(),
    )
    await courier.close_driver_picker(game)
    game.press.assert_awaited_once_with("Escape")
    courier.require_orders.assert_awaited_once_with(game)


async def test_driver_close_retries_only_the_same_verified_picker(monkeypatch):
    monkeypatch.setattr(courier, "require_orders", AsyncMock())
    game = SimpleNamespace(
        find=AsyncMock(side_effect=[None, hit("司机列表"), hit("本单预估")] * 2),
        press=AsyncMock(),
    )
    await courier.close_driver_picker(game)
    assert game.press.await_count == 2
    courier.require_orders.assert_awaited_once_with(game)


@pytest.mark.parametrize("scale", [1, 2 / 3])
@pytest.mark.parametrize("sample,expected", [("one_star", 1), ("three_stars", 3)])
def test_same_name_different_stars_from_headless_replay(scale, sample, expected):
    strip = load_template(Path(__file__).parent / "fixtures/courier" / f"{sample}.png")
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixels[231:261, 128:275] = strip
    pixels = cv2.resize(pixels, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    frame = SimpleNamespace(pixels=pixels, height=pixels.shape[0], width=pixels.shape[1])
    row = TextHit("建材运送", 0.99, 0.11, 203 / 1080, 0.1, 0.03)
    assert courier.order_stars(frame, row) == expected
    clipped = TextHit("建材运送", 0.99, 0.11, 0.725, 0.1, 0.03)
    assert courier.order_stars(frame, clipped) is None


async def test_same_title_orders_with_different_stars_are_both_examined(monkeypatch):
    monkeypatch.setattr(courier, "require_orders", AsyncMock())
    monkeypatch.setattr(courier, "order_stars", lambda frame, h: 1 if h.y < 0.4 else 3)
    monkeypatch.setattr(courier, "selected_order", AsyncMock(side_effect=["unrecognized", "in_progress"]))
    rows = [TextHit("建材运送", 0.99, 0.11, y, 0.1, 0.03) for y in (0.2, 0.5)]
    game = SimpleNamespace(
        texts=AsyncMock(return_value=rows),
        frame=AsyncMock(),
        tap=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
    )
    results = await courier.dispatch_page(game, set())
    assert [row["stars"] for row in results] == [1, 3]
    assert game.tap.await_count == 2


async def test_left_list_completed_badge_skips_clicking_right_panel(monkeypatch):
    monkeypatch.setattr(courier, "require_orders", AsyncMock())
    monkeypatch.setattr(courier, "order_stars", lambda frame, h: 2)
    monkeypatch.setattr(courier, "selected_order", AsyncMock(return_value="dispatched"))
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    # Row 2 (y=0.40) has the green/teal "已完成" badge on the right side of the left card (BGR for teal HSV~85)
    y0, y1 = int((0.40 + 0.040) * 1080), int((0.40 + 0.066) * 1080)
    x0, x1 = int(0.197 * 1920), int(0.234 * 1920)
    pixels[y0:y1, x0:x1] = (180, 220, 60)
    frame = SimpleNamespace(pixels=pixels, height=1080, width=1920)
    rows = [
        TextHit("建材运送", 0.99, 0.11, 0.20, 0.1, 0.03),
        TextHit("食品饮料快送", 0.99, 0.11, 0.40, 0.1, 0.03),
    ]
    game = SimpleNamespace(
        texts=AsyncMock(return_value=rows),
        frame=AsyncMock(return_value=frame),
        tap=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
    )
    results = await courier.dispatch_page(game, set())
    assert results == [
        {"order": "食品饮料快送", "stars": 2, "status": "completed"},
        {"order": "建材运送", "stars": 2, "status": "dispatched"},
    ]
    assert game.tap.await_count == 1
    assert game.tap.await_args_list[0].args == (0.11, 0.20)


async def test_dispatch_limit_still_completes_if_escape_exits_orders_panel(monkeypatch):
    monkeypatch.setattr(courier, "selected_title_matches", AsyncMock(return_value=True))
    monkeypatch.setattr(
        courier,
        "close_driver_picker",
        AsyncMock(side_effect=TaskError("game_page_not_recognized", "left panel")),
    )
    game = SimpleNamespace(
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        texts=AsyncMock(side_effect=[[], [hit("派遣司机数量已达上限")]]),
        find=AsyncMock(side_effect=[None, None, hit("派遣")]),
        tap=AsyncMock(),
    )
    assert await courier.selected_order(game, "救护车服务") == "dispatch_limit"


async def test_require_orders_reopens_courier_panel_if_accidentally_closed(monkeypatch):
    reopened = AsyncMock()
    monkeypatch.setattr(courier, "open_leisure", reopened)
    game = SimpleNamespace(
        ctx=SimpleNamespace(log=Mock()),
        ensure_map=AsyncMock(),
        wait_text=AsyncMock(
            side_effect=[
                TaskError("game_page_not_recognized", "今日派送"),
                None,
                None,
            ]
        ),
    )
    await courier.require_orders(game)
    game.ensure_map.assert_awaited_once()
    reopened.assert_awaited_once_with(game, "同城派送")
    assert game.wait_text.await_count == 3


async def test_left_list_in_progress_duplicate_does_not_skip_same_name_candidate(monkeypatch):
    monkeypatch.setattr(courier, "require_orders", AsyncMock())
    monkeypatch.setattr(courier, "order_stars", lambda frame, h: 3)
    selected = AsyncMock(return_value="dispatched")
    monkeypatch.setattr(courier, "selected_order", selected)
    rows = [
        TextHit("神秘货物运送", 0.99, 0.11, 0.20, 0.1, 0.03),
        TextHit("神秘货物运送", 0.99, 0.11, 0.50, 0.1, 0.03),
        TextHit("派遣中", 0.99, 0.20, 0.54, 0.05, 0.02),
    ]
    game = SimpleNamespace(
        texts=AsyncMock(return_value=rows),
        frame=AsyncMock(return_value=SimpleNamespace()),
        tap=AsyncMock(),
        ctx=SimpleNamespace(log=Mock()),
    )
    results = await courier.dispatch_page(game, set())
    assert {"order": "神秘货物运送", "stars": 3, "status": "in_progress"} in results
    assert {"order": "神秘货物运送", "stars": 3, "status": "dispatched"} in results
    assert game.tap.await_count == 1
    assert game.tap.await_args_list[0].args == (0.11, 0.20)
    assert game.tap.await_args_list[0].kwargs == {"settle": 0.6}


async def test_dispatch_limit_returns_immediately_without_closing_picker(monkeypatch):
    close_picker = AsyncMock()
    monkeypatch.setattr(courier, "selected_title_matches", AsyncMock(return_value=True))
    monkeypatch.setattr(courier, "close_driver_picker", close_picker)
    game = SimpleNamespace(
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        texts=AsyncMock(side_effect=[[], [hit("同时派遣数量已达上限")]]),
        find=AsyncMock(side_effect=[None, None, hit("派遣")]),
        tap=AsyncMock(),
    )
    assert await courier.selected_order(game, "帮派补给品派送") == "dispatch_limit"
    close_picker.assert_not_awaited()


async def test_slow_host_checks_second_fresh_frame_before_unrecognized(monkeypatch):
    now = {"t": 0.0}
    monkeypatch.setattr(courier.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(courier.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(courier, "selected_title_matches", AsyncMock(return_value=True))

    # Simulate a slow NAS where the first post-click OCR frame alone exceeds deadline
    # before the UI updates to "派遣中", and the second fresh frame confirms dispatch.
    texts_calls = {"n": 0}

    async def fake_texts(region, *, fresh=False):
        texts_calls["n"] += 1
        if texts_calls["n"] == 1:
            return []  # initial ACTION check
        if texts_calls["n"] == 2:
            return []  # NOTICE after clicking tab
        if texts_calls["n"] == 3:
            now["t"] += 14.0  # first post-dispatch frame took 14s
            return []
        if texts_calls["n"] == 4:
            return []  # second post-dispatch NOTICE check
        return [hit("家具运送")]  # ORDER_TITLE confirmation

    find_results = iter([None, None, hit("派遣"), None, hit("派遣中"), None])
    game = SimpleNamespace(
        ctx=SimpleNamespace(ocr_profile="balanced"),
        wait_text=AsyncMock(),
        click_text=AsyncMock(),
        press=AsyncMock(),
        texts=AsyncMock(side_effect=fake_texts),
        find=AsyncMock(side_effect=lambda *a, **kw: next(find_results)),
        tap=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    assert await courier.selected_order(game, "家具运送") == "dispatched"
    game.capture_evidence.assert_not_awaited()


async def test_unknown_order_and_missing_refresh_counter_do_not_stop_new_page(monkeypatch):
    for name in ("open_leisure", "require_orders"):
        monkeypatch.setattr(courier, name, AsyncMock())
    monkeypatch.setattr(courier, "settle_all", AsyncMock(return_value=0))
    pages = AsyncMock(side_effect=[[{"status": "unrecognized"}], [], [{"status": "dispatch_limit"}]])
    monkeypatch.setattr(courier, "dispatch_page", pages)
    monkeypatch.setattr(courier.asyncio, "sleep", AsyncMock())
    game = SimpleNamespace(find=AsyncMock(side_effect=[hit("刷新：1/1")]), scroll=AsyncMock(), tap=AsyncMock(), ctx=Mock())
    result = await courier.run_courier(game)
    assert result.details["refreshed"] == 1 and pages.await_count == 3
    courier.asyncio.sleep.assert_awaited_once_with(1.5)
    game.tap.assert_awaited_once()
