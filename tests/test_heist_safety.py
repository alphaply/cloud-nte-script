from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game.heist import validate_roles
from cloud_nte.game.heist_adapter import BrowserRoute, HeistVision
from cloud_nte.game.party import temporary_party
from cloud_nte.routine import HeistConfig


@pytest.mark.parametrize("frames, skipped, succeeds", [
    ([False, True, True, False, False, True, True], False, True),
    ([False, True, True], True, True),  # The cloud missed the pre-intro HUD.
    ([True]*12, False, False),  # An initial HUD alone is not proof the intro finished.
    ([False]*12, False, False),
])
async def test_entry_waits_for_the_intro_transition(monkeypatch, frames, skipped, succeeds):
    from cloud_nte.game import heist

    clock = SimpleNamespace(now=0)

    async def sleep(seconds):
        clock.now += seconds

    monkeypatch.setattr(heist, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(heist.asyncio, "sleep", sleep)
    monkeypatch.setattr(heist, "reference_frame", lambda pixels: pixels)
    monkeypatch.setattr(heist, "portrait_state", lambda pixels: (1 if pixels else None, (), ()))
    monkeypatch.setattr(heist, "HeistVision", lambda: SimpleNamespace(match=lambda pixels, *_: pixels))
    monkeypatch.setattr(heist, "advance_dialog", AsyncMock(return_value=skipped))
    game = SimpleNamespace(frame=AsyncMock(side_effect=[SimpleNamespace(pixels=f) for f in frames]),
                           ctx=SimpleNamespace(log=Mock()), capture_evidence=AsyncMock())
    if succeeds:
        await heist.wait_round_ready(game, timeout=1.5)
        assert game.frame.await_count == len(frames)
        game.capture_evidence.assert_awaited_once_with("heist_round_start")
    else:
        with pytest.raises(TaskError, match="转场完成"):
            await heist.wait_round_ready(game, timeout=1.5)
        game.capture_evidence.assert_not_awaited()


def test_rotating_lock_glyph_and_plain_bright_scene():
    import cv2
    import numpy as np

    vision = HeistVision()
    template = vision.templates["heist_lock_pick"]
    h, w = template.shape[:2]
    side = int((h*h+w*w)**.5)+2
    canvas = np.zeros((side, side, 3), dtype=np.uint8)
    canvas[(side-h)//2:(side-h)//2+h, (side-w)//2:(side-w)//2+w] = template
    rotated = cv2.warpAffine(canvas, cv2.getRotationMatrix2D((side/2, side/2), 73, 1), (side, side))
    pixels = np.zeros((1440, 2560, 3), dtype=np.uint8)
    cx, cy = 1493+w//2, 719+h//2
    pixels[cy-side//2:cy-side//2+side, cx-side//2:cx-side//2+side] = rotated
    assert vision.lock_active(pixels)
    assert vision.lock_active(cv2.resize(pixels, (1920, 1080)))
    assert not vision.lock_active(np.zeros_like(pixels))
    assert not vision.lock_active(np.full_like(pixels, 255))


def test_roles_are_derived_from_observed_party():
    config = HeistConfig(avoider="浔", fighters=["安魂曲"])
    roles = validate_roles(["安魂曲", "薄荷", "翳", "浔"], config)
    assert roles == {"runner": 2, "avoider": 4, "fighters": [1], "utility": None,
                     "method": "hotori", "route": "B"}
    with pytest.raises(TaskError, match="缺少"):
        validate_roles(["安魂曲", "薄荷", "翳", "早雾"], config)
    with pytest.raises(TaskError, match="早雾"):
        validate_roles(["安魂曲", "薄荷", "翳", "浔"], HeistConfig())


def test_npc_icon_matches_an_independent_cloud_background_and_rejects_ambiguity():
    from pathlib import Path

    import cv2
    import numpy as np

    from cloud_nte.game.heist import entry_marker

    crop = cv2.imread(str(Path(__file__).parent / "fixtures/heist_npc_icon.png"))
    h, w = crop.shape[:2]
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[310:310+h, 1200:1200+w] = crop
    hit = entry_marker(frame)
    assert hit and .63 < hit.x < .65 and hit.score > .98
    frame[310:310+h, 900:900+w] = crop
    assert entry_marker(frame) is None
    assert entry_marker(np.full_like(frame, (20, 30, 220))) is None


async def test_combat_fallback_never_sends_an_attack():
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock(), page=AsyncMock()))
    adapter = BrowserRoute(game, {"fighters": []})
    with pytest.raises(TaskError, match="不进入战斗"):
        await adapter.clear_current_combat()
    game.browser.page.mouse.down.assert_not_awaited()
    game.browser.input.key_down.assert_not_awaited()


async def test_journal_commit_precedes_activation_and_failure_restores(monkeypatch):
    from cloud_nte.game import party

    events = []
    snapshot = {"slot": 5, "members": ["a", "b", "c", "d"]}
    target = {"slot": 1, "members": ["翳", "浔", "薄荷", "安魂曲"]}
    game = SimpleNamespace(ensure_map=AsyncMock(), ctx=SimpleNamespace(account_state={},
        persist_state=AsyncMock(side_effect=lambda *args: events.append("committed")), emit=Mock()))
    for name in ("restore_pending", "open_party"):
        monkeypatch.setattr(party, name, AsyncMock())
    monkeypatch.setattr(party, "read_party", AsyncMock(return_value=snapshot))
    monkeypatch.setattr(party, "inspect_preset", AsyncMock(return_value=target))
    monkeypatch.setattr(party, "activate", AsyncMock(side_effect=lambda *args: events.append("activated")))
    cleanup = AsyncMock(side_effect=lambda *_: events.append("restored"))
    monkeypatch.setattr(party, "finish_restore", cleanup)
    with pytest.raises(RuntimeError):
        async with temporary_party(game, HeistConfig(avoider="浔"), validate_roles):
            raise RuntimeError("route failed")
    assert events == ["committed", "activated", "restored"]
    assert game.ctx.account_state["party_recovery"]["original"] == snapshot


async def test_failed_journal_does_not_activate(monkeypatch):
    from cloud_nte.game import party

    game = SimpleNamespace(ensure_map=AsyncMock(), ctx=SimpleNamespace(account_state={},
        persist_state=AsyncMock(side_effect=RuntimeError("disk failed"))))
    for name in ("restore_pending", "open_party"):
        monkeypatch.setattr(party, name, AsyncMock())
    monkeypatch.setattr(party, "read_party", AsyncMock(return_value={"slot": 5}))
    monkeypatch.setattr(party, "inspect_preset", AsyncMock(return_value={"members": ["薄荷", "浔", "翳", "安魂曲"]}))
    activate = AsyncMock()
    monkeypatch.setattr(party, "activate", activate)
    with pytest.raises(RuntimeError):
        async with temporary_party(game, HeistConfig(avoider="浔"), validate_roles):
            pass
    activate.assert_not_awaited()
