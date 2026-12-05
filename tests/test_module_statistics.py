import time

from cloud_nte.core.models import Account, BagelDay, OverworldPeriod, Run, RunEvent
from cloud_nte.game.modules.overworld.overworld_progress import loot_rows
from cloud_nte.game.common.visual import TextHit
from cloud_nte.planning.routine import RoutineConfig
from cloud_nte.web.account_activity import game_day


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
