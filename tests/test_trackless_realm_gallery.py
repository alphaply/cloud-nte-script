"""Synthetic station pages. No captured pixels, login profile or network access."""

from collections import Counter
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.modules.trackless_realm import gallery, navigation, vision
from cloud_nte.game.modules.trackless_realm.catalog import SUPPLY_CATALOG
from cloud_nte.game.modules.trackless_realm.config import (
    LANE_LABELS,
    SUPPLY_IDS,
    TracklessRealmConfig,
)
from cloud_nte.game.modules.trackless_realm.party import PartySolution
from cloud_nte.game.modules.trackless_realm.receipts import RealmJournal
from cloud_nte.game.modules.trackless_realm.supplies import solve_supplies
from cloud_nte.runtime.browser import TaskError
from tests.test_trackless_realm_game import frame, game_stub
from tests.test_trackless_realm_navigation import label
from tests.test_trackless_realm_planning import PRESETS, PREVIEW, snapshot


def color(hue):
    return cv2.cvtColor(np.uint8([[[hue, 100, 230]]]), cv2.COLOR_HSV2BGR)[0, 0]


def panel(
    *,
    bottom=False,
    selected=0,
    balance=1000,
    special=False,
    active=None,
    states=None,
    action="兑换",
    price=None,
    seq=1,
):
    screen = frame(seq=seq)
    pixels = screen.pixels
    y = 800 if bottom else 202
    pixels[y : y + 50, 1300:1306] = 223
    pixels[49:72, 1520:1543] = color(5 if special else 87)
    item = SUPPLY_CATALOG[selected]
    hits = [
        label("异境补给站", 195, 62),
        label(f"{balance:,}", 1639, 62),
        label(item.name, 1586, 270),
        label(item.kind, 1396, 494),
        label(action, 1584, 1012),
    ]
    if action == "兑换":
        pixels[945:970, 1530:1560] = color(5 if special else 87)
        hits.append(label(str(item.reference_price if price is None else price), 1602, 960))
    if active:
        for lane, x in zip(LANE_LABELS, (726, 985, 1248)):
            hits.append(label(LANE_LABELS[lane] + "线", x, 64))
            if lane == active:
                pixels[32:36, x - 40 : x + 40] = 220
    for i in range(12, 29) if bottom else range(18):
        x, y = gallery.card_center(i, bottom)
        state = (states or {}).get(i, str(SUPPLY_CATALOG[i].reference_price))
        if state in LANE_LABELS:
            pixels[y + 40 : y + 70, x + 36 : x + 66] = color(
                {"up": 100, "middle": 136, "down": 171}[state]
            )
            state = "当前"
        hits.append(label(state, x + 23, y + 110))
    return vision.Scan(screen, hits)


def config(**kwargs):
    params = {
        "route": "permanent",
        "stop_after": "station",
        "lanes": {"up": {"buff": {"mode": "specific", "selected": "原质盈涌"}}},
        "policy": {"exchange": True, "allow_replace": True, "feather_budget": 200},
    }
    return TracklessRealmConfig.model_validate(params | kwargs)


def view_of(screen, *, slot="empty"):
    return snapshot(
        1,
        supply_station=True,
        supplies=gallery.gallery_items(screen, False),
        feathers=gallery.feathers(screen, "permanent"),
        info={"up": {"supply_slot": slot, "current": PRESETS[0]["members"]}},
    )


def test_catalog_and_fresh_preview_include_full_observed_list(client):
    response = client.post(PREVIEW, json={})
    assert response.status_code == 200
    result = response.json()
    assert result["source"] == "simulation" and not result["conflicts"]
    assert not result["parties"]["teams"] and result["warnings"]
    assert len(result["supply_catalog"]) == len(set(result["supply_ids"])) == 29
    assert set(result["supply_ids"]) == set(SUPPLY_IDS)
    assert result["supply_catalog"] == [s.model_dump() for s in SUPPLY_CATALOG]
    assert Counter(s.kind for s in SUPPLY_CATALOG) == {"特异激活": 6, "常态增益": 8, "被动加持": 15}
    assert Counter(s.reference_price for s in SUPPLY_CATALOG) == {200: 5, 100: 11, 50: 13}


def test_gallery_scroll_and_overlap_verify_prices_and_owners():
    upper = panel(states={0: "已拥有", 9: "终点站"})
    lower = panel(bottom=True, selected=28)
    assert gallery.page_bottom(upper) is False and gallery.page_bottom(lower) is True
    items = gallery.combine_items(
        gallery.gallery_items(upper, False), gallery.gallery_items(lower, True)
    )
    assert [item.name for item in items] == [s.name for s in SUPPLY_CATALOG]
    assert items[0].owned and items[9].locked and items[9].used_at == "终点站"
    assert items[28].price == 50
    assert (
        gallery.feathers(upper, "permanent") == 1000 and gallery.feathers(upper, "limited") is None
    )
    changed = panel(bottom=True, states={12: "已拥有"})
    with pytest.raises(TaskError, match="滚动前后"):
        gallery.combine_items(
            gallery.gallery_items(upper, False), gallery.gallery_items(changed, True)
        )
    upper.frame.pixels[202:252, 1299:1306] = 0
    assert gallery.page_bottom(upper) is None


@pytest.mark.parametrize("lane", ["up", "middle", "down"])
def test_terminal_tabs_and_badge_colors_are_independent(lane):
    screen = panel(
        active=lane, balance=700, special=True, states={9: "down", 10: "middle", 11: "up"}
    )
    assert gallery.active_lane(screen, list(LANE_LABELS)) == lane
    assert gallery.active_lane(screen, ["up", "down"]) is None
    assert (
        gallery.feathers(screen, "limited") == 700 and gallery.feathers(screen, "permanent") is None
    )
    assert [i.equipped for i in gallery.gallery_items(screen, False) if i.owned] == [
        "down",
        "middle",
        "up",
    ]
    screen.frame.pixels[32:36, 682:1300] = 220
    assert gallery.active_lane(screen, list(LANE_LABELS)) is None


def test_selected_detail_needs_price_currency_title_action_and_matching_lane():
    view = view_of(panel())
    for screen in [
        panel(price=100),
        panel(selected=1),
        panel(special=True),
        panel(active="down"),
        panel(action="已用于终点站"),
    ]:
        assert gallery.detail(screen, view, "up", "原质盈涌") is None
    assert gallery.detail(panel(), view, "up", "原质盈涌").price == 200
    foreign = panel()
    foreign.frame.pixels[945:970, 1530:1560] = color(5)
    assert gallery.detail(foreign, view, "up", "原质盈涌") is None
    duplicate = panel()
    duplicate.hits.append(label("兑换", 1604, 1012))
    assert gallery.detail(duplicate, view, "up", "原质盈涌") is None


def test_skip_preserves_equipment_and_smart_prefers_owned_but_not_solo_buffs():
    screen = panel(states={3: "已拥有", 15: "已拥有"})
    view = view_of(screen)
    cfg = config(lanes={"up": {"buff": {"mode": "smart", "prefer": ["孤胆英雄", "原质盈涌"]}}})
    plan = solve_supplies(cfg, view, PartySolution())
    assert plan.picks["up"].selected == "同调重启" and not plan.reserved_feathers
    cfg.prefer_owned = False
    assert solve_supplies(cfg, view, PartySolution()).picks["up"].selected == "原质盈涌"
    cfg.buff_mode = "skip"
    view = view_of(panel(states={2: "up"}), slot="occupied")
    plan = solve_supplies(cfg, view, PartySolution())
    assert plan.picks["up"].previous == plan.picks["up"].selected == "顷刻裁决"
    assert not plan.reserved_feathers and not plan.conflicts


@pytest.mark.parametrize("owned", [True, False])
async def test_bounded_equipment_requires_receipt_balance_and_fresh_badge(
    tmp_path, monkeypatch, owned
):
    before = panel(states={0: "已拥有"} if owned else {}, action="装备" if owned else "兑换")
    view = view_of(before)
    cfg = config()
    cost = 0 if owned else 200
    pick = solve_supplies(cfg, view, PartySolution()).picks["up"]
    assert pick.cost == cost
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, cfg)
    nav._open_supplies = AsyncMock(return_value=before)
    after = panel(states={0: "up"}, action="卸下", balance=1000 - cost)
    nav.observe = AsyncMock(side_effect=[before, before, after, after])
    nav._leave_supplies = AsyncMock(return_value=view_of(after, slot="occupied"))
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    path = tmp_path / "journal.json"
    journal = RealmJournal(path, cfg, view)

    def before_submit():
        assert game.tap.await_count == 1
        journal.record("supply", lane="up", buff_id=pick.selected, planned_cost=pick.cost)

    verified = await nav.apply_supply(view, "up", pick, spent=0, before_submit=before_submit)
    assert game.tap.await_count == 2 and verified.feathers == 1000 - cost
    assert verified.supplies[0].equipped == "up"
    # A restarted run plans from the game, not an interrupted log entry.
    resumed = RealmJournal(path, cfg, verified)
    assert resumed.period.history[-2].planned_cost == cost
    after_pick = solve_supplies(cfg, resumed.period.snapshot, PartySolution()).picks["up"]
    assert after_pick.previous == pick.selected and not after_pick.cost


@pytest.mark.parametrize(
    "issue",
    [
        "preview",
        "disabled",
        "wrong_preference",
        "terminal",
        "wrong_route",
        "after_selection",
        "replace",
        "exchange",
        "spent",
        "price",
        "owner",
        "balance",
        "changed",
        "stale",
    ],
)
async def test_supply_limits_never_submit_on_stale_or_unauthorized_selection(tmp_path, issue):
    cfg = config()
    view = view_of(panel())
    pick = solve_supplies(cfg, view, PartySolution()).picks["up"]
    if issue == "preview":
        cfg.stop_after = "preview"
    if issue == "wrong_preference":
        cfg.lanes.up.buff.selected = "零点重启"
    if issue == "terminal":
        view.terminal = True
    if issue == "wrong_route":
        cfg.route = "limited"
    if issue == "disabled":
        cfg.buff_mode = "skip"
    if issue == "replace":
        cfg.policy.allow_replace = False
    if issue == "exchange":
        cfg.policy.exchange = False
    if issue == "price":
        view.supplies[0].price = 100
    if issue == "balance":
        view.feathers = 100
    if issue == "owner":
        view.supplies[0].used_at = "终点站"
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, cfg)
    nav._open_supplies = AsyncMock(return_value=panel(balance=800 if issue == "changed" else 1000))
    if issue == "after_selection":
        moved = panel(states={0: "终点站"})
        nav.wait = AsyncMock(return_value=(moved, gallery.detail(moved, view, "up", pick.selected)))
    if issue == "stale":
        nav.wait = AsyncMock(
            return_value=(None, gallery.detail(panel(balance=800), view, "up", pick.selected))
        )
    submit = Mock()
    with pytest.raises(TaskError):
        await nav.apply_supply(
            view, "up", pick, spent=1 if issue == "spent" else 0, before_submit=submit
        )
    submit.assert_not_called()
    assert game.tap.await_count == int(issue in {"stale", "after_selection"})


@pytest.mark.parametrize("stage", ["auto", "inventory"])
async def test_rechecking_a_submitted_exchange_never_resends_it(tmp_path, monkeypatch, stage):
    before = panel()
    cfg = config()
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, cfg)
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    view = view_of(before)
    pick = solve_supplies(cfg, view, PartySolution()).picks["up"]
    nav._open_supplies = AsyncMock(return_value=before)
    bought = panel(states={0: "已拥有"}, action="装备", balance=800)
    equipped = panel(states={0: "up"}, action="卸下", balance=800)
    wait_reads = [before, before, TaskError("trackless_stale", "短时画面遮挡")]
    if stage == "inventory":
        wait_reads.extend([bought, bought])
    nav.observe = AsyncMock(side_effect=[*wait_reads, equipped, equipped])
    nav._leave_supplies = AsyncMock(return_value=view_of(equipped, slot="occupied"))
    submit = Mock()
    with pytest.raises(TaskError, match="遮挡"):
        await nav.apply_supply(view, "up", pick, spent=0, before_submit=submit)
    assert nav.submitted_supply and game.tap.await_count == 2
    changed = view.model_copy(update={"station": 2})
    with pytest.raises(TaskError, match="当前页面与刚提交的补给不同"):
        await nav.apply_supply(changed, "up", pick, spent=0, before_submit=submit)
    assert game.tap.await_count == 2
    verified = await nav.apply_supply(view, "up", pick, spent=0, before_submit=submit)
    submit.assert_called_once_with()
    nav._open_supplies.assert_awaited_once()
    assert game.tap.await_count == (3 if stage == "inventory" else 2)
    assert nav.submitted_supply is None and verified.feathers == 800
    assert verified.supplies[0].equipped == "up"


def test_two_explicit_passives_share_one_budget_and_keep_all_terminal_badges():
    top = panel(special=True, balance=700, states={9: "终点站", 10: "终点站", 11: "终点站"})
    bottom = panel(special=True, balance=700, bottom=True)
    view = snapshot(
        route="limited",
        season="缄默环线@20270108",
        station=8,
        stars=3,
        feathers=700,
        supply_station=True,
        info={
            lane: {"current": PRESETS[i]["members"], "supply_slot": "empty"}
            for i, lane in enumerate(["up", "down"])
        },
        supplies=gallery.combine_items(
            gallery.gallery_items(top, False), gallery.gallery_items(bottom, True)
        ),
    )
    cfg = config(
        route="limited",
        policy={"feather_budget": 100, "allow_replace": True, "exchange": True},
        lanes={
            "up": {"buff": {"mode": "specific", "selected": "轨外谐音-攻击力", "on_miss": "pause"}},
            "down": {
                "buff": {"mode": "specific", "selected": "轨外谐音-暴击率", "on_miss": "pause"}
            },
        },
    )
    locked = [i for i in view.supplies if i.locked]
    assert (
        len(view.supplies) == 29 and len(locked) == 3 and all(i.used_at == "终点站" for i in locked)
    )
    solution = solve_supplies(cfg, view, PartySolution())
    assert not solution.conflicts and solution.reserved_feathers == 100
    assert [(p.selected, p.cost) for p in solution.picks.values()] == [
        ("轨外谐音-攻击力", 50),
        ("轨外谐音-暴击率", 50),
    ]
    assert solve_supplies(cfg, view, PartySolution(), spent=50).conflicts
    cfg.lanes.up.buff.selected = "异能协奏-伤害增加"
    assert solve_supplies(cfg, view, PartySolution()).picks["up"].pause


async def test_diagnostic_supply_comparison_only_uses_empty_slots(tmp_path):
    cfg = config()
    view = view_of(panel(states={1: "up"}), slot="occupied")
    pick = solve_supplies(cfg, view, PartySolution()).picks["up"]
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, cfg)
    nav.retest_full_star = True
    submit = Mock()
    with pytest.raises(TaskError, match="未授权换装"):
        await nav.apply_supply(view, "up", pick, spent=0, before_submit=submit)
    game.tap.assert_not_called()
    submit.assert_not_called()


def test_matching_card_compares_every_field_across_a_read_only_hot_reload():
    from types import SimpleNamespace

    current = panel()
    card = gallery.gallery_items(current, False)[0]
    previous = SimpleNamespace(model_dump=card.model_dump)
    assert gallery.matches_card(current, False, previous)
    assert not gallery.matches_card(panel(states={0: "已拥有"}), False, previous)
    assert not gallery.matches_card(current, False, card.model_copy(update={"price": 50}))
    assert not gallery.matches_card(current, False, card.model_copy(update={"locked": True}))


@pytest.mark.parametrize("occupied", [True, False])
def test_terminal_display_and_solver_never_plan_writes_for_protected_equipment(occupied):
    view = view_of(
        panel(states={1: "up"} if occupied else {}), slot="occupied" if occupied else "empty"
    )
    view.terminal = True
    cfg = config()
    cfg.lanes.up.buff.on_miss = "pause"
    plan = solve_supplies(cfg, view, PartySolution())
    pick = plan.picks["up"]
    assert pick.previous == pick.selected
    assert bool(pick.selected) is occupied
    assert not plan.reserved_feathers and pick.pause and plan.conflicts
    assert "终点站" in pick.reasons[0]


def test_read_only_roster_includes_observed_characters_but_not_generic_slots(client):
    response = client.post(
        PREVIEW,
        json={
            "snapshot": {
                "route": "limited",
                "station": 7,
                "lanes": ["up"],
                "info": {"up": {"current": ["新角色甲", "未知槽位2·up", "新角色乙", "新角色丙"]}},
            }
        },
    )
    assert response.status_code == 200
    result = response.json()
    assert set(result["characters"]) >= {"新角色甲", "新角色乙", "新角色丙"}
    assert not any(name.startswith("未知槽位") for name in result["characters"])
    assert result["parties"]["teams"]["up"]["members"][1] == "未知槽位2·up"


@pytest.mark.parametrize("bottom", [False, True])
async def test_partial_supply_scroll_finishes_only_on_current_tab(tmp_path, bottom):
    game = game_stub(tmp_path)
    game.scroll = AsyncMock()
    nav = navigation.RealmNavigator(game, config())
    start = panel(bottom=not bottom)
    view = view_of(panel())
    partial = panel()
    partial.frame.pixels[202:252, 1300:1306] = 0
    final = panel(bottom=bottom)
    nav.observe = AsyncMock(side_effect=[partial, final, final])
    assert await nav._supply_page(view, "up", start, bottom) == final
    direction = 1 if bottom else -1
    assert [call.args[0] for call in game.scroll.await_args_list] == [
        1440 * direction,
        600 * direction,
    ]
    game.tap.assert_not_awaited()


@pytest.mark.parametrize(
    "state,button,action", [("未使用", "使用", "装备"), ("up", "卸下", "卸下")]
)
def test_post_exchange_uses_right_action_and_never_clicks_refund(state, button, action):
    screen = panel(states={0: state}, action="回收", balance=650)
    screen.hits[:] = [h for h in screen.hits if h.text != "回收"]
    screen.hits.extend(
        [label("50", 1465, 960), label("回收", 1445, 1013), label(button, 1719, 1012)]
    )
    detail = gallery.detail(screen, view_of(screen), "up", "原质盈涌")
    assert detail.action == action and detail.price == 0 and detail.balance == 650
    assert detail.position == (1719 / 1920, 1012 / 1080)
    assert gallery.gallery_items(screen, False)[0].owned
    screen.hits[-1] = label(button, 1445, 1013)
    assert gallery.detail(screen, view_of(screen), "up", "原质盈涌") is None


async def test_lost_free_equip_tap_checks_inventory_again_without_exchanging_twice(
    tmp_path, monkeypatch
):
    before = panel()
    cfg = config()
    game = game_stub(tmp_path)
    nav = navigation.RealmNavigator(game, cfg)
    monkeypatch.setattr(navigation.asyncio, "sleep", AsyncMock())
    view = view_of(before)
    pick = solve_supplies(cfg, view, PartySolution()).picks["up"]
    nav._open_supplies = AsyncMock(return_value=before)
    bought = panel(states={0: "未使用"}, action="装备", balance=800)
    equipped = panel(states={0: "up"}, action="卸下", balance=800)
    nav.observe = AsyncMock(
        side_effect=[before, before, bought, bought, bought, bought, equipped, equipped]
    )
    nav._leave_supplies = AsyncMock(return_value=view_of(equipped, slot="occupied"))
    submit = Mock()
    updated = await nav.apply_supply(view, "up", pick, spent=0, before_submit=submit)
    assert updated.feathers == 800 and updated.supplies[0].equipped == "up"
    submit.assert_called_once()
    assert game.tap.await_count == 4
    assert sum("settle" in c.kwargs for c in game.tap.await_args_list) == 2
