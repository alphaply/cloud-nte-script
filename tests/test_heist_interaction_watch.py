from pathlib import Path

import cv2
import numpy as np
import pytest

from cloud_nte.game.heist_routes.vision_interaction import selected_interaction


@pytest.fixture(scope="module")
def samples():
    path = Path(__file__).parent / "fixtures/heist_lg1/wp_interactions.webp"
    return np.vsplit(cv2.imread(str(path)), 9)


def test_office_watch_recognizes_selected_files_coins_and_force_open(samples):
    # The last six samples are the office corridor before/after the WP2 safes.
    assert [bool(selected_interaction(tile)) for tile in samples] == [True] * 3 + [False] * 6


def test_pickup_watch_needs_f_key_and_pink_rim_on_the_same_row(samples):
    tile = samples[1].copy()
    tile[:, :44] = np.roll(tile[:, :44], 55, axis=0)
    assert not selected_interaction(tile)
    tile = samples[1].copy()
    tile[:, 46:110] = cv2.cvtColor(cv2.cvtColor(tile[:, 46:110], cv2.COLOR_BGR2GRAY),
                                    cv2.COLOR_GRAY2BGR)
    assert not selected_interaction(tile)
