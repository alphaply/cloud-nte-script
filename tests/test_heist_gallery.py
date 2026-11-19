from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game.heist_gallery import GalleryPatrol, guard_bars, patrol_disk


def scene(x=None, *, guard=False):
    image = np.full((360, 640, 3), 20, dtype=np.uint8)
    if x is not None:
        cv2.ellipse(image, (x, 254), (60, 12), 0, 0, 360, (22, 6, 83), -1)
    if guard:
        cv2.rectangle(image, (190, 133), (224, 135), (62, 65, 169), -1)
        cv2.rectangle(image, (190, 137), (224, 138), (140, 140, 140), -1)
    return image


def test_floor_reflections_and_single_laser_do_not_start_combat():
    image = scene(270)
    cv2.line(image, (115, 105), (540, 105), (45, 45, 245), 2)
    assert patrol_disk(image) is not None
    assert not guard_bars(image)
    assert guard_bars(scene(270, guard=True))


@pytest.mark.parametrize("first,last,dodge", [(208, 254, True), (254, 208, False), (245, 245, False)])
async def test_dodge_needs_a_closing_circle_and_preserves_direction(monkeypatch, first, last, dodge):
    now = [10.]
    monkeypatch.setattr("cloud_nte.game.heist_gallery.time", SimpleNamespace(monotonic=lambda: now[0]))
    route = SimpleNamespace(game=SimpleNamespace(ctx=SimpleNamespace(log=Mock())),
                            held={"w"}, controls=AsyncMock())
    tracker = GalleryPatrol(route)
    def frame(x, at):
        return SimpleNamespace(source="video_tiles", pixels=scene(x), captured_at=at)
    tracker.source.capture = AsyncMock(side_effect=[frame(first, 10.), frame(last, 10.15)])
    await tracker.observe()
    now[0] += .16
    await tracker.observe()
    assert bool(tracker.pending) == dodge
    if dodge:
        await tracker.handle(route)
        route.controls.hold.assert_awaited_once_with("Shift", .04)
        assert route.held == {"w"}


async def test_old_enemies_do_not_pair_with_a_new_frame(monkeypatch):
    now = [10.]
    monkeypatch.setattr("cloud_nte.game.heist_gallery.time", SimpleNamespace(monotonic=lambda: now[0]))
    tracker = GalleryPatrol(SimpleNamespace(game=Mock()))
    tracker.source.capture = AsyncMock(side_effect=[
        SimpleNamespace(source="video_tiles", pixels=scene(guard=True), captured_at=t)
        for t in (10., 10., 11., 11.14)])
    for t in (10., 10.7, 11.):
        now[0] = t
        await tracker.observe()
        assert tracker.pending is None
    now[0] = 11.15
    await tracker.observe()
    assert tracker.pending[0] == "fight"
