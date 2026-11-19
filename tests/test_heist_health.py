from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.combat_capture import ATLAS_SIZE, TILES, VideoTiles
from cloud_nte.game.heist_routes import vision
from cloud_nte.game.heist_routes.browser import BrowserHeist
from cloud_nte.game.heist_routes.vision_health import PartyHealth, read_health
from cloud_nte.vision import Vision


def corridor_tiles(index):
    # Two consecutive HP states from the same 2号浔, with only the HUD preserved.
    image = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/slot2_low_and_depleted.png"))
    sample = image[index * 138:(index + 1) * 138]
    atlas = np.zeros((ATLAS_SIZE[1], ATLAS_SIZE[0], 3), dtype=np.uint8)
    atlas[:111, :444] = sample[:111]
    _, _, w, h, x, y = TILES["health"]
    atlas[y:y + h, x:x + w] = sample[111:, :w]
    return VideoTiles(atlas, 0, index, 0, 0, "archived_browser")


async def test_critical_health_bar_uses_no_ocr_and_is_labeled_approximate():
    vision = Mock()
    reading = await read_health(corridor_tiles(0), vision)
    assert reading.active_slot == 2 and 0 < reading.ratio < .15
    assert reading.is_approximate and reading.hp is None
    assert reading.party_usable[1] is True
    vision.text.assert_not_called()


async def test_missing_bar_does_not_mean_dead_without_hp_digits():
    sample = corridor_tiles(1)
    reading = await read_health(sample, Mock(), exact=False)
    assert reading.active_slot == 2 and reading.hp is None and reading.ratio is None
    sample.pixels[:] = 0
    vision = Mock()
    hidden = await read_health(sample, vision, exact=True)
    assert hidden.active_slot is None and hidden.party_usable == (None,) * 4
    vision.text.assert_not_called()


async def test_confirm_low_and_zero_hp_from_archived_corridor_video():
    runtime = Path(__file__).parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").exists():
        pytest.skip("Local OCR runtime is not installed")
    vision = Vision(runtime)
    for index, hp in enumerate([2033, 0]):
        reading = await read_health(corridor_tiles(index), vision, exact=True)
        assert (reading.active_slot, reading.hp, reading.hp_max) == (2, hp, 21220)
        assert reading.ratio == pytest.approx(hp / 21220) and not reading.is_approximate
        assert reading.party_usable[1] == (hp > 0)


async def test_exact_read_retries_missing_slash_on_same_frame():
    results = [
        {"texts": ["203321220"], "scores": [.95], "boxes": [[[110, 2], [196, 2], [196, 25], [110, 25]]]},
        {"texts": ["2033/21220"], "scores": [.95], "boxes": [[[54, 6], [140, 6], [140, 29], [54, 29]]]},
    ]
    vision = Mock()
    vision.text.side_effect = results
    reading = await read_health(corridor_tiles(0), vision, exact=True)
    assert (reading.hp, reading.hp_max) == (2033, 21220)
    assert vision.text.call_count == 2


async def test_runner_entry_health_when_fill_shows_through_between_the_numbers():
    runtime = Path(__file__).parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").exists():
        pytest.skip("Local OCR runtime is not installed")
    sample = cv2.imread(str(Path(__file__).parent / "fixtures/heist_lg1/runner_entry_health.png"))
    tiles = corridor_tiles(0)
    tiles.pixels[:111, :444] = sample[:111]
    tiles.pixels[70:97, 444:759] = sample[111:, :315]
    reading = await read_health(tiles, Vision(runtime), exact=True)
    assert (reading.active_slot, reading.hp, reading.hp_max) == (3, 8055, 13606)
    assert not reading.is_approximate


@pytest.fixture
def trial03():
    path = Path(__file__).parent / "fixtures/heist_lg1/fighter_health_ultimate_03.webp"
    film = cv2.imread(str(path))
    numbers = [226, 232, 252, 253, 254, 255, 256, 257]
    layout = {**TILES, "team": (*vision.REGIONS["team"], 0, ATLAS_SIZE[1])}

    def frame(number, at=None):
        i = numbers.index(number) * 167
        sample = film[i:i + 167]
        atlas = np.zeros((ATLAS_SIZE[1] + 56, ATLAS_SIZE[0], 3), dtype=np.uint8)
        atlas[:111, :444] = sample[:111]  # Four portraits on the same video frame.
        atlas[70:97, 444:759] = sample[111:138, :315]
        atlas[ATLAS_SIZE[1]:, :98] = sample[111:, 315:413]
        return VideoTiles(atlas, number * .558 if at is None else at, number, 0, 0,
                          "archived_browser", layout=layout)
    return frame


def observer(ocr):
    game = SimpleNamespace(browser=SimpleNamespace(input=Mock(), page=Mock()),
                           ctx=SimpleNamespace(log=Mock()), vision=ocr)
    return BrowserHeist(game, {"route": "B", "fighters": [2, 4]}, trace=[])


async def test_trial_03_rests_injured_hotori_and_keeps_sakiri_during_ultimate(trial03):
    runtime = Path(__file__).parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").exists():
        pytest.skip("Local OCR runtime is not installed")
    ocr = Mock(wraps=Vision(runtime))
    route = observer(ocr)
    for number in [226, 232, 252, 253, 254, 255, 256, 257]:
        route.fighter_on_field = "2" if number < 252 else "4"
        route.tiles = AsyncMock(return_value=trial03(number))
        await route.observe_fighter_health()
        assert route.resting_fighters == (set() if number == 226 else {"2"})
    assert any(row.get("hp") == 7515 and row.get("maximum") == 21220 for row in route.trace)
    assert ocr.text.call_count == 2


async def test_obscured_fighter_bar_does_not_run_ocr_on_every_poll(trial03):
    ocr = Mock()
    ocr.text.return_value = {"texts": ["10256/21220"], "scores": [.99],
                             "boxes": [[[110, 2], [196, 2], [196, 25], [110, 25]]]}
    route = observer(ocr)
    route.fighter_on_field = "2"
    for i in range(20):
        route.tiles = AsyncMock(return_value=trial03(226, at=i / 10))
        await route.observe_fighter_health()
    assert ocr.text.call_count == 2
    assert not route.resting_fighters


async def test_reported_zero_bar_without_hud_cannot_remove_fighter(trial03, monkeypatch):
    # The live trace recorded a transient zero bar between two archived JPEGs.
    # Replay that reading against the actual cutscene HUD on successive frames.
    stripe = PartyHealth(4, None, None, 0, True, (None,) * 4)
    monkeypatch.setattr("cloud_nte.game.heist_routes.vision_health.read_health",
                        AsyncMock(return_value=stripe))
    route = observer(Mock())
    route.fighter_on_field = "4"
    for number in [253, 254, 255]:
        route.tiles = AsyncMock(return_value=trial03(number))
        await route.observe_fighter_health()
    assert not route.resting_fighters
