from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import cv2
import numpy as np
import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game import weekly_safes as safes
from cloud_nte.game import weekly_safes_map as city
from cloud_nte.game import weekly_safes_route as routes
from cloud_nte.game.overworld_progress import periods
from cloud_nte.game.visual import TextHit
from cloud_nte.game.weekly_safes_route import BOXES, scene_library, warehouse_interaction
from cloud_nte.routine import RoutineConfig
from cloud_nte.vision import Vision

FRAMES = Path(__file__).parent / "fixtures" / "weekly_safes"


def hit(text, x=0.08, y=0.55, score=0.99):
    return TextHit(text, score, x, y, 0.04, 0.02)


def context(stored, uid="game-a", account="main"):
    async def save(kind, key, details):
        assert kind == "weekly_safes"
        stored.setdefault((account, uid, key), {"boxes": {}})["boxes"].update(
            deepcopy(details["boxes"])
        )

    state = {
        key: value for (aid, game, key), value in stored.items() if (aid, game) == (account, uid)
    }
    return SimpleNamespace(
        run_id="testing", expected_uid=uid, account_state={"overworld": state}, persist_state=save
    )


class Replay:
    def __init__(self, ctx, prompts, feed):
        self.ctx = ctx
        self.prompts, self.feed = iter(prompts), iter(feed)
        self.last = {}
        self.capture_evidence = AsyncMock(return_value="reward.png")
        self.press = AsyncMock()

    async def texts(self, region, **_):
        frames = self.prompts if region == safes.PROMPT else self.feed
        self.last[region] = next(frames, self.last.get(region, []))
        return [hit(text) for text in self.last[region]]


def test_reference_boxes_and_currency_rows():
    assert len({box.id for box in BOXES}) == 10
    assert len({box.site for box in BOXES}) == 6
    assert sum(box.kind == "金" for box in BOXES) == 2
    assert all(box.id + "_desc" in scene_library() for box in BOXES)
    assert safes.cash_rows([hit("方斯"), hit("×1,250", x=0.15, y=0.553)]) == [1250]
    assert safes.cash_rows([hit("方斯 × ?", y=0.5), hit("方斯 × 2,500", y=0.6)]) == [None, 2500]
    assert safes.cash_rows([hit("持有方斯"), hit("获得游戏货币"), hit("方斯商店")]) == []
    assert safes.action_state([hit("调查")]) == "unknown"
    assert safes.action_state([hit("强制开启", score=0.6)]) == "unknown"


@pytest.mark.parametrize(("name", "region", "expected"), [
    ("market_edge_minimap", "market_north", (322.46, 332.61)),
    ("highway_junction_minimap", "market_highway", (321.95, 238.90)),
])
def test_live_minimap_matches_the_enlarged_street_map(name, region, expected):
    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[26:251, 44:269] = cv2.imread(str(FRAMES / f"{name}.png"))
    fix = city.street_minimap(frame, region)
    assert fix is not None and np.linalg.norm(fix - expected) < 1.5
    frame[26:251, 44:269] = 18
    assert city.street_minimap(frame, region) is None


def test_selects_only_the_exposed_telephone_glyph_beside_the_player():
    scene = np.zeros((150, 150, 3), np.uint8)
    patch = cv2.imread(str(FRAMES / "rail_phone_overlap.png"))
    scene[40:105, 40:105] = patch
    point = city.landmark_icon(scene, (72, 72), "phone")
    assert point is not None and 60 < point[0] < 71 and 59 < point[1] < 71
    # Removing the recognizable telephone roof leaves an avatar and red ring.
    scene[52:70, 55:83] = 20
    assert city.landmark_icon(scene, (72, 72), "phone") is None


@pytest.mark.parametrize(("name", "is_open"), [("gold_closed", False), ("gold_opened", True)])
def test_gold_safe_door_after_a_disconnect(name, is_open):
    pixels = np.zeros((360, 640, 3), np.uint8)
    pixels[69:183, 253:413] = cv2.imread(str(FRAMES / f"{name}.png"))
    assert (safes.opened_box(pixels, "金") is not None) == is_open


@pytest.mark.asyncio
async def test_shared_street_continues_at_the_last_confirmed_segment(monkeypatch):
    box = next(b for b in BOXES if b.id == "site_upper_cage")
    site = routes.SITES[box.site]
    game = SimpleNamespace(
        safe_street_stop=("construction", len(site.roads) - 1, (914, 263)),
        safe_region="construction",
        ctx=SimpleNamespace(log=lambda text: None),
    )
    locate, arrive = AsyncMock(return_value=(914.1, 263)), AsyncMock(return_value=site.roads[-1])
    travel = AsyncMock()
    monkeypatch.setattr(routes, "position", locate)
    monkeypatch.setattr(routes, "walk_point", arrive)
    monkeypatch.setattr(routes, "teleport", travel)
    assert await routes.follow_site_roads(game, box) == site.roads[-1]
    travel.assert_not_awaited()
    assert arrive.await_count == 1 and arrive.await_args.args[1] == site.roads[-1]
    assert game.safe_street_stop is None


@pytest.mark.asyncio
async def test_long_street_keeps_walking_while_making_progress(monkeypatch):
    positions = [(17, 0), (32, 0), (48, 0), (63, 0), (77, 0), (82, 0)]
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=pixels)),
        ctx=SimpleNamespace(log=lambda text: None),
    )
    monkeypatch.setattr(city, "position", AsyncMock(side_effect=positions))
    monkeypatch.setattr(city, "walking_heading", AsyncMock(return_value=0))
    monkeypatch.setattr(city, "walk_vector", AsyncMock())
    result = await city.walk_point(game, (82, 0), speed=2.7, start=(0, 0))
    assert tuple(result) == (82, 0)


@pytest.mark.asyncio
async def test_street_corrects_the_observed_drift_on_the_next_leg(monkeypatch):
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=pixels)),
        ctx=SimpleNamespace(log=lambda text: None),
    )
    move = AsyncMock()
    monkeypatch.setattr(city, "position", AsyncMock(side_effect=[(8, -4), (20, 0)]))
    monkeypatch.setattr(city, "walking_heading", AsyncMock(return_value=0))
    monkeypatch.setattr(city, "align_street", AsyncMock(side_effect=lambda _, delta, bearing: bearing))
    monkeypatch.setattr(city, "walk_vector", move)
    await city.walk_point(game, (20, 0), speed=2.7, start=(0, 0), avoid=True)
    assert move.await_args_list[0].args[3] == 0
    assert -0.4 < move.await_args_list[1].args[3] < -0.15


async def test_warehouse_street_overshoot_corrects_from_the_far_side(monkeypatch):
    target = (330, 256)
    after = (329.0, 260.1)
    pixels = SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))
    game = SimpleNamespace(frame=AsyncMock(return_value=pixels), ctx=SimpleNamespace(log=lambda _: None))
    move = AsyncMock()
    monkeypatch.setattr(city, "walk_vector", move)
    monkeypatch.setattr(city, "walking_heading", AsyncMock(return_value=0))
    monkeypatch.setattr(city, "position", AsyncMock(side_effect=[after, after, target]))
    assert tuple(await city.walk_point(game, target, speed=2.7, radius=1.6,
                                       start=(332, 253), avoid=True)) == target
    first, correction = move.await_args_list
    assert tuple(correction.args[1]) == after
    assert correction.kwargs["speed"] > first.kwargs["speed"]


async def test_street_turns_stop_if_the_minimap_heading_does_not_respond(monkeypatch):
    game = SimpleNamespace(safe_street_yaw=0.2)
    rotate = AsyncMock()
    monkeypatch.setattr(city, "turn", rotate)
    monkeypatch.setattr(city, "walking_heading", AsyncMock(return_value=0.0))
    assert await city.align_street(game, (0, -8), 0.0) == 0.0
    rotate.assert_not_awaited()
    assert await city.align_street(game, (8, 0), 0.0) == 0.0
    rotate.assert_awaited_once()


async def test_street_dismount_steps_away_before_reading_heading_again(monkeypatch):
    pixels = SimpleNamespace(pixels=np.zeros((1080, 1920, 3), np.uint8))
    hold = AsyncMock()
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(hold=hold)),
        ctx=SimpleNamespace(log=lambda _: None), frame=AsyncMock(return_value=pixels),
    )
    attached = iter([True, False])
    monkeypatch.setattr(city, "climbing", lambda _: next(attached))
    monkeypatch.setattr(city, "release_wall", AsyncMock())
    monkeypatch.setattr(city, "walk_vector", AsyncMock())
    monkeypatch.setattr(city, "walking_heading", AsyncMock(return_value=0))
    monkeypatch.setattr(city, "position", AsyncMock(side_effect=[(2, 0), (6, 0)]))
    assert tuple(await city.walk_point(game, (6, 0), speed=2.7, start=(0, 0), avoid=True)) == (6, 0)
    hold.assert_awaited_once_with("s", 1.1)


@pytest.mark.parametrize("region", ["roadside", "market_north"])
async def test_shelf_partition_correction_requires_the_local_room(monkeypatch, region):
    target = (334.2, 185.0)
    game = SimpleNamespace(safe_region=region)
    blocked = TaskError("safe_walk_blocked", "贴到隔栏")
    walk = AsyncMock(side_effect=[blocked, target])
    jump = AsyncMock()
    monkeypatch.setattr(routes, "walk_point", walk)
    monkeypatch.setattr(routes, "jump_towards", jump)
    monkeypatch.setattr(routes, "position", AsyncMock(side_effect=[(332.8, 184.2), (334, 185)]))
    if region == "roadside":
        assert await routes.walk_roadside_shelf(game, (334, 183), target, None) == target
        jump.assert_awaited_once()
        assert walk.await_args.kwargs["start"] == (334, 185)
    else:
        with pytest.raises(TaskError, match="贴到隔栏"):
            await routes.walk_roadside_shelf(game, (334, 183), target, None)
        jump.assert_not_awaited()


@pytest.mark.asyncio
async def test_adjacent_warehouse_safes_need_their_own_position_and_prompt():
    boxes = {box.id: box for box in BOXES}
    gray, gold = boxes["depot_billiards"], boxes["depot_workbench"]
    game = SimpleNamespace(safe_region="depot", texts=AsyncMock(return_value=[hit("强制开启")]))
    assert not await warehouse_interaction(game, gray, gold.approach[-1])
    game.texts.assert_not_awaited()
    assert await warehouse_interaction(game, gray, gray.approach[-1])
    assert game.texts.await_count == 2


async def test_market_yard_requires_the_measured_bank_and_skips_a_completed_crossing():
    yard = next(box for box in BOXES if box.id == "market_yard").approach[-1]
    game = SimpleNamespace(safe_region="depot")
    with pytest.raises(TaskError, match="未定位到"):
        await routes.enter_market_yard(game, (320.3, 330.1), yard)
    game.safe_region = "market_north"
    with pytest.raises(TaskError, match="未定位到"):
        await routes.enter_market_yard(game, (335.6, 331.6), yard)
    assert await routes.enter_market_yard(game, yard, yard) == yard


@pytest.mark.asyncio
async def test_interrupted_interaction_is_committed_before_key_and_rechecked_first():
    state = {}
    config = RoutineConfig()
    journal = safes.SafeJournal(context(state), config)
    box = BOXES[3]
    game = Replay(journal.ctx, [["强制开启"], ["强制开启"]], [[]])

    async def disconnect(*args, **kwargs):
        assert state["main", "game-a", journal.week]["boxes"][box.id]["status"] == "opening"
        raise ConnectionError()

    game.press = disconnect
    with pytest.raises(ConnectionError):
        await safes.open_box(game, journal, box)
    resumed = safes.SafeJournal(context(state), config)
    assert resumed.remaining()[0] == box
    assert resumed.report()["confirmed_boxes"] == 0
    game = Replay(resumed.ctx, [["保险箱已开启"]], [])
    await safes.open_box(game, resumed, box)
    game.press.assert_not_awaited()
    assert resumed.report()["unknown_amounts"] == [box.name]
    assert resumed.report()["new_boxes"] == 1
    assert resumed.report()["run_fons"] == 0
    assert game.capture_evidence.await_args.kwargs["required"]
    assert safes.SafeJournal(context(state, uid="other"), config).report()["confirmed_boxes"] == 0
    assert (
        safes.SafeJournal(context(state, account="second"), config).report()["confirmed_boxes"] == 0
    )


@pytest.mark.asyncio
async def test_equal_rewards_across_boxes_and_fuzzy_receipt(monkeypatch):
    ticks = iter(range(100))
    monkeypatch.setattr(
        safes, "time", SimpleNamespace(monotonic=lambda: next(ticks), time=lambda: 1)
    )
    journal = safes.SafeJournal(context({}), RoutineConfig())
    for box in BOXES[:2]:
        game = Replay(
            journal.ctx,
            [["强制开启"], ["强制开启"], ["奋力撬锁中"], []],
            [["方斯×1,250"], [], ["方斯×1,250"], ["方斯×1,250"]],
        )
        await safes.open_box(game, journal, box)
        game.press.assert_awaited_once()
    fuzzy = Replay(
        journal.ctx, [["强制开启"], ["强制开启"], ["奋力撬锁中"], []], [[], ["方斯×?"], []]
    )
    await safes.open_box(fuzzy, journal, BOXES[2])
    report = journal.report()
    assert (report["confirmed_boxes"], report["run_fons"]) == (3, 2500)
    assert report["unknown_amounts"] == [BOXES[2].name]
    assert report["boxes"][2]["evidence"] == "reward.png"


@pytest.mark.asyncio
async def test_inconclusive_recheck_keeps_intent_and_cannot_credit_title_amount():
    journal = safes.SafeJournal(context({}), RoutineConfig())
    box = BOXES[5]
    await journal.record(box, "opening")
    game = Replay(journal.ctx, [[]], [["预计15,000方斯"]])
    with pytest.raises(TaskError, match="未确认开箱"):
        await safes.open_box(game, journal, box)
    assert journal.remaining()[0] == box
    assert journal.report()["confirmed_boxes"] == 0
    game.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_ten_distinct_confirmations_skip_without_preparing_team_and_reset_monday(monkeypatch):
    config = RoutineConfig()
    zone = ZoneInfo("Asia/Shanghai")
    now = [datetime(2026, 11, 16, 4, 59, tzinfo=zone).timestamp()]
    monkeypatch.setattr(safes, "periods", lambda c: periods(c, now[0]))
    state = {}
    journal = safes.SafeJournal(context(state), config)
    for box in BOXES:
        await journal.record(box, "confirmed", amount=100)
        await journal.record(box, "confirmed", amount=700)
    result = await safes.weekly_safes(SimpleNamespace(ctx=context(state)), config)
    assert result.status == "skipped" and result.verified
    assert (
        result.details["confirmed_boxes"],
        result.details["new_boxes"],
        result.details["week_fons"],
    ) == (10, 0, 1000)
    now[0] += 60
    with pytest.raises(TaskError, match="游戏周已刷新"):
        journal.check_week()
    assert len(safes.SafeJournal(context(state), config).remaining()) == 10


def test_city_map_replay_locates_existing_tower_phone_and_clamped_player():
    crop = cv2.imread(str(FRAMES / "vienna_map.png"))
    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[465:630, 746:935] = crop
    assert city.landmark_icon(frame, (822, 520), "spire") == (821, 520)
    assert city.landmark_icon(frame, (889, 601), "phone") is not None
    assert city.landmark_icon(frame, (822, 520), "phone") is None
    assert city.landmark_icon(frame, (600, 400), "spire") is None
    assert np.allclose(city.player_center(frame), (808.5, 540), atol=1)
    frame[26:251, 44:269] = cv2.imread(str(FRAMES / "vienna_minimap.png"))
    assert np.allclose(city.street_minimap(frame, "vienna"), (138.2, 567.6), atol=0.5)


def test_physical_open_box_uses_the_open_door_and_both_shelves():
    view = np.zeros((360, 640, 3), np.uint8)
    view[135:332, 42:347] = cv2.imread(str(FRAMES / "closed_box.png"))
    assert safes.opened_box(view, "灰") is None
    view[135:332, 42:347] = cv2.imread(str(FRAMES / "opened_box.png"))
    assert safes.opened_box(view, "灰")
    assert safes.opened_box(view, "金") is None


def test_recorded_open_prompt_and_currency_toast():
    runtime = Path(__file__).resolve().parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").is_file():
        pytest.skip("OCR models are not installed")
    vision = Vision(runtime)

    def read(name):
        crop = cv2.imread(str(FRAMES / (name + ".png")))
        scale = 1 if name == "actual_fons" else 4
        result = vision.text(cv2.resize(crop, None, fx=scale, fy=scale))
        return [
            hit(
                word,
                x=np.mean(box, axis=0)[0] / (1920 * scale),
                y=np.mean(box, axis=0)[1] / (1080 * scale),
                score=quality,
            )
            for word, box, quality in zip(result["texts"], result["boxes"], result["scores"])
        ]

    assert safes.action_state(read("open_prompt")) == "ready"
    assert safes.cash_rows(read("reward_fons")) == [1250]
    assert safes.cash_rows(read("actual_fons")) == [1250]


def test_database_receipts_survive_stale_writes_and_are_account_scoped(app, account):
    from cloud_nte.game.overworld_progress import read_periods, save_safe_progress
    from cloud_nte.models import Account

    sessions = app.state.sessions
    key = "week:2026-11-16"
    aid = account["id"]
    with sessions.begin() as db:
        other = Account(name="另一个测试账号")
        db.add(other)
        db.flush()
        other_id = other.id
    first = {"status": "confirmed", "amount": 1250}
    pending = {"status": "opening", "amount": None}
    for ident, uid, changes in [
        (aid, "g", {"a": first}),
        (aid, "g", {"b": pending}),
        (aid, "g", {"a": pending}),
        (aid, "g2", {"b": first}),
        (other_id, "g", {"c": first}),
    ]:
        with sessions.begin() as db:
            save_safe_progress(db, ident, uid, key, {"boxes": changes})
    with sessions() as db:
        assert read_periods(db, aid, "g", [key])[key]["boxes"] == {"a": first, "b": pending}
        assert read_periods(db, aid, "g2", [key])[key]["boxes"] == {"b": first}
        assert read_periods(db, other_id, "g", [key])[key]["boxes"] == {"c": first}


@pytest.mark.asyncio
async def test_empty_map_never_receives_a_click(monkeypatch):
    canvas = np.zeros((1080, 1920, 3), dtype=np.uint8)
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=canvas)),
        tap=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    monkeypatch.setattr(city, "overview", AsyncMock(return_value=(canvas, np.zeros(2))))
    with pytest.raises(TaskError, match="未定位到"):
        await city.teleport(game, (500, 400))
    game.tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_map_icon_covered_after_first_frame_is_not_selected(monkeypatch):
    canvas = np.zeros((1080, 1920, 3), np.uint8)
    first = canvas.copy()
    first[465:630, 746:935] = cv2.imread(str(FRAMES / "vienna_map.png"))
    game = SimpleNamespace(
        frame=AsyncMock(return_value=SimpleNamespace(pixels=canvas)),
        tap=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    monkeypatch.setattr(city, "overview", AsyncMock(return_value=(first, np.zeros(2))))
    with pytest.raises(TaskError, match="未定位到"):
        await city.teleport(game, (822, 520), "维特海默塔", kind="spire")
    game.tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_existing_pin_dialog_only_receives_its_cancel_action():
    state = {"open": True}

    async def find(word, region, **_):
        if word == "创建图钉":
            return hit(word) if state["open"] else None
        assert word == "取消"
        if region[0] < 0.5:
            return hit(word, x=0.4, y=0.73)
        return None

    async def tap(x, y, **_):
        assert (x, y) == (0.4, 0.73)
        state["open"] = False

    game = SimpleNamespace(find=find, tap=AsyncMock(side_effect=tap))
    # Even if a previous map fix would now land on Confirm, the pending
    # dialog receives only Cancel and that fix is discarded.
    assert not await city.tap_landmark(game, (1120, 792), "phone")
    assert not await city.cancel_pin_editor(game)
    game.tap.assert_awaited_once()


@pytest.mark.asyncio
async def test_unreadable_cancel_button_prevents_any_map_click():
    async def find(word, region, **_):
        return hit(word) if word == "创建图钉" else None

    game = SimpleNamespace(find=find, tap=AsyncMock())
    with pytest.raises(TaskError, match="图钉窗口仍在等待取消"):
        await city.tap_landmark(game, (1120, 792), "phone")
    game.tap.assert_not_awaited()


async def test_map_pan_during_dialog_check_discards_the_previous_click():
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    pixels[465:630, 746:935] = cv2.imread(str(FRAMES / "vienna_map.png"))
    point = city.landmark_icon(pixels, (822, 520), "spire")
    game = SimpleNamespace(find=AsyncMock(return_value=None), tap=AsyncMock(), frame=AsyncMock())
    game.frame.return_value = SimpleNamespace(pixels=np.roll(pixels, 12, axis=1))
    assert not await city.tap_landmark(game, point, "spire")
    game.tap.assert_not_awaited()
    game.frame.return_value = SimpleNamespace(pixels=pixels)
    assert await city.tap_landmark(game, point, "spire")
    game.tap.assert_awaited_once_with(point[0] / 1920, point[1] / 1080, settle=0.8)
