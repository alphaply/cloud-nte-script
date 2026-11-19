from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from cloud_nte.browser import TaskError
from cloud_nte.game.heist_settings import CAMERA, camera_values
from cloud_nte.game.visual import TextHit
from cloud_nte.routine import HeistConfig


@pytest.mark.parametrize("slots, expected", [(None,[3]), ([],[]), ([4,3],[4,3])])
def test_fighter_slots_override_legacy_names(slots, expected):
    from cloud_nte.game.heist import validate_roles

    config = HeistConfig(fighters=["主角" if slots is None else "旧名字"], fighter_slots=slots)
    assert validate_roles(["翳", "薄荷", "主角", "早雾"], config)["fighters"] == expected


@pytest.mark.parametrize("slots", [[3,3], [5], [0], [True]])
def test_invalid_fighter_slots(slots):
    with pytest.raises(ValueError):
        HeistConfig(fighter_slots=slots)


def test_team_one_profile_resolves_live_party_and_preserves_loop_settings():
    from cloud_nte.game.heist import validate_roles
    from cloud_nte.routine import HEIST_TEST_TEAM

    old = HeistConfig(fighters=["旧主角名"], max_rounds=10, max_minutes=180)
    config = HeistConfig.model_validate({**old.model_dump(), **HEIST_TEST_TEAM})
    assert validate_roles(["翳", "浔", "薄荷", "早雾"], config) == {
        "runner": 3, "avoider": 1, "method": "skia", "fighters": [2, 4], "utility": 4, "route": "B",
    }
    assert config.team_slot == 1 and not config.restore_party
    assert (config.max_rounds, config.max_minutes) == (10, 180)
    assert HeistConfig().restore_party
    with pytest.raises(TaskError, match="薄荷在 2 号位"):
        validate_roles(["翳", "薄荷", "浔", "早雾"], config)
    with pytest.raises(TaskError, match="翳在 2 号位"):
        validate_roles(["浔", "翳", "薄荷", "早雾"], config)


@pytest.mark.parametrize("fields", [{"runner_slot": True}, {"avoider_slot": 0}, {"runner_slot": 5},
                                    {"runner_slot": 2, "avoider_slot": 2}])
def test_rejects_invalid_movement_slots(fields):
    with pytest.raises(ValueError):
        HeistConfig(**fields)


def text(value, x, y, score=.99):
    return TextHit(value, score, x, y, .1, .03)


def test_camera_read_requires_each_setting_and_its_own_unambiguous_value():
    hits = [text("移动镜头修正", .15, .6), text("禁用", .79, .6),
            text("按下锁定镜头回正", .17, .78), text("启用", .79, .78),
            text("启用", .79, .44)]
    assert camera_values(hits) == CAMERA
    assert camera_values(hits + [text("启用", .79, .61)]) == {"按下锁定镜头回正": "启用"}
    assert camera_values([text("移动镜头修正", .15, .6), text("禁用", .79, .6, .6)]) == {}


async def test_wrong_camera_returns_to_world_without_switching_team_or_entering(monkeypatch):
    from cloud_nte.game import heist

    party = Mock(side_effect=AssertionError("must not switch teams"))
    monkeypatch.setattr(heist, "temporary_party", party)
    game = SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), phone=AsyncMock(),
        ctx=SimpleNamespace(emit=Mock(), log=Mock()),
        tap=AsyncMock(), wait_text=AsyncMock(), capture_evidence=AsyncMock(),
        texts=AsyncMock(return_value=[text("移动镜头修正", .15, .6), text("启用", .79, .6),
            text("按下锁定镜头回正", .17, .78), text("启用", .79, .78)]),
        find=AsyncMock(return_value=True), press=AsyncMock(), wait_map=AsyncMock(),
        map_ready=AsyncMock(return_value=False))
    with pytest.raises(TaskError) as error:
        await heist.heist(game, SimpleNamespace(heist=HeistConfig()))
    assert error.value.code == "heist_camera_mismatch"
    party.assert_not_called()
    assert [call.args for call in game.press.await_args_list] == [("Escape",), ("Escape",)]
    game.wait_map.assert_awaited_once()


def camera_game(*, direct_to_world=True):
    return SimpleNamespace(browser=SimpleNamespace(input=AsyncMock()), phone=AsyncMock(),
        ctx=SimpleNamespace(emit=Mock(), log=Mock(), expected_uid="10001", account_state={},
                            persist_state=AsyncMock()),
        tap=AsyncMock(), wait_text=AsyncMock(), capture_evidence=AsyncMock(),
        texts=AsyncMock(return_value=[text("移动镜头修正", .15, .6), text("禁用", .79, .6),
            text("按下锁定镜头回正", .17, .78), text("启用", .79, .78)]),
        find=AsyncMock(return_value=True), press=AsyncMock(), wait_map=AsyncMock(),
        map_ready=AsyncMock(return_value=direct_to_world))


async def test_camera_returns_directly_to_world_then_caches_across_contexts():
    from cloud_nte.game.heist_settings import verify_camera

    first = camera_game()
    assert await verify_camera(first) == CAMERA
    assert [call.args for call in first.press.await_args_list] == [("Escape",)]
    assert "环期赏令" not in [call.args[0] for call in first.wait_text.await_args_list]
    first.ctx.persist_state.assert_awaited_once()
    # A new task uses only the durable record, with no shared game/browser state.
    second = camera_game()
    second.ctx.account_state = {"heist_camera": first.ctx.persist_state.call_args.args[2]}
    assert await verify_camera(second) == CAMERA
    second.phone.assert_not_awaited()
    second.texts.assert_not_awaited()
    second.browser.input.release.assert_not_awaited()


async def test_camera_cannot_cache_an_unconfirmed_return_to_world():
    from cloud_nte.game.heist_settings import verify_camera

    game = camera_game()
    game.wait_map.side_effect = TaskError("map_not_ready", "not ready")
    with pytest.raises(TaskError, match="not ready"):
        await verify_camera(game)
    game.ctx.persist_state.assert_not_awaited()
    assert not game.ctx.account_state


@pytest.mark.parametrize("cached", [False, True])
async def test_disabled_camera_check_skips_ui_without_fabricating_or_erasing_confirmation(cached):
    from cloud_nte.game.heist_settings import verify_camera

    game = camera_game()
    if cached:
        await verify_camera(game)
    saved = dict(game.ctx.account_state)
    game.phone.reset_mock()
    game.texts.reset_mock()
    game.ctx.persist_state.reset_mock()
    assert await verify_camera(game, enabled=False) == {}
    assert game.ctx.account_state == saved
    game.phone.assert_not_awaited()
    game.texts.assert_not_awaited()
    game.ctx.persist_state.assert_not_awaited()


@pytest.mark.parametrize("change", ["uid", "version", "observed", "force"])
async def test_camera_invalidates_old_success_before_required_recheck(change):
    from cloud_nte.game.heist_settings import verify_camera

    game = camera_game()
    await verify_camera(game)
    if change != "force":
        game.ctx.account_state["heist_camera"][change] = "different"
    game.ctx.persist_state.reset_mock()
    game.texts.return_value[1] = text("启用", .79, .6)
    with pytest.raises(TaskError) as error:
        await verify_camera(game, force=change == "force")
    assert error.value.code == "heist_camera_mismatch"
    game.ctx.persist_state.assert_awaited_once_with("heist_camera", "camera", {})
    assert game.ctx.account_state["heist_camera"] == {}


async def test_camera_persistence_failure_is_not_cached():
    from cloud_nte.game.heist_settings import verify_camera

    game = camera_game()
    game.ctx.persist_state.side_effect = TaskError("state_unconfirmed", "not saved")
    with pytest.raises(TaskError, match="not saved"):
        await verify_camera(game)
    assert not game.ctx.account_state


async def test_party_shortcut_does_not_hide_a_provider_error():
    from cloud_nte.game.party import open_party

    game = SimpleNamespace(ctx=SimpleNamespace(), find=AsyncMock(return_value=False), map_ready=AsyncMock(return_value=True),
        press=AsyncMock(), frame=AsyncMock(side_effect=TaskError("network_offline", "offline")),
        phone=AsyncMock())
    with pytest.raises(TaskError) as error:
        await open_party(game)
    assert error.value.code == "network_offline"
    game.phone.assert_not_awaited()
