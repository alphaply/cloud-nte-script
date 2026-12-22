from sqlalchemy import select

from cloud_nte.core.models import AccountRedeemCodeState, RemoteRedeemCode
from tests.test_catalog_schema import CODE
from tests.test_remote_catalog import mock_http, snapshot
from tests.test_sharing import share


def ledger(account):
    return f"/api/v1/accounts/{account['id']}/redeem-codes"


def test_codes_persist_per_account_region_and_case_and_reappear(client, app, account, monkeypatch):
    second = client.post("/api/v1/accounts", json={"name": "另一个账号"}).json()
    path = ledger(account)
    assert client.get(path).json() == {"codes": [], "redeemable_count": 0}
    codes = [
        CODE,
        {**CODE, "region": "国际服"},
        {**CODE, "code": "AA", "status": "expired"},
        {**CODE, "code": "BB", "expires_at": "2022-03-02T12:00:00+08:00"},
    ]
    mock_http(monkeypatch, snapshot(codes=codes))
    assert client.post(path + "/sync").json()["changes"]["added"] == 4
    rows = client.get(path).json()
    assert rows["redeemable_count"] == 2
    assert sum(item["status"] == "expired" for item in rows["codes"]) == 2
    body = {"region": "国服", "code": CODE["code"].upper()}
    for status, count in [("redeemed", 1), ("unredeemed", 2), ("ignored", 1)]:
        changed = client.post(path + "/mark", json={**body, "status": status}).json()
        assert changed["redeemable_count"] == count
        marked = next(row for row in changed["codes"] if row["source"] == "manual_mark")
        assert marked["status"] == status and marked["region"] == "国服"
        assert bool(marked["redeemed_at"]) == (status == "redeemed")
        assert client.get(ledger(second)).json()["redeemable_count"] == 2
    assert [a["redeemable_count"] for a in client.get("/api/v1/accounts").json()] == [1, 2]
    updated = [{**CODE, "code": CODE["code"].lower(), "rewards": "新奖励"}]
    mock_http(monkeypatch, snapshot(codes=updated))
    assert client.post(path + "/sync").json()["changes"] == {"added": 0, "updated": 1, "removed": 3}
    mock_http(monkeypatch, snapshot(codes=[]))
    assert client.post(path + "/sync").json()["ok"]
    assert client.get(path).json()["codes"] == []
    mock_http(monkeypatch, snapshot(codes=updated))
    assert client.post(path + "/sync").json()["ok"]
    (row,) = client.get(path).json()["codes"]
    assert row["status"] == "ignored" and row["rewards"] == "新奖励"
    assert client.get(ledger(second)).json()["redeemable_count"] == 1
    client.post(path + "/mark", json={**body, "status": "redeemed"})
    with app.state.sessions() as db:
        assert len(db.scalars(select(RemoteRedeemCode)).all()) == 1
        (state,) = db.scalars(select(AccountRedeemCodeState)).all()
        assert state.account_id == account["id"] and state.status == "redeemed"


def test_game_feedback_retained_and_invalid_marks_denied(client, app, account, monkeypatch):
    path = ledger(account)
    mock_http(monkeypatch, snapshot())
    assert client.post(path + "/sync").json()["ok"]
    with app.state.sessions.begin() as db:
        db.add(
            AccountRedeemCodeState(
                account_id=account["id"],
                code=CODE["code"].upper(),
                region=CODE["region"],
                status="failed",
                source="auto_game",
                game_feedback="请稍后再试",
                last_attempt_at=12345,
            )
        )
    assert client.get(path).json()["codes"][0]["status"] == "failed"
    body = {"region": "国服", "code": CODE["code"], "status": "redeemed"}
    assert client.post(path + "/mark", json={**body, "status": "already_used"}).status_code == 422
    assert client.post(path + "/mark", json={**body, "code": "not-found"}).status_code == 404
    assert client.post(path + "/mark", json={**body, "account_id": "other"}).status_code == 422
    assert client.get(ledger({"id": "gone"})).status_code == 404
    result = client.post(path + "/mark", json=body).json()["codes"][0]
    assert result["game_feedback"] == "请稍后再试" and result["last_attempt_at"] == 12345
    assert result["source"] == "manual_mark" and result["status"] == "redeemed"
    _, prefix = share(client, account["id"])
    shared = prefix + path.removeprefix("/api/v1")
    assert client.get(shared).status_code == 403
    assert client.post(shared + "/mark", json=body).status_code == 403
