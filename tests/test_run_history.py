import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import select

from cloud_nte.core.models import Run, RunEvent
from cloud_nte.orchestration.preferences import DAY, clean_diagnostics
from cloud_nte.orchestration.recording_cleanup import expire_inspection_recordings
from tests.test_sharing import share


def test_history_pages_ties_filters_and_account_scope(client, account):
    other = client.post("/api/v1/accounts", json={"name": "第二个账号"}).json()
    controller = client.app.state.controller
    now = time.time()
    with controller.sessions.begin() as db:
        for number in range(251):
            db.add(Run(id=f"{number:032x}", account_id=account["id"], task_id="routine_plan",
                       status="succeeded", created_at=now, finished_at=now, result={"long": "x" * 1000}))
        second = Run(account_id=other["id"], task_id="routine_plan", status="running", created_at=now + 1)
        db.add(second)
        db.flush()
        other_run = second.id
    seen = []
    params = {"account_id": account["id"], "status": "succeeded", "task_id": "routine_plan",
              "start": now - 1, "end": now + 1}
    while True:
        page = client.get("/api/v1/runs/history", params=params).json()
        assert len(page["items"]) <= 25
        assert all("result" not in row and row["result_expires_at"] == now + 30 * DAY for row in page["items"])
        seen.extend(row["id"] for row in page["items"])
        if not page["next_before"]:
            break
        params["before"] = page["next_before"]
    assert seen == [f"{number:032x}" for number in reversed(range(251))]
    assert [row["id"] for row in client.get("/api/v1/runs/active").json()] == [other_run]
    _, prefix = share(client, account["id"])
    assert client.get(f"{prefix}/runs/active").json() == []
    counts = client.get(f"{prefix}/runs/history", params={"today_from": now - 1, "limit": 6}).json()
    assert counts["daily_completed"] == counts["daily_total"] == 251
    assert client.get(f"{prefix}/runs/history", params={"account_id": other["id"]}).json()["items"] == []
    assert client.get(f"{prefix}/runs/{other_run}/event-page").status_code == 404


async def test_log_pages_filter_and_resume_from_last_event_id(client, account):
    with client.app.state.sessions.begin() as db:
        run = Run(account_id=account["id"], task_id="routine_plan", status="running")
        db.add(run)
        db.flush()
        run_id = run.id
        db.add_all(RunEvent(run_id=run_id, level="info", message=f"识别 100% {n}") for n in range(240))
        db.add(RunEvent(run_id=run_id, level="info", message="识别 100x 旧记录"))
        db.add(RunEvent(run_id=run_id, level="debug", message="识别 100% 诊断"))
    base = f"/api/v1/runs/{run_id}"
    filters = {"channel": "execution", "level": "info", "q": "100%"}
    latest = client.get(base + "/event-page", params=filters).json()
    assert len(latest["items"]) == 100 and latest["items"][-1]["message"].endswith("239")
    previous = client.get(base + "/event-page", params={**filters, "before": latest["next_before"]}).json()
    assert len(previous["items"]) == 100
    assert previous["items"][-1]["id"] < latest["items"][0]["id"]
    with client.app.state.sessions.begin() as db:
        inserted = RunEvent(run_id=run_id, message="识别 100% 续传")
        db.add(inserted)
        db.flush()
        after = inserted.id
    endpoint = next(
        route.endpoint for route in client.app.routes
        if getattr(route, "path", None) == "/api/v1/runs/{run_id}/stream"
    )
    request = SimpleNamespace(headers={"last-event-id": str(latest["head_id"])}, cookies=client.cookies,
                              is_disconnected=AsyncMock(side_effect=[False, True]))
    response = await endpoint(run_id, request, after=0, **filters)
    async for frame in response.body_iterator:
        assert frame.startswith(f"id: {after}\nevent: log\n")
        assert json.loads(frame.split("data: ", 1)[1])["message"] == "识别 100% 续传"
        await response.body_iterator.aclose()
        break


def test_result_retention_expires_details_and_preserves_business_events(client, account, settings):
    now = time.time()
    with client.app.state.sessions.begin() as db:
        old = Run(account_id=account["id"], task_id="routine_plan", status="succeeded",
                  created_at=now - 32 * DAY, finished_at=now - 31 * DAY,
                  params={"modules": [{"kind": "stamina"}]}, result={"message": "完整结果"},
                  config_snapshot={"diagnostics": {"save_recordings": True}, "plan": {"name": "旧日常"}})
        db.add(old)
        db.flush()
        run_id = old.id
        db.add(RunEvent(run_id=run_id, message="领奖回执", details={"step": "stamina_claim"}))
        db.add(RunEvent(run_id=run_id, message="店长特供结算待核对", details={"owner_reward_submission": {"pending": True}}))
        db.add(RunEvent(run_id=run_id, message="普通日志"))
    clean_diagnostics(client.app.state.sessions, settings.data_dir / "artifacts", now, 7)
    base = f"/api/v1/runs/{run_id}"
    body = client.get(base).json()
    assert body["result_expired"] and body["params"] == {} and body["result"] is None
    assert body["plan_name"] == "旧日常"
    assert client.post(base + "/retry").status_code == 410
    assert client.get(base + "/event-page").json()["expired"]
    with client.app.state.sessions() as db:
        assert db.scalars(select(RunEvent.message).where(RunEvent.run_id == run_id)).all() == [
            "领奖回执", "店长特供结算待核对",
        ]
        assert db.get(Run, run_id).result_purged_at == now


def test_recording_cleanup_preserves_fresh_archive_and_report_links(tmp_path):
    directory = tmp_path / "game-inspection"
    directory.mkdir()
    archive = directory / "acceptance-round"
    archive.mkdir()
    now = time.time()
    for video in (directory / "old.mp4", directory / "reference.webm", archive / "game.webm"):
        video.write_bytes(b"clip")
        os.utime(video, (now - 4 * DAY, now - 4 * DAY))
    (directory / "report.md").write_text("[录像](reference.webm)", encoding="utf-8")
    (directory / "current.webm.part").write_bytes(b"still writing")
    assert list(expire_inspection_recordings(directory, now - 3 * DAY)) == [("old.mp4", 4)]
    assert (directory / "old.mp4").exists()
    assert list(expire_inspection_recordings(directory, now - 3 * DAY, remove=True)) == [("old.mp4", 4)]
    assert not (directory / "old.mp4").exists()
    assert all(video.exists() for video in (directory / "reference.webm", archive / "game.webm",
                                             directory / "current.webm.part"))


def test_run_recordings_expire_by_completion_and_keep_active_writers(client, account, settings):
    now = time.time()
    artifacts = settings.data_dir / "artifacts"
    with client.app.state.sessions.begin() as db:
        active = Run(account_id=account["id"], task_id="routine_plan", status="running", created_at=now - 8 * DAY)
        recent = Run(account_id=account["id"], task_id="routine_plan", status="succeeded",
                     created_at=now - 8 * DAY, finished_at=now - DAY)
        expired = Run(account_id=account["id"], task_id="routine_plan", status="succeeded",
                      created_at=now - 8 * DAY, finished_at=now - 4 * DAY)
        db.add_all([active, recent, expired])
        db.flush()
        parts = [artifacts / f"{run.id}.{suffix}" for run, suffix in (
            (active, "webm.part"), (recent, "webm"), (expired, "webm"), (expired, "inputs.jsonl"),
        )]
        for path in parts:
            path.write_bytes(b"recorded")
            os.utime(path, (now - 5 * DAY, now - 5 * DAY))
    clean_diagnostics(client.app.state.sessions, artifacts, now, 7)
    assert [path.exists() for path in parts] == [True, True, False, False]
