from datetime import datetime

import pytest
from pydantic import ValidationError

from cloud_nte.planning.routine import (
    FarmTarget,
    GiftTarget,
    RoutineConfig,
    apply_preset,
    resolve_plan,
)

MONDAY = datetime.fromisoformat("2026-11-16T09:00:00+08:00")


def test_named_targets_and_legacy_position_survive_api_roundtrip(client, account):
    path = f"/api/v1/accounts/{account['id']}/routine"
    config = client.get(path).json()
    catalog = client.get("/api/v1/routine/catalog").json()
    assert "斑蝶" in catalog["target_names"]["hunter"]
    assert "贵腐巢母" in catalog["target_names"]["weekly"]
    config["default_targets"] = [
        {"category": "hunter", "target_name": "斑蝶", "stage": 1, "runs": 2},
        {"category": "arc", "target_name": "", "stage": 4, "runs": 1},
    ]
    config["weekly"]["targets"] = ["贵腐巢母", "未来新增周本"]
    saved = client.put(path, json=config)
    assert saved.status_code == 200
    assert client.get(path).json() == config
    preview = client.get(path + "/preview").json()
    assert preview["targets"] == config["default_targets"]


def test_cultivation_has_priority_and_completed_plan_does_not_fall_through():
    config = RoutineConfig(
        use_weekday_plan=False,
        weekday_targets={1: [FarmTarget(category="coins")]},
        default_targets=[FarmTarget(category="arc_exp")],
    )
    target = FarmTarget(category="ability", target_name="测试材料", runs=2)
    result = resolve_plan(
        config, MONDAY, cultivation_state="configured", cultivation_targets=[target]
    )
    assert result.source == "cultivation" and result.targets == [target]
    done = resolve_plan(config, MONDAY, cultivation_state="configured", cultivation_targets=[])
    assert done.source == "cultivation" and done.targets == []
    fallback = resolve_plan(config, MONDAY, cultivation_state="empty")
    assert fallback.source == "default" and fallback.automatic_runs


def test_advanced_targets_override_cultivation_and_preserve_order_and_counts():
    targets = [FarmTarget(category="weekly", target_name="贵腐巢母", runs=2), FarmTarget(runs=3)]
    config = RoutineConfig(use_weekday_plan=True, weekday_targets={1: targets})
    result = resolve_plan(config, MONDAY)
    assert result.targets == targets and result.source == "weekday"
    assert not result.requires_game_read and not result.automatic_runs


@pytest.mark.parametrize(
    "steps,expected",
    [
        (["mail", "weekly"], ["mail", "stamina"]),
        (["weekly", "mail", "stamina"], ["mail", "stamina"]),
    ],
)
def test_old_weekly_step_is_combined_with_stamina_once(steps, expected):
    assert RoutineConfig(steps=steps).steps == expected


def test_unread_cultivation_stops_runtime_but_preview_explains_pending_read():
    config = RoutineConfig(default_targets=[FarmTarget()])
    for state in ("unread", "unavailable"):
        with pytest.raises(ValueError, match="停止本次清体力"):
            resolve_plan(config, MONDAY, cultivation_state=state)
    preview = resolve_plan(config, MONDAY, preview=True)
    assert preview.requires_game_read and preview.source == "default"


def test_weekday_uses_game_refresh_and_respects_explicit_rest_day():
    config = RoutineConfig(
        prefer_game_cultivation=False,
        use_weekday_plan=True,
        refresh_hour=4,
        weekday_targets={7: [FarmTarget(category="arc")], 1: []},
        default_targets=[FarmTarget()],
    )
    before_refresh = resolve_plan(config, datetime.fromisoformat("2026-11-16T03:59:00+08:00"))
    assert before_refresh.weekday == 7 and before_refresh.targets[0].category == "arc"
    after_refresh = resolve_plan(config, MONDAY)
    assert after_refresh.source == "weekday" and after_refresh.targets == []
    tuesday = resolve_plan(config, datetime.fromisoformat("2026-11-17T09:00:00+08:00"))
    assert tuesday.source == "default"


def test_presets_preserve_gifts_and_combat_settings():
    config = RoutineConfig(gifts=[GiftTarget(character="测试角色", gift="测试礼物")])
    configured = apply_preset(config, "balanced_week")
    assert configured.gifts == config.gifts
    assert configured.combat == config.combat
    assert len(configured.weekday_targets) == 7 and configured.prefer_game_cultivation
    assert all(target.target_name for targets in configured.weekday_targets.values() for target in targets)
    with pytest.raises(ValueError):
        apply_preset(config, "unknown")


@pytest.mark.parametrize(
    "body",
    [
        {"weekday_targets": {8: []}},
        {"steps": ["mail", "mail"]},
        {"stamina_budget": -1},
        {"timezone": "not/a/zone"},
        {"weekly": {"max_rewards": 4}},
        {
            "gifts": [
                {"character": "A", "gift": "X", "count": 3},
                {"character": "A", "gift": "Y", "count": 1},
            ]
        },
    ],
)
def test_invalid_routine_settings_rejected(body):
    with pytest.raises(ValidationError):
        RoutineConfig.model_validate(body)


def test_routine_api_persistence_isolation_preview_and_active_run_guard(client, account):
    path = f"/api/v1/accounts/{account['id']}/routine"
    config = client.get(path).json()
    config["default_targets"] = [{"category": "coins", "runs": 2}]
    assert client.put(path, json=config).status_code == 200
    assert client.get(path).json()["default_targets"][0]["category"] == "coins"
    other = client.post("/api/v1/accounts", json={"name": "second"}).json()
    assert client.get(f"/api/v1/accounts/{other['id']}/routine").json()["default_targets"] == []
    preview = client.get(path + "/preview").json()
    assert preview["requires_game_read"]
    assert client.post(path + "/presets/balanced_week").status_code == 200
    client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "cloud_time"})
    assert client.put(path, json=config).status_code == 409
    assert client.get("/api/v1/accounts/missing/routine").status_code == 404
