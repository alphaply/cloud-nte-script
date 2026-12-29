from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

import httpx
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from cloud_nte.core import db
from cloud_nte.core.models import TaygedoAccount
from cloud_nte.taygedo import service
from cloud_nte.taygedo.client import CLOUD_KEY, ds, encrypt, sign

BASE = "/api/v1/taygedo"
ACCOUNTS = BASE + "/accounts"
PHONE = "13812345678"
PASSWORD = "test-password++"
SECRET = [PHONE, PASSWORD, "secret-access", "secret-refresh", "secret-laohu", "Authorization"]
SENSITIVE = " ".join(SECRET)
APP = "/apihub/api/signin"
TASKS = "/apihub/api/getUserTasks"
PASSWORD_LOGIN = "/openApi/secureLogin"
SMS_LOGIN = "/openApi/sms/new/login"
CLOUD = "/cloud/game/getUserInfo"
REFRESH = "/usercenter/api/refreshToken"


def clean(value):
    for secret in SECRET:
        assert secret not in str(value)


def test_protocol_vectors():
    assert sign(dict(z="中文", a="abc")) == "de180125c0b38d23631dcb31d24908b5"
    assert ds(123456, "abc123XY") == "123456,abc123XY,d52363077b16f42cd3af7985fc2f046c"
    assert encrypt("1234567890abcdef") == "yIvyQPYAILU0dHAKp7upF/BIzLZQUJeKMpSehOgNlzc="


def test_upgrade_from_0015(tmp_path):
    url = f"sqlite:///{tmp_path}/old.db"
    engine = create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(Path(db.__file__).parents[1] / "migrations"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0015")
        assert "taygedo_accounts" not in inspect(connection).get_table_names()
    engine.dispose()
    engine, _ = db.make_database(url)
    with engine.connect() as connection:
        head = ScriptDirectory.from_config(config).get_current_head()
        assert connection.scalar(text("select version_num from alembic_version")) == head
        assert {"taygedo_accounts", "taygedo_checkin_logs"} <= set(
            inspect(connection).get_table_names()
        )
    engine.dispose()


class Server:
    def __init__(self):
        self.paths = []
        self.devices = set()
        self.errors = {}
        self.signed = False
        self.coins_complete = False

    def __call__(self, request):
        path = request.url.path
        data = dict(parse_qsl(request.content.decode(), keep_blank_values=True))
        query = dict(request.url.params)
        self.paths.append(path)
        if request.url.host == "user.laohu.com":
            self.devices.add(data["deviceId"])
            supplied = data.pop("sign")
            assert supplied == (sign(data, CLOUD_KEY) if path == CLOUD else sign(data))
        else:
            assert request.url.host == "bbs-api.tajiduo.com"
            if not path.startswith("/apihub/awapi/"):
                self.devices.add(request.headers["deviceid"])
                ts, nonce, _ = request.headers["ds"].split(",")
                assert request.headers["ds"] == ds(ts, nonce)
            if path == REFRESH:
                assert request.headers["authorization"] == "secret-refresh"
            elif path != "/usercenter/api/login":
                assert request.headers["authorization"].startswith("secret-access")
        if self.errors.get(path):
            code = self.errors[path].pop(0)
            if isinstance(code, Exception):
                raise code
            return httpx.Response(
                code if code in (401, 402) else 200, json={"code": code, "msg": SENSITIVE}
            )
        if path == "/m/newApi/sendPhoneCaptchaWithOutLogin":
            assert data["cellphone"] == PHONE
            return httpx.Response(200, json={"code": 0})
        if path in (PASSWORD_LOGIN, SMS_LOGIN):
            if path == SMS_LOGIN:
                assert data["captcha"] == encrypt("123456") and data["cellphone"] == encrypt(PHONE)
            else:
                assert data["username"] == encrypt(PHONE) and data["password"] == encrypt(PASSWORD)
            return httpx.Response(
                200, json={"code": 0, "result": {"userId": 42, "token": "secret-laohu"}}
            )
        if path == CLOUD:
            assert data["token"] == "secret-laohu" and data["userId"] == "42"
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "result": {"perDayFirstLoginGiveDuration": 15, "remainedDuration": 87},
                },
            )
        result = {}
        if path in ("/usercenter/api/login", REFRESH):
            if path != REFRESH:
                assert data["token"] == "secret-laohu" and data["userIdentity"] == "42"
            result = {
                "accessToken": "secret-access" + str(len(self.paths)),
                "refreshToken": "secret-refresh",
                "uid": 17,
            }
        elif path == APP:
            assert data == {"communityId": "2"}
            result = {"goldCoin": 5, "exp": 2}
        elif path == "/usercenter/api/v2/getGameRoles":
            assert query == {"gameId": "1289"}
            result = {
                "roles": [{"gameId": 1256, "roleId": "wrong"}, {"gameId": 1289, "roleId": "right"}]
            }
        elif path == "/apihub/awapi/signin/state":
            assert query == {"gameId": "1289"}
            result = {"todaySign": self.signed, "days": int(self.signed)}
        elif path == "/apihub/awapi/sign":
            assert data == {"gameId": "1289", "roleId": "right"}
            self.signed = True
        elif path == "/apihub/awapi/sign/rewards":
            assert query == {"gameId": "1289", "roleId": "right"}
            result = [{"name": "方斯", "num": 100}]
        elif path == TASKS:
            result = {
                "task_list1": [
                    {"taskKey": k, "limitTimes": 1, "completeTimes": int(self.coins_complete)}
                    for k in ("browse_post_c", "like_post_c", "share")
                ]
            }
        elif path == "/bbs/api/getRecommendPostList":
            assert query["communityId"] == "2"
            result = {
                "posts": [
                    {"postId": "other", "communityId": 1},
                    {"postId": "liked", "selfOperation": {"liked": True}},
                    {"postId": "new"},
                ]
            }
        elif path == "/bbs/api/getPostFull":
            assert query == {"postId": "liked"}
        elif path == "/bbs/api/post/like":
            assert data == {"postId": "new"}
        elif path == "/bbs/api/post/share":
            assert data == {"postId": "liked", "platform": "qq"}
            self.coins_complete = True
        else:
            pytest.fail(path)
        return httpx.Response(200, json={"code": 0, "ok": True, "data": result})


@pytest.fixture
def server(client, app):
    server = Server()
    app.state.controller.taygedo.transport = httpx.MockTransport(server)
    return server


def create(client, **config):
    response = client.post(ACCOUNTS, json={"name": "测试", "tasks": {"coin_tasks": True}, **config})
    assert response.status_code == 200
    return ACCOUNTS + "/" + response.json()["id"]


def login(client, path, sms=False):
    if sms:
        assert client.post(path + "/login/sms/send", json={"phone": PHONE}).is_success
        response = client.post(path + "/login/sms/verify", json={"phone": PHONE, "code": "123456"})
    else:
        response = client.post(
            path + "/login/password", json={"phone": PHONE, "password": PASSWORD}
        )
    clean(response.text)
    assert response.json()["phone"] == "138****5678"


def test_all_tasks_secrets_logs_and_delete(client, server, settings, app, caplog):
    path = create(client, note=PHONE)
    login(client, path)
    response = client.post(path + "/checkin")
    log = response.json()
    assert log["status"] == "succeeded"
    assert "方斯 ×100" in log["details"]["game_signin"]["message"]
    assert "15 分钟，剩余 87 分钟" in log["details"]["cloud_duration"]["message"]
    assert len(server.devices) == 1
    assert not client.get("/api/v1/accounts").json()
    assert not app.state.controller.workers
    assert (settings.data_dir / "taygedo-secret.key").stat().st_mode & 0o777 == 0o600
    with app.state.sessions() as session:
        row = session.get(TaygedoAccount, path.split("/")[-1])
        clean(vars(row))
        assert row.credentials
    before = len(server.paths)
    assert client.post(path + "/checkin").json()["status"] == "skipped"
    assert len(server.paths) == before
    assert client.post(path + "/checkin", json={"force": True}).json()["status"] == "succeeded"
    assert server.paths.count(APP) == 2
    assert server.paths.count("/apihub/awapi/sign") == 1
    assert server.paths.count("/bbs/api/post/like") == 1
    assert client.get(path + "/logs?offset=2&limit=1").json() == [log]
    for item in (client.get(ACCOUNTS).text, client.get(BASE + "/logs").text, caplog.text):
        clean(item)
    assert client.delete(path).is_success
    assert client.get(BASE + "/logs").json() == []


@pytest.mark.parametrize("sms,code", [(False, 401), (True, 4011), (True, 402)])
def test_renew_partial_and_retry(client, server, sms, code):
    path = create(client)
    login(client, path, sms)
    server.errors = {APP: [code], CLOUD: [500]}
    log = client.post(path + "/checkin").json()
    clean(log)
    assert log["status"] == "partial"
    assert server.paths.count(APP) == 2
    assert server.paths.count(REFRESH if sms else PASSWORD_LOGIN) == (1 if sms else 2)
    assert len(server.devices) == 1
    assert client.post(path + "/checkin").json()["status"] == "succeeded"
    assert server.paths.count(APP) == 2
    assert client.get(ACCOUNTS).json()[0]["today_status"] == "succeeded"


@pytest.mark.parametrize("sms,previous", [(False, "ready"), (True, "ready"), (True, "required")])
def test_renewal_timeout_preserves_auth_and_defers_retry(client, server, app, sms, previous):
    path = create(client)
    login(client, path, sms)
    with app.state.sessions.begin() as db:
        db.get(TaygedoAccount, path.split("/")[-1]).auth_status = previous
    renew = REFRESH if sms else PASSWORD_LOGIN
    server.paths.clear()
    server.errors = {
        APP: [401], "/usercenter/api/v2/getGameRoles": [401],
        renew: [httpx.ReadTimeout(SENSITIVE)],
    }
    log = client.post(path + "/checkin").json()
    clean(log)
    for key in ("app_signin", "game_signin"):
        assert "网络请求失败" in log["details"][key]["message"]
    assert server.paths.count(renew) == 1
    assert client.get(ACCOUNTS).json()[0]["auth_status"] == previous
    server.errors = {APP: [401]}
    assert client.post(path + "/checkin").json()["status"] == "succeeded"
    assert server.paths.count(renew) == 2
    assert client.get(ACCOUNTS).json()[0]["auth_status"] == "ready"


def test_sms_expired_cloud_and_rejected_refresh(client, server):
    path = create(client)
    login(client, path, True)
    server.errors = {CLOUD: [10004]}
    log = client.post(path + "/checkin").json()
    assert log["status"] == "partial"
    assert log["details"]["cloud_duration"]["status"] == "skipped"
    assert "未保存密码" in log["details"]["cloud_duration"]["message"]
    assert client.post(path + "/checkin").json()["status"] == "skipped"
    assert server.paths.count(CLOUD) == 1
    server.errors = {APP: [401], REFRESH: [402]}
    clean(client.post(path + "/checkin", json={"force": True}).text)
    assert client.get(ACCOUNTS).json()[0]["auth_status"] == "required"


def test_schedule_batch_and_day_boundary(client, server, app, monkeypatch):
    stamp = datetime(2026, 5, 1, 8, 59, tzinfo=service.ZONE)
    monkeypatch.setattr(service, "now", lambda: stamp)
    path = create(client)
    login(client, path)
    disabled = create(client, enabled=False)
    login(client, disabled)
    assert len(server.devices) == 2
    svc = app.state.controller.taygedo

    def tick():
        client.portal.call(svc.tick)

    tick()
    assert not client.get(BASE + "/logs").json()
    stamp += timedelta(minutes=1)
    tick()
    tick()
    logs = client.get(BASE + "/logs").json()
    assert len(logs) == 1 and logs[0]["source"] == "schedule"
    stamp += timedelta(days=1)
    server.errors = {APP: [500]}
    tick()
    tick()
    assert len(client.get(BASE + "/logs").json()) == 2
    assert client.post(BASE + "/checkin-all").json()[0]["status"] == "succeeded"
    assert not client.get(disabled + "/logs").json()
    with svc.reserve(path.split("/")[-1]):
        assert client.post(path + "/checkin").status_code == 409
        assert client.delete(path).status_code == 409
    assert client.put(path, json={"name": "更新", "tasks": {"game_signin": False}}).json()["tasks"][
        "coin_tasks"
    ]


def test_validation_login_and_share(client, server, account):
    path = create(client)
    for extra in ({"unexpected": SENSITIVE}, {"password": ""}, {"phone": PHONE + "0"}):
        response = client.post(
            path + "/login/password", json={"phone": PHONE, "password": PASSWORD, **extra}
        )
        assert response.status_code == 422
        clean(response.text)
    server.errors = {PASSWORD_LOGIN: [500]}
    response = client.post(path + "/login/password", json={"phone": PHONE, "password": PASSWORD})
    assert response.status_code == 400
    clean(response.text)
    link = client.post(f"/api/v1/accounts/{account['id']}/share").json()
    prefix = "/api/v1/s/" + link["id"] + "/taygedo"
    token = urlparse(link["url"]).fragment[4:]
    assert client.post(f"/api/v1/shares/{link['id']}/session", json={"token": token}).is_success
    assert client.get(prefix + "/accounts").status_code == 403
    assert client.get(prefix + "/logs").status_code == 403
    assert client.post(prefix + "/checkin-all").status_code == 403
    client.post("/api/v1/auth/logout")
    assert client.get(ACCOUNTS).status_code == 401


def test_controller_registers_isolated_job(client, app):
    controller = app.state.controller
    client.portal.call(controller.start)
    job = controller.scheduler.get_job("taygedo")
    assert job.func == controller.taygedo.tick
    assert job.max_instances == 1 and job.coalesce


def test_forced_error_preserves_success_and_no_password_storage(client, app, server):
    import json

    path = create(client, tasks={"game_signin": False, "cloud_duration": False})
    response = client.post(
        path + "/login/password", json={"phone": PHONE, "password": PASSWORD, "remember": False}
    )
    assert response.is_success
    with app.state.sessions() as session:
        row = session.get(TaygedoAccount, path.split("/")[-1])
        saved = json.loads(app.state.controller.taygedo.cipher().decrypt(row.credentials))
        assert "password" not in saved
    assert client.post(path + "/checkin").json()["status"] == "succeeded"
    server.errors = {APP: [401, 500]}
    log = client.post(path + "/checkin", json={"force": True}).json()
    assert log["status"] == "failed"
    assert server.paths.count(PASSWORD_LOGIN) == 1
    assert server.paths.count(REFRESH) == 1
    row = client.get(ACCOUNTS).json()[0]
    assert row["today_status"] == "succeeded" and row["last_status"] == "failed"
    assert row["last_results"] == log["details"]
    assert client.post(path + "/checkin").json()["status"] == "skipped"


def test_malformed_upstream_and_bad_key(client, server, app, settings):
    path = create(client)
    login(client, path)
    svc = app.state.controller.taygedo
    svc.transport = httpx.MockTransport(lambda req: httpx.Response(200, json=[SENSITIVE]))
    response = client.post(path + "/login/password", json={"phone": PHONE, "password": PASSWORD})
    assert response.status_code == 400
    clean(response.text)
    (settings.data_dir / "taygedo-secret.key").unlink()
    log = client.post(path + "/checkin").json()
    assert log["status"] == "failed"
    assert "解密" in log["error"]
    assert client.get(ACCOUNTS).json()[0]["auth_status"] == "required"
    clean(log)
