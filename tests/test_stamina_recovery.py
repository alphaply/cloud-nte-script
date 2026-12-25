import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from PIL import Image
from pydantic import ValidationError

from cloud_nte.game.common import navigation
from cloud_nte.game.common.visual import TextHit
from cloud_nte.game.modules.stamina import catalog, cultivation, hunter_combat
from cloud_nte.game.modules.stamina.budget import StaminaLedger
from cloud_nte.game.modules.stamina.config import FarmTarget, StaminaConfig
from cloud_nte.orchestration.run_report import (
    message_fields,
    report_snapshot,
    stamina_recovery_info,
)
from cloud_nte.runtime.browser import TaskError

ZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 18, 11, tzinfo=ZONE).timestamp()


@pytest.mark.parametrize("value,capacity,seconds,label", [
    (159, 360, 72360, "约 20 小时 6 分（预计 12-19 07:06 回满）"),
    (299, 300, 360, "约 6 分（预计 12-18 11:06 回满）"),
    (360, None, 0, "已回满"),
    (405, 360, 0, "已回满"),
    (0, 240, 86400, "约 24 小时 0 分（预计 12-19 11:00 回满）"),
])
def test_recovery_and_both_notification_formats(value, capacity, seconds, label):
    info = stamina_recovery_info(value, capacity, NOW, ZONE)
    assert info["label"] == label and info["recovery_seconds"] == seconds
    assert datetime.fromisoformat(info["full_at"]).timestamp() == NOW + seconds
    account = SimpleNamespace(name="测试", routine_config={}, cloud_balance=None, account_state={
        "resources": {"stamina": {"value": value, "capacity": capacity, "observed_at": NOW}},
    })
    fields = message_fields(account)
    for key in ("content", "html"):
        assert f"本性像素：{value} / {capacity or 360}" in fields[key]
        assert f"距离回满：{label}" in fields[key]


def test_no_stamina_observation_or_legacy_snapshot_has_no_fabricated_eta():
    assert stamina_recovery_info(None, 360, NOW, ZONE) is None
    snapshot = report_snapshot(None)
    for _ in range(2):
        fields = message_fields(snapshot=snapshot)
        assert "回满" not in fields["content"] and "回满" not in fields["html"]
        snapshot.pop("stamina", None)


@pytest.mark.parametrize("offset,expected", [(-1, 159), (1, 160), (101, 159)])
def test_most_recent_stamina_before_end_and_sum_independent_steps(offset, expected):
    account = SimpleNamespace(name="测试", routine_config={}, cloud_balance=None, account_state={
        "stamina": {"value": 160, "capacity": 360, "observed_at": NOW + offset},
    })
    steps = [
        {"step": "weekly", "details": {"stamina_spent": 60}},
        {"step": "stamina", "details": {"stamina_spent": 60, "stamina_after": 159,
                                         "stamina_capacity": 360, "stamina_observed_at": NOW}},
    ]
    run = SimpleNamespace(id="1", config_snapshot={"routine": {"timezone": "UTC"}},
                          task_id="daily", plan_name="日常", started_at=NOW-500, finished_at=NOW+100,
                          status="succeeded", result={"steps": steps, "details": steps[-1]["details"]})
    fields = message_fields(account, run)
    for key in ("content", "html"):
        assert f"本性像素：{expected} / 360（本轮消耗 120）" in fields[key]
    assert fields["stamina"]["full_at"].endswith("+00:00")


def test_weekly_catalog_and_material_ocr():
    assert catalog.TARGET_NAMES["weekly"][-1] == "审判官"
    info, = catalog.material_sources("未熄的燃枝")
    assert info["id"] == "weekly.inquisitor" and info["name"] == "审判官"
    assert info["icon"] == "items/Mapicon_wboss5.png"
    assert info["materials"][0]["icon"] == "items/Weekly5.webp"
    assert info["entrance"] == "审判官" and info["stamina_cost"] == 60
    assert info["runnable"] and not info["supports_double"]
    assert info["panel_verified"] and not info["reward_verified"]
    assert info["drops"] == "未熄的燃枝"
    assert [m["name"] for m in info["materials"] if m["common"]] == [
        "猎人等级经验", "资深猎人攻略", "无彩染剂", "甲硬币",
    ]
    assert cultivation.source_target("异象巡礼「审判官」", "养成材料") == FarmTarget(
        category="weekly", target_name="审判官"
    )
    for name, category in [("甲硬币", "coins"), ("资深猎人攻略", "character_exp"), ("无彩染剂", "arc_exp")]:
        assert [row["category"] for row in catalog.material_sources(name)] == [category]
    assert not catalog.material_sources("猎人等级经验")
    for item in [info, *info["materials"]]:
        assert (Path("frontend/public/stamina-icons") / item["icon"]).is_file()
    assert catalog.material_sources("名为炫耀的裙诀") == catalog.material_sources("名为炫耀的裙袂")
    assert catalog.material_sources("名为炫耀的裙诀")[0]["name"] == "永不谢幕的阿拉克涅"


def test_inquisitor_captures_follow_weekly_icon_formats():
    root = Path("frontend/public/stamina-icons")
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    entry = catalog.TARGET_INFO["weekly"]["审判官"]
    for item, size, fmt in [(entry, 64, "PNG"), (entry["materials"][0], 75, "WEBP")]:
        path = root / item["icon"]
        assert manifest["game_captures"][item["name"]] == item["icon"]
        assert path.name in manifest["items"]
        with Image.open(path) as image:
            assert image.format == fmt and image.size == (size, size)
            assert image.mode == "RGBA" and image.getextrema()[3] == (0, 255)


@pytest.mark.parametrize("category", catalog.DESTINATIONS)
def test_dynamic_metadata_and_empty_gate(category):
    target = FarmTarget(category=category, target_name="  新关卡  ")
    info = catalog.target_info(target)
    assert info["dynamic"] and info["runnable"] and catalog.production_target(target)
    assert info["name"] == "新关卡" and not info["reward_verified"]
    boss = category in {"weekly", "hunter"}
    assert info["stamina_cost"] == (60 if boss else 40) and info["supports_double"] != boss
    assert info["safe_reward_prompts"] == next(iter(catalog.TARGET_INFO[category].values()))["safe_reward_prompts"]
    assert not catalog.production_target(FarmTarget(category=category, target_name="  "))


@pytest.mark.parametrize("source,row,category", [
    ("胡迪尼的诡计舞台·新关卡", "异能", "ability"),
    ("泡影罐头工厂·新关卡", "弧盘", "arc"),
    ("兔子洞·新关卡", "空幕", "console"),
    ("异象界域·新关卡", "弧盘经验", "arc_exp"),
    ("异象界域·新关卡", "甲硬币", "coins"),
])
def test_dynamic_cultivation_uses_the_verified_category(source, row, category):
    assert cultivation.source_target(source, row) == FarmTarget(category=category, target_name="新关卡")


def test_cultivation_dynamic_weekly_and_timeout_validation():
    target = cultivation.source_target("异象巡礼·新关卡", "材料")
    assert target.category == "weekly" and catalog.target_info(target)["dynamic"]
    assert not catalog.production_target(SimpleNamespace(category="other", target_name="新关卡"))
    assert StaminaConfig().hunter_respawn_timeout_seconds == 35
    for value in (9, 121):
        with pytest.raises(ValidationError):
            StaminaConfig(hunter_respawn_timeout_seconds=value)


async def test_preflight_at_first_guide_stops_before_travel_and_reuses_balance(monkeypatch):
    game = SimpleNamespace(guide=AsyncMock(), ensure_map=AsyncMock())
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(return_value=(79, 300)))
    ledger = StaminaLedger(180, 20)
    target = FarmTarget(category="hunter", target_name="囿巢鸟")
    for _ in range(2):
        assert await navigation.goto_domain(game, target, ledger=ledger) is None
    navigation.read_stamina.assert_awaited_once()
    assert ledger.portions(60) == 0 and ledger.portions(40) == 1
    assert ledger.current_stamina == 79 and ledger.capacity == 300


async def test_dynamic_cost_requires_map_observation(monkeypatch):
    game = SimpleNamespace(guide=AsyncMock(), click_text=AsyncMock())
    monkeypatch.setattr(navigation, "read_stamina", AsyncMock(return_value=(240, 360)))
    monkeypatch.setattr(navigation, "select_guide_target", AsyncMock(return_value="新周本"))

    async def teleport(game, name, *, panel_evidence):
        panel_evidence.update(arena_name=name, reward_cost=None)

    monkeypatch.setattr(navigation, "wait_teleport", teleport)
    with pytest.raises(TaskError) as error:
        await navigation.goto_domain(game, FarmTarget(category="weekly", target_name="新周本"))
    assert error.value.code == "domain_cost_unreadable"
    game.click_text.assert_not_awaited()


async def test_dynamic_weekly_uses_named_boss_verification(monkeypatch):
    frame = SimpleNamespace(pixels=object())
    game = SimpleNamespace(current=frame, find=AsyncMock(return_value=None))
    monkeypatch.setattr(hunter_combat, "identify_boss_plate", AsyncMock(return_value="plate"))
    assert (await navigation.observe_domain_entry(game, "新周本", weekly=True)).phase == "battle"
    assert game.weekly_boss_plate == ("新周本", "plate")


async def test_weekly_drag_when_wheel_does_not_reach_inquisitor(monkeypatch):
    game = SimpleNamespace(find=AsyncMock(return_value=True), tap=AsyncMock(),
                           scroll=AsyncMock(), drag=AsyncMock())

    async def read(region, **kwargs):
        name = "审判官" if game.drag.await_count else "墨菲克斯"
        return [TextHit(name if region[0] < .6 else "前往", .99, region[0], .55, .04, .03)]

    game.texts = read
    monkeypatch.setattr(navigation, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    target = FarmTarget(category="weekly", target_name="审判官")
    assert await navigation.select_guide_target(game, target) == "审判官"
    game.drag.assert_awaited_once_with((.54, .69), (.54, .31))
    game.tap.assert_awaited_once()
