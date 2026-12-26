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
        journal.begin("supply", lane="up", buff_id=pick.selected, cost=pick.cost)

    verified = await nav.apply_supply(view, "up", pick, spent=0, before_submit=before_submit)
    assert game.tap.await_count == 2 and verified.feathers == 1000 - cost
    assert verified.supplies[0].equipped == "up" and journal.period.pending
    # Loss of the process after the input cannot replay the exchange.
    assert not RealmJournal(path, cfg, view).reconcile()
    wrong = verified.model_copy(update={"feathers": 999 - cost})
    interrupted = RealmJournal(path, cfg, wrong)
    assert not interrupted.reconcile()
    with pytest.raises(TaskError, match="待核对"):
        interrupted.begin("challenge")
    resumed = RealmJournal(path, cfg, verified)
    assert resumed.reconcile() and resumed.period.pending is None
    assert resumed.period.history[-1].planned_cost == cost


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
