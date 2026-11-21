import asyncio
import time

from sqlalchemy import select

from cloud_nte.core.db import make_database
from cloud_nte.core.models import Account, AppPreference, Run
from cloud_nte.orchestration.controller import Controller
from tests.fake_worker import fake_worker


async def test_two_workers_overlap_but_same_uid_waits_and_cancel_is_isolated(settings):
    settings.prepare()
    engine, sessions = make_database(settings.database_url)
    ctrl = Controller(settings, sessions, target=fake_worker)
    try:
        with sessions.begin() as db:
            db.add(AppPreference(key="execution", value={"concurrency": 2}))
            accounts = [Account(name=str(i), expected_uid=uid) for i, uid in enumerate(["101", "101", "102"])]
            db.add_all(accounts)
            db.flush()
            runs = [ctrl.enqueue(db, a.id, "cloud_time", {}) for a in accounts]
            ids = [r.id for r in runs]
        await ctrl.tick()
        assert set(ctrl.workers) == {ids[0], ids[2]}
        with sessions.begin() as db:
            ctrl.cancel(db, db.get(Run, ids[0]))
            db.get(AppPreference, "execution").value = {"concurrency": 1}
        deadline = time.monotonic()+15
        while ctrl.workers or time.monotonic() < deadline:
            await ctrl.tick()
            with sessions() as db:
                result = {r.id:r for r in db.scalars(select(Run))}
            if all(r.status not in {"running", "queued"} for r in result.values()):
                break
            assert time.monotonic() < deadline
            await asyncio.sleep(.1)
        assert result[ids[0]].status == "cancelled"
        assert result[ids[2]].status == "succeeded"
        assert result[ids[1]].status == "succeeded"
        assert result[ids[1]].started_at >= result[ids[2]].finished_at
    finally:
        await ctrl.stop()
        engine.dispose()
