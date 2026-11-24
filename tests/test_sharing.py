from urllib.parse import urlparse

from fastapi.testclient import TestClient
from sqlalchemy import select

from cloud_nte.core.models import Account, Run, RunEvent


def share(client, account_id):
    link = client.post(f"/api/v1/accounts/{account_id}/share").json()
    secret = urlparse(link["url"]).fragment.removeprefix("key=")
    assert client.post(f"/api/v1/shares/{link['id']}/session", json={"token": secret}).status_code == 200
    return link, f"/api/v1/s/{link['id']}"


def test_share_filters_accounts_runs_and_events_and_blocks_owner_routes(client, account, app):
    other = client.post("/api/v1/accounts", json={"name": "other"}).json()
    own_run = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "cloud_time"}).json()
    other_run = client.post("/api/v1/runs", json={"account_id": other["id"], "task_id": "cloud_time"}).json()
    link, prefix = share(client, account["id"])
    assert client.get(prefix + "/accounts").json() == [account]
    assert [r["id"] for r in client.get(prefix + "/runs").json()] == [own_run["id"]]
    assert client.get(prefix + "/auth/status").json()["account_id"] == account["id"]
    assert client.get(prefix + f"/runs/{other_run['id']}").status_code == 404
    assert client.get(prefix + f"/runs/{other_run['id']}/artifact").status_code == 404
    assert client.get(prefix + f"/runs/{other_run['id']}/events").json() == []
    for route in ["/settings/access", "/settings/diagnostics", "/settings/execution", "/openapi.json",
                  f"/accounts/{account['id']}/share"]:
        assert client.get(prefix + route).status_code == 403
    assert client.post(prefix + "/accounts", json={"name": "forbidden"}).status_code == 403
    assert client.post(prefix + "/runs", json={"account_id": account["id"],
        "task_id": "browser_probe"}).status_code == 403
    assert client.put(prefix + f"/accounts/{other['id']}", json={"name": "escaped"}).status_code == 404
    with app.state.sessions() as db:
        assert len(list(db.scalars(select(Account)))) == 2
        assert len(list(db.scalars(select(Run)))) == 2
        assert list(db.scalars(select(RunEvent)))
    assert client.get(f"/api/v1/accounts/{account['id']}/share").json()["url"] == link["url"]


def test_scoped_cookie_does_not_authenticate_root_and_revocation_is_immediate(client, account, app):
    link = client.post(f"/api/v1/accounts/{account['id']}/share").json()
    visitor = TestClient(app)
    prefix = f"/api/v1/s/{link['id']}"
    assert visitor.get(prefix + "/accounts").status_code == 401
    assert visitor.post(f"/api/v1/shares/{link['id']}/session", json={
        "token": urlparse(link["url"]).fragment[4:]}).status_code == 200
    assert visitor.get(prefix + "/accounts").status_code == 200
    assert visitor.get("/api/v1/accounts").status_code == 401
    assert client.delete(f"/api/v1/accounts/{account['id']}/share").status_code == 200
    assert visitor.get(prefix + "/accounts").status_code == 401
    replacement = client.post(f"/api/v1/accounts/{account['id']}/share").json()
    assert replacement["url"] != link["url"]
    assert visitor.post(f"/api/v1/shares/{link['id']}/session", json={
        "token": urlparse(link["url"]).fragment[4:]}).status_code == 401


def test_different_share_tabs_have_independent_cookie_scopes(client, account):
    other = client.post("/api/v1/accounts", json={"name": "second"}).json()
    _, first = share(client, account["id"])
    _, second = share(client, other["id"])
    for _ in range(3):
        assert client.get(first + "/accounts").json()[0]["id"] == account["id"]
        assert client.get(second + "/accounts").json()[0]["id"] == other["id"]


def test_share_can_edit_only_owned_plan(client, account):
    other = client.post("/api/v1/accounts", json={"name": "second"}).json()
    _, prefix = share(client, account["id"])
    created = client.post(prefix + f"/accounts/{account['id']}/plans", json={"name": "共享清单", "modules": []})
    assert created.status_code == 201
    plan_id = created.json()["id"]
    assert client.put(prefix + f"/accounts/{other['id']}/plans/{plan_id}", json={"name": "wrong"}).status_code == 404
    assert client.put(prefix + f"/accounts/{account['id']}/plans/{plan_id}", json={"name": "saved", "modules": []}).status_code == 200
    assert client.delete(prefix + f"/accounts/{account['id']}/plans/{plan_id}").status_code == 200


def test_share_can_delete_only_owned_queued_run(client, account, app):
    other = client.post("/api/v1/accounts", json={"name": "other"}).json()
    own_run = client.post("/api/v1/runs", json={"account_id": account["id"], "task_id": "cloud_time"}).json()
    other_run = client.post("/api/v1/runs", json={"account_id": other["id"], "task_id": "cloud_time"}).json()
    _, prefix = share(client, account["id"])
    assert client.delete(prefix + f"/runs/{other_run['id']}").status_code == 404
    assert client.delete(prefix + f"/runs/{own_run['id']}").status_code == 200
    with app.state.sessions() as db:
        assert db.get(Run, own_run["id"]) is None
        assert db.get(Run, other_run["id"]) is not None
