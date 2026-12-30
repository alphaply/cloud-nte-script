from pathlib import Path

import numpy as np
import pytest

from cloud_nte.game.combat.combat_capture import VideoTiles
from cloud_nte.game.combat.combat_hud import observe_fast
from cloud_nte.game.combat.combat_signals import SignalWatch, cycle_state, reaction_badge
from cloud_nte.game.common.visual import load_template


def frame(name, at=1):
    image = load_template(Path(__file__).parent / "fixtures" / f"combat_signals_{name}.png")
    return VideoTiles(image, at, at, at, 1, "video_tiles")


@pytest.mark.parametrize(
    "name,full", [("idle", False), ("partial", False), ("full", True), ("full_depleted", True)]
)
def test_real_local_crops_separate_cycle_full_from_partial_and_idle(name, full):
    assert cycle_state(frame(name).tile("cycle")) is full


def test_real_reaction_diamonds_are_separate_from_active_highlight_and_portrait():
    tiles = frame("full")
    assert [reaction_badge(tiles.tile(f"reaction{i}")) for i in range(1, 5)] == [
        True,
        False,
        False,
        True,
    ]
    watch = SignalWatch()
    assert watch.update(tiles, observe_fast(tiles)).cycle_full is None
    new = frame("full", 2)
    hud = watch.update(new, observe_fast(new))
    assert hud.elements == ("蓝", "黄", "绿", "紫")
    assert hud.cycle_full and hud.active_slot == 2
    assert hud.reaction_ready == (True, False, False, True)
    assert hud.switch_ready == (True, False, True, True)
    assert not watch.update(frame("partial", 3), observe_fast(frame("partial", 3))).cycle_full


def test_known_roster_skips_portrait_badge_matching(monkeypatch):
    watch = SignalWatch()
    for at in (1, 2):
        tiles = frame("full", at)
        watch.update(tiles, observe_fast(tiles))
    def unexpected(_):
        pytest.fail("known roster requested portrait badge detection")
    monkeypatch.setattr("cloud_nte.game.combat.combat_signals.reaction_badge", unexpected)
    tiles = frame("full", 3)
    assert watch.update(tiles, observe_fast(tiles)).cycle_full


def test_blank_menu_or_same_frame_cannot_create_confirmed_full_signal():
    assert cycle_state(np.zeros((50, 50, 3), np.uint8)) is None
    watch = SignalWatch()
    tiles = frame("full")
    for _ in range(3):
        reading = watch.update(tiles, observe_fast(tiles))
        assert reading.cycle_full is None and not any(reading.elements)


def test_real_full_bar_fallback_survives_empty_health_ocr():
    assert observe_fast(frame("idle")).health_ratio > 0.98
