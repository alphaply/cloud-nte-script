import time

from cloud_nte.core.models import Account, BagelDay, OverworldPeriod, Run, RunEvent
from cloud_nte.game.modules.overworld.overworld_progress import loot_rows
from cloud_nte.game.common.visual import TextHit
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.web.account_activity import game_day


def test_incentive_is_latest_observation_in_selected_account_and_week(client, account):
    from cloud_nte.web.account_activity import day_start
    from datetime import timedelta

    now = time.time()
    with client.app.state.sessions.begin() as db:
        owner = db.get(Account, account["id"])
        config = RoutineConfig.model_validate(owner.routine_config or {})
        today = game_day(now, config)
        monday = day_start(today - timedelta(days=today.weekday()), config)
        run = Run(account_id=owner.id, task_id="daily_routine", params={}, status="partial")
        db.add(run)
        db.flush()
        for at, value, uid in [(monday - 1, 990000, owner.expected_uid),
                               (monday, 20000, owner.expected_uid),
                               (now, 36000, owner.expected_uid), (now, 36000, owner.expected_uid),
                               (now, 88000, "other")]:
            db.add(RunEvent(run_id=run.id, created_at=at, message="账户资源读数", details={
                "account_uid": uid, "account_observation": {
                    "resource": "tycoon_incentive", "source": "volleyball_placement",
                    "observed_at": at, "value": value, "capacity": 1150000,
                }}))
    weeks = client.get(f"/api/v1/accounts/{account['id']}/statistics").json()["weeks"]
    assert weeks[0]["tycoon_incentive"]["value"] == 36000
    assert weeks[1]["tycoon_incentive"]["value"] == 990000
    assert weeks[2]["tycoon_incentive"] is None


def test_daily_statistics_use_account_journals_and_deduplicate_final_steps(client, account):
    at = time.time()
    with client.app.state.sessions.begin() as db:
        owner = db.get(Account, account["id"])
        uid = owner.expected_uid
        date = game_day(at, RoutineConfig.model_validate(owner.routine_config or {})).isoformat()
        run = Run(account_id=owner.id, task_id="daily_routine", params={}, status="partial")
        db.add(run)
        db.flush()
        final = dict(index=1, step="courier", module_id="delivery", status="succeeded", verified=True,
                     account_uid=uid, details={"dispatched": 2})
        for entry in (final, final, {**final, "index": 2, "status": "partial"},
                      {**final, "index": 3, "account_uid": "other"}):
            db.add(RunEvent(run_id=run.id, created_at=at, message="模块结束", details=entry))
        db.add(BagelDay(account_id=owner.id, game_uid=uid, game_date=date, progress={
            "photos": [1, 2], "published": [1], "posts": {"A": {"like": "confirmed"}, "B": {"follow": "pending"}},
        }))
        for prefix, rounds in [
            ("day:", [{"finished": "route", "materials": {"甲硬币": 48}}]),
            ("v2:", [{"finished": "route", "materials": {"甲硬币": 120, "晦暗掠影": 2, "嗨暗掠影": 2},
                      "material_audits": {"same_row": {"name": "晦暗掠影", "delta": -2}}}]),
        ]:
            db.add(OverworldPeriod(account_id=owner.id, game_uid=uid, period=prefix + date,
                                   progress={"rounds": rounds}))
    result = client.get(f"/api/v1/accounts/{account['id']}/statistics")
    assert result.status_code == 200
    day = next(d for d in result.json()["weeks"][0]["days"] if d["game_date"] == date)
    assert day["modules"]["courier"]["outcomes"] == {"succeeded": 1, "partial": 1}
    assert day["modules"]["courier"]["confirmed"] == {"dispatched": 2}
    assert day["bagel"] == {"photos": 2, "published": 1, "interacted": 1, "like": 1, "follow": 0, "comment": 0}
    assert day["material_drops"] == {"甲硬币": 168, "晦暗掠影": 2}
    assert day["patrols"]["v1"]["materials"]["甲硬币"] == 48
    assert day["patrols"]["v2"]["audited_rows"] == day["patrols"]["v2"]["completed"] == 1


def test_verified_spelling_variants_match_before_feed_deduplication():
    for raw, expected in (("嗨暗掠影", "晦暗掠影"), ("范昧絮语", "茫昧絮语")):
        assert loot_rows([TextHit(raw + " ×2", .95, .1, .4, 0, 0)]) == [(expected, 2)]


def test_partial_patrol_uses_the_saved_route_length_and_counts_its_drops_once(client, account):
    now = time.time()
    with client.app.state.sessions.begin() as db:
        owner = db.get(Account, account["id"])
        date = game_day(now, RoutineConfig.model_validate(owner.routine_config or {})).isoformat()
        run = Run(account_id=owner.id, task_id="routine_plan", params={}, status="partial")
        db.add(run)
        db.flush()
        visited = [f"营房 {i}->营房 {i + 1}" for i in range(14)] + ["中央东北角->中央西北角"]
        db.add(OverworldPeriod(account_id=owner.id, game_uid=owner.expected_uid, period="v2:" + date,
            progress={"rounds": [
                {"route_revision": "old", "visited_legs": visited, "materials": {"甲硬币": 4104}, "finished": False},
                {"route_revision": "new", "total_legs": 12, "visited_legs": []},
                {"route_revision": "unknown", "visited_legs": ["甲->乙"]},
            ]}))
        for _ in range(2):
            db.add(RunEvent(run_id=run.id, created_at=now, message="模块结束", details={
                "index": 1, "step": "overworld_v2", "status": "partial", "account_uid": owner.expected_uid,
                "details": {"game_day": date, "total_legs": 17, "route_revision": "old"},
            }))
    summary = client.get(f"/api/v1/accounts/{account['id']}/statistics").json()
    day = next(d for d in summary["weeks"][0]["days"] if d["game_date"] == date)
    patrol = day["patrols"]["v2"]
    assert patrol["materials"] == day["material_drops"] == {"甲硬币": 4104}
    assert patrol["completed"] == 0
    assert [(r["visited"], r["total"], r["last_stop"]) for r in patrol["rounds"]] == [
        (15, 17, "中央西北角"), (0, 12, None), (1, None, "乙"),
    ]
