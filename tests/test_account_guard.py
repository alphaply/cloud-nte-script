import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import cv2
import numpy as np
import pytest

from cloud_nte.game import runner
from cloud_nte.game.combat.combat_resume import CombatResume
from cloud_nte.game.common.account_guard import (
    NOTICE_REGION,
    account_in_use,
    stop_if_account_in_use,
)
from cloud_nte.game.common.visual import TextHit, VisualGame, load_template
from cloud_nte.game.inspection.pause import InspectionPause
from cloud_nte.game.modules.heist import task as heist
from cloud_nte.game.modules.heist.config import HeistConfig
from cloud_nte.game.modules.heist.routes.browser import BrowserHeist
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.runtime.browser import TaskError
from cloud_nte.runtime.vision import Vision

FIXTURES = Path(__file__).parent / "fixtures" / "account_in_use"


def recorded_hits(name="forced_logout"):
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return [TextHit(**item) for item in data["hits"]]


@pytest.mark.parametrize("login", ["登陆", "登录"])
def test_actual_notice_requires_both_clauses_in_one_body(login):
    hit = recorded_hits()[0]
    assert account_in_use([replace(hit, text=hit.text.replace("登陆", login))])
    assert not account_in_use(recorded_hits("exit_cancel"))
    assert not account_in_use([replace(hit, text="账号已在其他设备登录")])
    assert not account_in_use([replace(hit, text="此客户端被强制下线")])
    assert not account_in_use([replace(hit, score=0.89)])
    assert not account_in_use([replace(hit, y=0.9)])


@pytest.fixture(scope="module")
def local_vision():
    runtime = Path(__file__).parents[1] / ".runtime"
    if not (runtime / "ocr-config.yaml").is_file():
        pytest.skip("Local OCR runtime not installed")
    return Vision(runtime)


@pytest.mark.parametrize("width,reader", [
    (1920, "text"), (1280, "text"),
    (1920, "text_strip"), (1280, "text_strip"), (960, "text_strip"),
])
@pytest.mark.parametrize("name,expected", [("forced_logout", True), ("exit_cancel", False)])
def test_real_notice_crop_through_local_ocr(local_vision, width, reader, name, expected):
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    pixels = np.zeros((1080, 1920, 3), dtype=np.uint8)
    left, top, right, bottom = data["crop"]
    pixels[top:bottom, left:right] = load_template(FIXTURES / f"{name}.png")
    pixels = cv2.resize(pixels, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
    height = pixels.shape[0]
    x, y, w, h = NOTICE_REGION
    roi = (int(x * width), int(y * height), int(w * width), int(h * height))
    result = getattr(local_vision, reader)(pixels, roi)
    hits = [
        TextHit(
            text,
            score,
            (sum(point[0] for point in box) / 4 + roi[0]) / width,
            (sum(point[1] for point in box) / 4 + roi[1]) / height,
            (max(point[0] for point in box) - min(point[0] for point in box)) / width,
            (max(point[1] for point in box) - min(point[1] for point in box)) / height,
        )
        for text, score, box in zip(result["texts"], result["scores"], result["boxes"])
    ]
    assert account_in_use(hits) is expected


def game_with_notice():
    return SimpleNamespace(
        texts=AsyncMock(return_value=recorded_hits()),
        find=AsyncMock(return_value=False),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
        tap=AsyncMock(),
        press=AsyncMock(),
        map_ready=AsyncMock(return_value=True),
        dismiss_reward=AsyncMock(),
        capture_evidence=AsyncMock(),
        ctx=SimpleNamespace(emit=Mock()),
    )


async def test_watchdog_reports_account_in_use_without_dismissing_notice_or_new_capture():
    game = game_with_notice()
    pause = InspectionPause(game)
    pause.paused = True
    with pytest.raises(TaskError) as error:
        await pause.check_idle()
    assert (error.value.code, error.value.status) == ("account_in_use", "waiting_login")
    assert not pause.paused
    game.texts.assert_awaited_once_with(NOTICE_REGION)
    game.browser.input.release.assert_awaited_once()
    game.tap.assert_not_awaited()
    game.press.assert_not_awaited()
    game.capture_evidence.assert_not_awaited()


@pytest.mark.parametrize("has_band,notice,blocked", [
    (False, "forced_logout", False), (True, "exit_cancel", False), (True, "forced_logout", True),
])
async def test_heist_checks_explicit_logout_during_recorded_movement(has_band, notice, blocked):
    game = game_with_notice()
    game.texts.return_value = recorded_hits(notice)
    strip = np.full((22, 2, 3), 28, np.uint8)
    if has_band:
        strip[3:19] = 229
    playback = BrowserHeist.__new__(BrowserHeist)
    playback.game, playback.inputs = game, game.browser.input
    playback.failure = playback.watch_result = playback.pending_switch = None
    playback.notice_source = SimpleNamespace(capture=AsyncMock(return_value=SimpleNamespace(tile=lambda _: strip)))
    if blocked:
        await asyncio.wait_for(playback.watch(), timeout=2)
        with pytest.raises(TaskError) as caught:
            playback.check()
        assert (caught.value.code, caught.value.status) == ("account_in_use", "waiting_login")
        assert game.browser.input.release.await_count >= 1
    else:
        await playback.check_account_notice()
        game.browser.input.release.assert_not_awaited()
    assert game.texts.await_count == int(has_band)
    game.press.assert_not_awaited()
    game.tap.assert_not_awaited()


async def test_heist_preserves_original_team_journal_on_other_login(monkeypatch):
    original = {"slot": 4, "members": ["残虹", "安魂曲", "早雾", "黑羽"]}
    selected = {"slot": 1, "members": ["残虹", "浔", "薄荷", "早雾"]}
    state = {"party_recovery": {"original": original, "target": selected, "restore": True}}
    game = SimpleNamespace(ensure_map=AsyncMock(), ctx=SimpleNamespace(account_state=state, log=Mock()))
    for name in ("restore_pending", "open_party", "journal", "activate", "finish_restore"):
        monkeypatch.setattr(heist.party, name, AsyncMock())
    monkeypatch.setattr(heist.party, "read_party", AsyncMock(return_value=original))
    monkeypatch.setattr(heist.party, "inspect_preset", AsyncMock(return_value=selected))
    with pytest.raises(TaskError) as caught:
        async with heist.configured_party(game, HeistConfig(team_slot=1, route="C")):
            raise TaskError("account_in_use", "账号在其他设备登录", "waiting_login")
    assert caught.value.status == "waiting_login"
    assert state["party_recovery"]["original"] == original
    heist.party.finish_restore.assert_not_awaited()


async def test_combat_resume_reuses_ocr_and_cannot_cancel_confirm_or_resume_forced_logout():
    game = game_with_notice()
    watch = CombatResume(seen_battle=True, missing_since=0, dialog_seen=True, dialog_kind="exit")
    tiles = SimpleNamespace(captured_at=4, frame_id=4)
    with pytest.raises(TaskError) as error:
        await watch.update(game, tiles, None, False, 4)
    assert error.value.code == "account_in_use"
    assert watch.attempts == watch.confirmed == 0
    game.texts.assert_awaited_once_with((0.2, 0.18, 0.6, 0.6), fresh=True)
    game.tap.assert_not_awaited()
    game.press.assert_not_awaited()
    game.ctx.emit.assert_not_called()
    game.browser.input.release.assert_awaited_once()


async def test_ensure_map_stops_before_hud_reward_or_escape_recovery():
    game = game_with_notice()
    with pytest.raises(TaskError) as error:
        await VisualGame.ensure_map(game)
    assert error.value.code == "account_in_use"
    game.map_ready.assert_not_awaited()
    game.dismiss_reward.assert_not_awaited()
    game.tap.assert_not_awaited()
    game.press.assert_not_awaited()
    game.browser.input.release.assert_awaited_once()


async def test_account_conflict_aborts_remaining_daily_steps_without_recovery(monkeypatch):
    game = game_with_notice()

    async def blocked(_game):
        await stop_if_account_in_use(_game, recorded_hits())

    next_step = AsyncMock()
    monkeypatch.setattr(runner.daily, "mail", blocked)
    monkeypatch.setattr(runner, "fountain", next_step)
    with pytest.raises(TaskError) as error:
        await runner.execute_steps(game, RoutineConfig(), ["mail", "fountain"])
    assert error.value.status == "waiting_login"
    next_step.assert_not_awaited()
    game.capture_evidence.assert_not_awaited()


async def test_real_exit_cancel_replay_remains_a_bounded_cancel_not_a_login_error():
    game = game_with_notice()
    game.texts.return_value = recorded_hits("exit_cancel")
    watch = CombatResume(seen_battle=True, missing_since=0)
    for at in (3, 4):
        await watch.update(game, SimpleNamespace(captured_at=at, frame_id=at), None, False, at)
    assert watch.attempts == 1 and watch.confirmed == 0
    cancel = next(hit for hit in recorded_hits("exit_cancel") if hit.text == "取消")
    game.tap.assert_awaited_once_with(cancel.x, cancel.y, settle=0)
