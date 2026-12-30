from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from cloud_nte.game.combat import automatic_combat
from cloud_nte.game.combat.combat_hud import CombatHUD, SkillReading, portrait_tiles
from cloud_nte.game.common import navigation, recovery
from cloud_nte.game.common.visual import TextHit, VisualGame, load_template
from cloud_nte.game.modules.city import city
from cloud_nte.game.modules.stamina import farming, hunter_combat, treasure
from cloud_nte.game.modules.stamina.hunter_combat import (
    BossPlate,
    HunterObserver,
    end_signal,
    health_fill,
)
from cloud_nte.planning.routine import FarmTarget
from cloud_nte.runtime.browser import TaskError


@pytest.mark.parametrize(
    "target,prompt_frame,expected",
    [
        ("斑蝶", 1, ["open"]),
        ("斑蝶", 2, ["middle", "open"]),
        ("斑蝶", 3, ["middle", "down:s", "up:s", "open"]),
        ("海囚", 3, ["middle", "down:w", "up:w", "open"]),
        ("塞润尼缇", 2, ["down:w", "up:w", "open"]),
        ("无首铁驭", None, ["middle", "down:w", "down:d", "up:d", "up:w", "open"]),
    ],
)
async def test_hunter_approach_releases_before_opening_the_named_portal(
    monkeypatch, target, prompt_frame, expected
):
    events = []

    async def middle(*args, button, **kwargs):
        events.append(button)

    async def key_down(key):
        events.append(f"down:{key}")

    async def key_up(key):
        events.append(f"up:{key}")

    async def open_portal(game, observer, info, *, diagnostic, approach_keys=()):
        assert info["target_name"] == target and diagnostic
        if target == "无首铁驭":
            assert approach_keys == ("w", "d")
        events.append("open")

    frames = iter(range(1, 30))

    async def frame(*, fresh):
        assert fresh
        return next(frames)

    def prompt_visible(frame):
        return "down:d" in events if prompt_frame is None else frame == prompt_frame

    monkeypatch.setattr(treasure, "interaction_key_visible", prompt_visible)
    monkeypatch.setattr(hunter_combat, "enter_hunter_portal", open_portal)
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(key_down=key_down, key_up=key_up)),
        ctx=SimpleNamespace(log=Mock()),
        tap=middle,
        map_ready=AsyncMock(return_value=True),
        frame=frame,
        checkpoint=AsyncMock(),
    )
    observer = SimpleNamespace(read_encounter=AsyncMock(return_value=None))
    await hunter_combat.approach_hunter(game, observer, {"target_name": target}, diagnostic=True)
    assert events == expected


@pytest.mark.parametrize("approach_keys", [(), ("w", "d")])
async def test_rider_checks_the_keycap_after_reading_the_name(monkeypatch, approach_keys):
    from cloud_nte.game.modules.stamina import reward_navigation

    hit = TextHit("无首铁驭", .99, .65, .546, .04, .025)
    browser = SimpleNamespace(input=SimpleNamespace(release=AsyncMock()))
    game = SimpleNamespace(
        browser=browser, ctx=SimpleNamespace(log=Mock()), find=AsyncMock(return_value=hit),
        frame=AsyncMock(side_effect=[False, True]), press=AsyncMock(),
        capture_evidence=AsyncMock(), map_ready=AsyncMock(return_value=True),
    )
    observer = SimpleNamespace(read_encounter=AsyncMock(return_value=True))
    monkeypatch.setattr(hunter_combat, "interaction_key_visible", bool)
    reverse = AsyncMock()
    monkeypatch.setattr(reward_navigation, "reverse_reward_step", reverse)
    info = {"target_name": "无首铁驭"}

    if approach_keys:
        await hunter_combat.enter_hunter_portal(game, observer, info, diagnostic=True, approach_keys=approach_keys)
        reverse.assert_awaited_once_with(game, approach_keys, .35)
        game.press.assert_awaited_once_with("f", settle=.7)
        assert game.find.await_count == 2
    else:
        with pytest.raises(TaskError, match="交互已消失"):
            await hunter_combat.enter_hunter_portal(game, observer, info, diagnostic=True)
        reverse.assert_not_awaited()
        game.press.assert_not_awaited()


async def test_rider_waits_in_place_when_the_named_strip_precedes_the_keycap(monkeypatch):
    from cloud_nte.game.modules.stamina import reward_navigation

    pixels = np.zeros((540, 960, 3), np.uint8)
    pixels[287:303, 585:702] = (83, 35, 119)
    strip = SimpleNamespace(pixels=pixels, keycap=False)
    empty = SimpleNamespace(pixels=np.zeros_like(pixels), keycap=False)
    ready = SimpleNamespace(pixels=pixels, keycap=True)
    assert hunter_combat.rider_portal_hint(strip)
    assert not hunter_combat.rider_portal_hint(empty)
    monkeypatch.setattr(hunter_combat, "interaction_key_visible", lambda frame: frame.keycap)
    reverse = AsyncMock()
    monkeypatch.setattr(reward_navigation, "reverse_reward_step", reverse)
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ctx=SimpleNamespace(log=Mock()),
        frame=AsyncMock(side_effect=[strip, ready]),
        find=AsyncMock(return_value=TextHit("无首铁驭", .95, .65, .546, .04, .025)),
        press=AsyncMock(),
    )
    observer = SimpleNamespace(read_encounter=AsyncMock(return_value=True))

    await hunter_combat.enter_hunter_portal(game, observer, {"target_name": "无首铁驭"},
                                           diagnostic=True, approach_keys=("w", "d"))

    game.press.assert_awaited_once_with("f", settle=.7)
    reverse.assert_not_awaited()


async def test_hunter_guide_pairs_artwork_title_with_travel_button_and_ignores_level():
    names = [
        TextHit("无首铁驭", 0.995, 0.305, 0.305, 0.065, 0.03),
        TextHit("Lv.80", 0.96, 0.32, 0.334, 0.04, 0.02),
        TextHit("塞润尼缇", 0.998, 0.305, 0.453, 0.065, 0.03),
    ]
    controls = [
        TextHit("前往", 0.996, 0.858, 0.276, 0.04, 0.03),
        TextHit("X60", 0.95, 0.87, 0.325, 0.03, 0.025),
        TextHit("前往", 0.996, 0.858, 0.421, 0.04, 0.03),
    ]

    async def texts(region, **kwargs):
        if region == (0.24, 0.22, 0.12, 0.64):
            return names
        if region == (0.78, 0.22, 0.17, 0.64):
            return controls
        return []  # Ordinary domain columns have reward icons, no Boss names.

    game = SimpleNamespace(texts=texts, click_text=AsyncMock(), scroll=AsyncMock(), tap=AsyncMock())
    selected = await navigation.select_guide_target(game, FarmTarget(category="hunter", stage=2))
    assert selected == "塞润尼缇"
    game.tap.assert_awaited_once_with(0.858, 0.421, settle=1.5)
    game.scroll.assert_awaited_once_with(-1500, x=0.7, y=0.64, settle=1)


def header(kind):
    return load_template(Path(f"tests/fixtures/hunter_header_{kind}.png"))


def named_boss():
    # OCR from the same real frame; high-frequency checks below use only pixels.
    return {
        "texts": ["Lv.78音霸魔王"],
        "scores": [0.9459],
        "boxes": [[[285, 7], [445, 7], [445, 35], [285, 35]]],
    }


def test_named_world_boss_is_recognized_without_an_enemy_counter():
    battle, world = header("battle"), header("world")
    plate = BossPlate.from_reading(battle, named_boss(), "音霸魔王")
    assert plate is not None and health_fill(battle) > 0.95
    assert plate.matches(battle)
    assert not plate.matches(world)
    no_bar = battle.copy()
    no_bar[38:53, 50:680] = 0
    assert not plate.matches(no_bar)
    assert BossPlate.from_reading(battle, named_boss(), "黑之书") is None
    assert BossPlate.from_reading(world, named_boss(), "音霸魔王") is None


@pytest.mark.parametrize("scene", ["music_after_clear", "rider_after_clear"])
def test_red_scenery_does_not_veto_post_ultimate_drop(scene):
    assert health_fill(header(scene)) == 0


def test_short_remaining_boss_health_still_blocks_settlement():
    battle = header("battle")
    battle[38:53, 70:680] = 0
    assert .01 < health_fill(battle) < .04


async def test_weekly_entry_hands_off_named_morpheus_plate_without_enemy_counter():
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    header = load_template(Path("tests/fixtures/weekly_morpheus_header.png"))
    pixels[20:105, 580:1340] = header
    reading = {"texts": ["LV.85墨菲克斯"], "scores": [.99144],
               "boxes": [[[285, 7], [446, 7], [446, 35], [285, 35]]]}
    game = SimpleNamespace(current=SimpleNamespace(pixels=pixels), find=AsyncMock(return_value=None),
                           vision=SimpleNamespace(text=Mock(return_value=reading)))
    assert (await navigation.observe_domain_entry(game, "墨菲克斯")).phase == "battle"
    name, plate = game.weekly_boss_plate
    assert name == "墨菲克斯" and plate.matches(header)
    game.texts = AsyncMock(return_value=[])
    assert (await navigation.observe_domain_entry(game, "讨债人")).phase == "unknown"


def test_boss_plate_accepts_observed_nest_bird_ocr_variant_only_for_that_boss():
    reading = {**named_boss(), "texts": ["LV.80圈巢鸟"]}
    battle = header("battle")
    assert BossPlate.from_reading(battle, reading, "囿巢鸟") is not None
    assert BossPlate.from_reading(battle, reading, "海囚") is None


async def test_changed_nameplate_requires_target_reverification_before_resuming():
    battle, rhythm = header("battle"), header("rhythm")
    reading = named_boss()
    reading["boxes"] = [[[284, 5], [446, 5], [446, 35], [284, 35]]]
    game = SimpleNamespace(
        vision=SimpleNamespace(text=Mock(return_value=reading)), ctx=SimpleNamespace(emit=Mock())
    )
    observer = HunterObserver(game, "音霸魔王")
    observer.plate = BossPlate.from_reading(battle, named_boss(), "音霸魔王")
    tiles = SimpleNamespace(tile=lambda _: rhythm)
    assert await observer.verify_plate(tiles)
    assert observer.matches(tiles) and observer.plate_refreshes == 1
    reference = observer.plate
    # A matching health bar or a different Boss name cannot authorize a refresh.
    game.vision.text.return_value = {**reading, "texts": ["Lv.78黑之书"]}
    assert not await observer.verify_plate(tiles)
    assert observer.plate is reference and observer.plate_refreshes == 1
    assert not await observer.verify_plate(SimpleNamespace(tile=lambda _: header("world")))
    assert observer.ocr_calls == 2


async def test_missing_boss_without_containment_is_not_reported_as_victory():
    game = SimpleNamespace(capture_evidence=AsyncMock())
    observer = HunterObserver(game, "音霸魔王")
    observer.plate = BossPlate.from_reading(header("battle"), named_boss(), "音霸魔王")
    observer.latest = SimpleNamespace(tile=lambda _: header("world"))
    observer.encounter.missing_since = 1  # Already beyond the bounded confirmation window.
    observer.read_end = AsyncMock(return_value=(1, None))
    observer.minimum_health = 0
    observer.request.set()
    await observer._status()
    assert observer.outcome is None
    assert observer.error.code == "hunter_result_unconfirmed"
    assert not observer.gate
    game.capture_evidence.assert_awaited_once_with("hunter_result_unconfirmed")


@pytest.mark.parametrize("inside,party_usable,expected", [
    (True, (True, True, True, True), "boss_reward_waypoint"),
    (False, (True, True, True, True), None),
    (True, (None, True, True, True), None),
])
async def test_hunter_clear_can_read_drop_with_ambiguous_active_portrait(monkeypatch, inside, party_usable, expected):
    frame = SimpleNamespace(pixels=np.zeros((540, 960, 3), np.uint8), width=960, height=540, captured_at=10.)
    scan = Mock(return_value={"texts": [], "boxes": [], "scores": []})
    game = SimpleNamespace(frame=AsyncMock(return_value=frame), ctx=SimpleNamespace(artifact_dir=None),
                           vision=SimpleNamespace(text=scan))
    observer = HunterObserver(game, "海囚")
    observer.hud = SimpleNamespace(active_slot=None, health_ratio=.89, observed_at=9.8, party_usable=party_usable)
    observer.encounter.missing_since = 1.
    relax = AsyncMock(return_value=TextHit("boss_treasure", .86, .118, .44, .015, .022))
    monkeypatch.setattr(hunter_combat, "hunter_arena_visible", lambda _: inside)
    monkeypatch.setattr(hunter_combat, "interaction_key_visible", lambda _: False)
    monkeypatch.setattr(hunter_combat, "verified_relaxed_drop", relax)
    monkeypatch.setattr(hunter_combat, "reward_waypoint", Mock(return_value=relax.return_value))

    assert await observer.read_end() == (10., expected)
    assert observer.end_ocr_skipped == int(expected is not None)


async def test_containment_signal_separately_confirms_defeated_boss():
    game = SimpleNamespace(capture_evidence=AsyncMock(), ctx=SimpleNamespace(emit=Mock()))
    observer = HunterObserver(game, "音霸魔王")
    observer.plate = BossPlate.from_reading(header("battle"), named_boss(), "音霸魔王")
    observer.latest = SimpleNamespace(tile=lambda _: header("world"))
    observer.encounter.observe(False, 1, 1)
    observer.encounter.confirm_end("containment_interaction", 2, 2)
    observer.read_end = AsyncMock(return_value=(3, "containment_interaction"))
    observer.request.set()
    await observer._status()
    assert observer.outcome == "cleared" and observer.progress == (1, 1)
    assert not observer.gate


def test_only_a_success_banner_or_nearby_containment_interaction_is_an_end_signal():
    def hit(text, x=0.6, y=0.5, score=0.99):
        return TextHit(text, score, x, y, 0.05, 0.03)

    assert end_signal([hit("挑战成功")]) == "challenge_success"
    assert end_signal([hit("阶段完成"), hit("获得道具"), hit("收容")]) is None
    assert end_signal([hit("F"), hit("收容", x=0.7)]) == "containment_interaction"
    assert end_signal([hit("F", y=0.3), hit("收容", x=0.7)]) is None
    assert end_signal([hit("挑战成功", score=0.7)]) is None


def test_special_skill_regions_do_not_remove_boss_observation():
    observer = HunterObserver(SimpleNamespace(), "音霸魔王")
    observer.set_mechanic(SimpleNamespace(regions={"wheel": (600, 300, 400, 300)}), 10)
    assert "hunter_header" in observer.source.layout and "wheel" in observer.source.layout
    observer.set_mechanic()
    assert "hunter_header" in observer.source.layout and "wheel" not in observer.source.layout


def test_ultimate_tinted_teammate_arc_is_unknown_instead_of_dead():
    tinted = load_template(Path("tests/fixtures/combat_hud_tinted.png"))
    _, usable, _ = portrait_tiles([tinted[:, i * 111 : (i + 1) * 111] for i in range(4)])
    assert usable == (None, None, None, True)
    depleted = load_template(Path("tests/fixtures/combat_hud_depleted.png"))
    _, usable, _ = portrait_tiles([depleted[:111, i * 111 : (i + 1) * 111] for i in range(4)])
    assert usable[0] is False and usable[1] is False and usable[3] is False


async def test_world_boss_recovery_uses_world_map_instead_of_domain_exit(monkeypatch):
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ctx=SimpleNamespace(log=Mock(), emit=Mock(), combat_party=("甲", "乙", "丙", "丁")),
        ensure_map=AsyncMock(),
        capture_evidence=AsyncMock(),
    )
    abandon, teleport = AsyncMock(), AsyncMock()
    info = {"target_name": "音霸魔王", "reward_cost": 60, "stamina": 80}
    monkeypatch.setattr(farming, "abandon_domain", abandon)

    async def prepare_after_teleport(*args, **kwargs):
        teleport.assert_awaited_once()

    monkeypatch.setattr(automatic_combat, "prepare", AsyncMock(side_effect=prepare_after_teleport))
    monkeypatch.setattr(city, "teleport_owner_tower", teleport)
    monkeypatch.setattr(navigation, "goto_domain", AsyncMock(return_value=info.copy()))
    from cloud_nte.game.combat import combat_hud

    healthy = CombatHUD(
        0,
        1,
        100,
        100,
        (True,) * 4,
        SkillReading(True, None, 1),
        SkillReading(True, None, 1),
        (1, 0, 0, 0),
    )
    observed = AsyncMock(return_value=healthy)
    monkeypatch.setattr(combat_hud, "observe", observed)
    result = await recovery.revive_party(
        game, FarmTarget(category="hunter", target_name="音霸魔王"), info
    )
    assert result["method"] == "teleport" and observed.await_count == 2
    game.ensure_map.assert_awaited_once()
    teleport.assert_awaited_once()
    abandon.assert_not_awaited()


async def test_phone_overlay_is_closed_without_guessing_a_domain_exit():
    game = SimpleNamespace(
        map_ready=AsyncMock(return_value=False),
        find=AsyncMock(return_value=object()),
        ensure_map=AsyncMock(),
        press=AsyncMock(),
    )
    await farming.abandon_domain(game)
    game.ensure_map.assert_awaited_once()
    game.press.assert_not_awaited()


async def test_existing_phone_menu_is_reused_without_resuming_the_world():
    game = SimpleNamespace(
        find=AsyncMock(return_value=object()),
        ensure_map=AsyncMock(),
        press=AsyncMock(),
        wait_text=AsyncMock(),
    )
    await VisualGame.phone(game)
    game.find.assert_awaited_once_with("环期赏令", (0.7, 0.2, 0.28, 0.5), fresh=True, score=0.9)
    game.ensure_map.assert_not_awaited()
    game.press.assert_not_awaited()


async def test_overlapping_npc_and_tower_marker_selects_the_named_tower_once():
    choice = TextHit("维特海默塔", 0.99, 0.633, 0.448, 0.1, 0.03)
    panel = TextHit("维特海默塔", 0.99, 0.87, 0.09, 0.1, 0.03)
    game = SimpleNamespace(find=AsyncMock(side_effect=[None, choice, None, panel]), tap=AsyncMock())
    await city.confirm_owner_tower(game)
    game.tap.assert_awaited_once_with(0.633, 0.448)


@pytest.mark.parametrize(
    "first,second,at,recovered",
    [
        ((False, True), (False, True), 2, True),
        ((False, True), (True, True), 2, False),
        ((False, True), (False, True), 1, False),
        ((None, True), (None, True), 2, False),
    ],
)
async def test_preflight_recovers_only_persistently_unavailable_teammates(
    monkeypatch, first, second, at, recovered
):
    from cloud_nte.game.combat import combat_hud
    from cloud_nte.planning.routine import CombatConfig

    game = SimpleNamespace(ctx=SimpleNamespace(combat_party=("甲", "乙"), emit=Mock()))
    readings = [
        SimpleNamespace(party_usable=first, observed_at=1, active_slot=2, health_ratio=1),
        SimpleNamespace(party_usable=second, observed_at=at, active_slot=2, health_ratio=1),
    ]
    monkeypatch.setattr(combat_hud, "observe", AsyncMock(side_effect=readings))
    restore = AsyncMock(return_value={"method": "teleport"})
    monkeypatch.setattr(recovery, "revive_party", restore)
    result = await recovery.recover_before_combat(game, object(), {}, CombatConfig())
    assert restore.await_count == int(recovered)
    assert bool(result) == recovered


@pytest.mark.parametrize("panel_matches", [True, False])
async def test_retreat_requires_a_named_tower_panel_before_teleport(monkeypatch, panel_matches):
    from cloud_nte.runtime.browser import TaskError

    tower = TextHit("map_tower", 0.95, 0.52, 0.91, 0.02, 0.04)
    button = TextHit("传送", 0.99, 0.79, 0.89, 0.1, 0.04)
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ensure_map=AsyncMock(),
        press=AsyncMock(),
        find=AsyncMock(return_value=None),
        markers=AsyncMock(return_value=[tower]),
        tap=AsyncMock(),
        wait_map=AsyncMock(),
    )
    named = AsyncMock(side_effect=None if panel_matches else TaskError("wrong_panel", "mismatch"))
    monkeypatch.setattr(city, "confirm_owner_tower", named)
    travel = AsyncMock(return_value=button)
    monkeypatch.setattr(navigation, "wait_teleport", travel)
    if panel_matches:
        await recovery.teleport_nearby_tower(game)
        assert game.tap.await_count == 2
        game.tap.assert_awaited_with(button.x, button.y)
        travel.assert_awaited_once_with(game, "维特海默塔")
        game.wait_map.assert_awaited_once()
    else:
        with pytest.raises(TaskError, match="mismatch"):
            await recovery.teleport_nearby_tower(game)
        game.tap.assert_awaited_once_with(tower.x, tower.y)
        travel.assert_not_awaited()
        game.wait_map.assert_not_awaited()


async def test_retreat_discards_tower_location_after_pin_editor_opens(monkeypatch):
    from cloud_nte.game.common import map_icons

    first = TextHit("map_tower", .95, .51, .9, .02, .04)
    second = TextHit("map_tower", .95, .48, .84, .02, .04)
    button = TextHit("传送", .99, .79, .89, .1, .04)
    game = SimpleNamespace(
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        ensure_map=AsyncMock(), press=AsyncMock(), tap=AsyncMock(), wait_map=AsyncMock(),
        markers=AsyncMock(side_effect=[[first], [second]]),
    )
    cancel = AsyncMock(side_effect=[False, True, False, False])
    monkeypatch.setattr(map_icons, "cancel_pin_editor", cancel)
    monkeypatch.setattr(city, "confirm_owner_tower", AsyncMock())
    monkeypatch.setattr(navigation, "wait_teleport", AsyncMock(return_value=button))
    await recovery.teleport_nearby_tower(game)
    assert [entry.args for entry in game.tap.await_args_list] == [
        (first.x, first.y), (second.x, second.y), (button.x, button.y),
    ]
    assert game.markers.await_count == 2
