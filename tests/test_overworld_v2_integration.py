"""Integration tests for overworld_v2 registration alongside original overworld."""

import queue
import sys
from datetime import datetime
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from cloud_nte.core.models import Account, OverworldPeriod, OverworldV2Settings, Run
from cloud_nte.game.common.results import complete
from cloud_nte.game.inspection.actions import dispatch
from cloud_nte.game.modules.daily.adventures import run_adventure
from cloud_nte.game.runner import execute_steps
from cloud_nte.orchestration.controller import Controller
from cloud_nte.planning.module_help import HELP, REQUIREMENTS
from cloud_nte.planning.plans import (
    MODULE_FIELDS,
    MODULE_LABELS,
    ModuleInstance,
    ModuleKind,
    module_config,
)
from cloud_nte.planning.routine import OverworldConfig, RoutineConfig
from cloud_nte.web.account_activity import activity_summary, game_day


def test_police_team_picker_reads_latest_actual_roster_for_this_account_and_uid(app, client, account):
    first = {"slot": 4, "members": ["残虹", "安魂曲", "早雾", "黑羽"]}
    second = {"slot": 4, "members": ["安魂曲", "残虹", "早雾", "黑羽"]}
    other = {"slot": 6, "members": ["黑羽"]}
    path = f"/api/v1/accounts/{account['id']}/police-teams"
    assert client.get(path).json() == {}
    with app.state.sessions() as db:
        for uid, date, rounds in [
            ("10001", "2026-12-01", [{"telemetry": {"prepare": {"party": first}}}]),
            ("10001", "2026-12-02", [{"party": second}, {"party": other}]),
            ("10002", "2026-12-03", [{"party": first}]),
        ]:
            db.add(OverworldPeriod(account_id=account["id"], game_uid=uid, period="v2:"+date,
                                   progress={"rounds": rounds}))
        db.commit()
    assert client.get(path).json() == {"4": second["members"], "6": other["members"]}


def test_overworld_v2_settings_defaults_and_validation():
    assert OverworldV2Settings is RoutineConfig.model_fields["overworld_v2"].annotation
    defaults = OverworldV2Settings()
    assert defaults.team_slot is None and defaults.canhong_slot == 1
    assert defaults.max_rounds is None
    assert defaults.wanted_method == "npc_attack"
    assert defaults.include_northwest is False
    assert defaults.cruise_throttle_sec == 0.28
    assert defaults.cruise_coast_sec == 0.22
    assert defaults.max_stuck_retries == 5
    assert defaults.target_camp_hour == 10

    custom = OverworldV2Settings(
        wanted_method="npc_attack",
        include_northwest=True,
        cruise_throttle_sec=0.05,
        cruise_coast_sec=2.0,
        max_stuck_retries=10,
        target_camp_hour=0,
    )
    assert custom.wanted_method == "npc_attack"
    assert custom.include_northwest is True
    assert custom.target_camp_hour == 0

    for bad_kwargs in (
        {"team_slot": 7},
        {"team_slot": 0},
        {"canhong_slot": 0},
        {"canhong_slot": 5},
        {"field_member_slot": 0},
        {"field_member_slot": 5},
        {"max_rounds": 0},
        {"max_rounds": 51},
        {"wanted_method": "ramming"},
        {"cruise_throttle_sec": 0.04},
        {"cruise_throttle_sec": 2.1},
        {"cruise_coast_sec": 0.01},
        {"cruise_coast_sec": 2.5},
        {"max_stuck_retries": 0},
        {"max_stuck_retries": 11},
        {"target_camp_hour": -1},
        {"target_camp_hour": 24},
        {"unknown_field": True},
    ):
        with pytest.raises(ValidationError):
            OverworldV2Settings(**bad_kwargs)

    routine = RoutineConfig()
    assert isinstance(routine.overworld, OverworldConfig)
    assert isinstance(routine.overworld_v2, OverworldV2Settings)


async def test_patrol_pickups_count_a_stable_unlisted_name_once(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import pickups

    # The middle reading is a transient OCR spelling of the same visible row.
    readings = [[("新素材", 3)], [("新素才", 3)], [("新素材", 3)], [("新素材", 3)], [("新素材", 3)]]
    monkeypatch.setattr(pickups, "read_pickup_rows", AsyncMock(side_effect=readings))
    current = {"materials": {"此前拾取": 2}}
    reader = pickups.PatrolPickups(current, AsyncMock())
    for index in range(5):
        await reader.observe(None, index * .55)
    assert current["materials"] == {"此前拾取": 2, "新素材": 3}


async def test_patrol_groups_unread_names_without_merging_distinct_pickups(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import pickups

    current = {"unread": ["按下查看通缉教学"] * 211 + ["按下查看通教学", "旧材料", "旧材料"]}
    reader = pickups.PatrolPickups(current, AsyncMock())
    assert current["unread"] == ["旧材料"]
    unknown = ("新材料", None)
    partial = [("新材料", 3), unknown]
    complete = [("新材料", 3), ("新材料", 2)]
    readings = [[unknown, unknown], [unknown, unknown], partial, complete, complete]
    monkeypatch.setattr(pickups, "read_pickup_rows", AsyncMock(side_effect=readings))
    for index in range(3):
        await reader.observe(None, index)
    assert current["unread"] == ["旧材料", "新材料"]
    assert current["materials"] == {"新材料": 3}
    for index in (3, 4):
        await reader.observe(None, index)
    assert current["materials"] == {"新材料": 5}
    assert current["unread"] == ["旧材料"]


async def test_pickup_tail_survives_map_without_recounting_old_rows(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import pickups

    async def visible(crop, at, last, read):
        return crop if at < 1 or at - last < 3 else []

    monkeypatch.setattr(pickups, "read_pickup_rows", visible)
    current = {}
    reader = pickups.PatrolPickups(current, AsyncMock())
    head = [("甲硬币", 120), ("U-00NE", 1)]
    for at in (0., .5):
        await reader.observe(head, at)
    for at in (1., 2., 3., 4., 5.):
        await reader.observe(None, at, map_visible=True)
    for at in (5.5, 6., 6.5):
        await reader.observe([*head, ("茫昧絮语", 2)], at)
    assert current["materials"] == {"甲硬币": 120, "U-00NE": 1, "茫昧絮语": 2}


async def test_misread_first_row_does_not_reissue_the_visible_prefix(monkeypatch):
    from cloud_nte.game.modules.overworld_v2 import pickups

    coin, shard, chip, large = ("甲硬币", 48), ("悬想幻妄", 2), ("U-00NE", 1), ("甲硬币", 120)
    rows = [coin, shard, chip, large]
    readings = [rows, rows, [coin, ("悬想幻安", 2), chip, large],
                [("甲便币", 48), shard, chip, large, chip], [*rows, chip], [*rows, chip]]
    monkeypatch.setattr(pickups, "read_pickup_rows", AsyncMock(side_effect=readings))
    current = {}
    reader = pickups.PatrolPickups(current, AsyncMock())
    for i in range(len(readings)):
        await reader.observe(None, i * .55)
    assert current["materials"] == {"甲硬币": 168, "悬想幻妄": 2, "U-00NE": 2}


def test_overworld_v2_registered_alongside_original_overworld(client, account):
    assert "overworld" in ModuleKind.__args__
    assert "overworld_v2" in ModuleKind.__args__
    assert MODULE_LABELS["overworld"] == "锄大地"
    assert MODULE_LABELS["overworld_v2"] == "锄大地 v2（警车版）"
    assert MODULE_FIELDS["overworld"] == {"overworld"}
    assert MODULE_FIELDS["overworld_v2"] == {"overworld_v2"}
    assert "overworld" in HELP and "overworld_v2" in HELP
    assert "overworld" in REQUIREMENTS and "overworld_v2" in REQUIREMENTS

    assert module_config(RoutineConfig(), ModuleInstance(
        kind="overworld_v2", params={"overworld_v2": {"max_rounds": 3}},
    )).overworld_v2.max_rounds == 3

    with pytest.raises(ValidationError):
        ModuleInstance(kind="overworld_v2", params={"overworld": {"max_rounds": 2}})
    with pytest.raises(ValidationError):
        ModuleInstance(kind="overworld", params={"overworld_v2": {"include_northwest": True}})

    inst = ModuleInstance(
        kind="overworld_v2",
        params={"overworld_v2": {"wanted_method": "npc_attack", "include_northwest": True, "team_slot": 5, "canhong_slot": 3}},
    )
    resolved = module_config(RoutineConfig(), inst)
    assert (resolved.overworld_v2.team_slot, resolved.overworld_v2.canhong_slot) == (5, 3)
    assert resolved.overworld_v2.wanted_method == "npc_attack"
    assert resolved.overworld_v2.include_northwest is True

    catalog = client.get("/api/v1/modules").json()
    by_kind = {item["kind"]: item for item in catalog["modules"]}
    assert by_kind["overworld"]["available"] is True
    assert by_kind["overworld"]["name"] == "锄大地"
    assert by_kind["overworld_v2"]["available"] is True
    assert by_kind["overworld_v2"]["name"] == "锄大地 v2（警车版）"
    assert by_kind["overworld_v2"]["fields"] == ["overworld_v2"]
    assert catalog["defaults"]["overworld_v2"] == OverworldV2Settings().model_dump()

    res = client.post(
        f"/api/v1/accounts/{account['id']}/plans",
        json={
            "name": "双锄地测试",
            "modules": [
                {"kind": "overworld", "enabled": True, "params": {"overworld": {"max_rounds": 2}}},
                {
                    "kind": "overworld_v2",
                    "enabled": True,
                    "params": {"overworld_v2": {"wanted_method": "npc_attack", "target_camp_hour": 11}},
                },
            ],
        },
    )
    assert res.status_code == 201, res.text
    saved = res.json()
    assert [m["kind"] for m in saved["modules"]] == ["overworld", "overworld_v2"]
    assert saved["modules"][0]["params"]["overworld"]["max_rounds"] == 2
    assert saved["modules"][1]["params"]["overworld_v2"]["wanted_method"] == "npc_attack"
    assert saved["modules"][1]["params"]["overworld_v2"]["target_camp_hour"] == 11


@pytest.mark.asyncio
async def test_runner_dispatches_overworld_v2_and_preserves_original_overworld(monkeypatch):
    v2_run = AsyncMock(return_value=complete("警车巡场完成", route="废弃演训场 v2"))
    fake_v2 = ModuleType("cloud_nte.game.modules.overworld_v2")
    fake_v2.run = v2_run
    monkeypatch.setitem(sys.modules, "cloud_nte.game.modules.overworld_v2", fake_v2)

    v1_run = AsyncMock(return_value=complete("原版锄地完成", route="废弃演训场"))
    monkeypatch.setattr("cloud_nte.game.modules.overworld.overworld.overworld", v1_run)

    emitted = []
    game = SimpleNamespace(
        ctx=SimpleNamespace(emit=emitted.append),
        browser=SimpleNamespace(input=SimpleNamespace(release=AsyncMock())),
    )
    defaults = RoutineConfig()
    modules = [
        ModuleInstance(kind="overworld", params={"overworld": {"max_rounds": 3}}),
        ModuleInstance(
            kind="overworld_v2",
            params={"overworld_v2": {"wanted_method": "npc_attack", "include_northwest": True}},
        ),
    ]
    summary = await execute_steps(game, defaults, [m.kind for m in modules], modules=modules)
    assert summary["status"] == "succeeded"
    assert [step["step"] for step in summary["steps"]] == ["overworld", "overworld_v2"]
    assert [step["name"] for step in summary["steps"]] == ["锄大地", "锄大地 v2（警车版）"]

    v1_run.assert_awaited_once()
    assert v1_run.await_args.args[1].overworld.max_rounds == 3

    v2_run.assert_awaited_once()
    dispatched_config = v2_run.await_args.args[1]
    assert dispatched_config.overworld_v2.wanted_method == "npc_attack"
    assert dispatched_config.overworld_v2.include_northwest is True

    direct = await run_adventure(game, defaults, "overworld_v2")
    assert direct.status == "succeeded"


@pytest.mark.asyncio
async def test_inspection_actions_route_overworld_v2_and_police_scout(monkeypatch):
    v2_survey = AsyncMock(return_value={"stage": "plan", "source": "overworld_v2"})
    fake_v2 = ModuleType("cloud_nte.game.modules.overworld_v2")
    fake_v2.survey = v2_survey
    monkeypatch.setitem(sys.modules, "cloud_nte.game.modules.overworld_v2", fake_v2)

    # Simulate already-imported submodules on sys.modules (as happens when test_overworld_v2 runs first).
    fake_sub = ModuleType("cloud_nte.game.modules.overworld_v2.routes")
    fake_sub.__file__ = "fake_routes.py"
    monkeypatch.setitem(sys.modules, "cloud_nte.game.modules.overworld_v2.routes", fake_sub)

    police_survey = AsyncMock(return_value={"stage": "plan", "source": "police_patrol"})
    fake_police = ModuleType("cloud_nte.game.modules.overworld.police_patrol")
    fake_police.survey = police_survey
    monkeypatch.setitem(sys.modules, "cloud_nte.game.modules.overworld.police_patrol", fake_police)

    game = SimpleNamespace()
    res_direct = await dispatch(game, {"name": "overworld_v2_survey", "stage": "plan"})
    assert res_direct == {"stage": "plan", "source": "overworld_v2"}

    res_scout_v2 = await dispatch(game, {"name": "overworld_scout", "phase": "overworld_v2", "stage": "plan"})
    assert res_scout_v2 == {"stage": "plan", "source": "overworld_v2"}

    res_scout_police_v2 = await dispatch(
        game, {"name": "overworld_scout", "phase": "police", "v2": True, "stage": "plan"}
    )
    assert res_scout_police_v2 == {"stage": "plan", "source": "overworld_v2"}
    assert v2_survey.await_count == 3

    res_scout_police = await dispatch(game, {"name": "overworld_scout", "phase": "police", "stage": "plan"})
    assert res_scout_police == {"stage": "plan", "source": "police_patrol"}
    police_survey.assert_awaited_once()


def test_controller_persists_overworld_v2_periods_without_collision(app, client, account):
    controller: Controller = app.state.controller
    today = game_day(datetime.now().timestamp(), RoutineConfig()).isoformat()
    v2_key = f"v2:{today}"
    v1_key = f"day:{today}"
    with app.state.sessions.begin() as db:
        run = Run(account_id=account["id"], task_id="routine_plan", status="running")
        db.add(run)
        db.flush()
        events = queue.Queue()
        commands = queue.Queue()
        events.put(
            {
                "type": "automation_state",
                "id": "n1",
                "kind": "overworld",
                "identity": v1_key,
                "details": {"rounds": [{"materials": {"甲硬币": 10}}]},
            }
        )
        events.put(
            {
                "type": "automation_state",
                "id": "n2",
                "kind": "overworld_v2",
                "identity": v2_key,
                "details": {"rounds": [{"materials": {"甲硬币": 5, "U-00NE": 1}}]},
            }
        )
        controller.drain_events(db, run, {"events": events, "commands": commands, "expected_uid": "10001"})

    with app.state.sessions() as db:
        rows = {
            row.period: row.progress
            for row in db.scalars(select(OverworldPeriod).where(OverworldPeriod.account_id == account["id"]))
        }
        assert v1_key in rows and v2_key in rows
        assert rows[v1_key]["rounds"][0]["materials"] == {"甲硬币": 10}
        assert rows[v2_key]["rounds"][0]["materials"] == {"甲硬币": 5, "U-00NE": 1}

        acc = db.get(Account, account["id"])
        summary = activity_summary(db, acc)
        today_entry = next(d for d in summary["weeks"][0]["days"] if d["game_date"] == today)
        assert today_entry["material_drops"] == {"甲硬币": 15, "U-00NE": 1}
