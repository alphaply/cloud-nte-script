from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError

from cloud_nte.core import db
from cloud_nte.core.models import Account, AccountRedeemCodeState, RemoteRedeemCode, Schedule

TABLES = {"remote_redeem_codes", "account_redeem_code_states"}


def assert_revision(connection, revision):
    assert connection.scalar(text("SELECT version_num FROM alembic_version")) == revision
    inspector = inspect(connection)
    columns = {c["name"]: c for c in inspector.get_columns("accounts")}
    if revision == "0016":
        assert "protagonist_name" not in columns
        assert TABLES.isdisjoint(inspector.get_table_names())
        return
    assert columns["protagonist_name"]["nullable"]
    assert columns["protagonist_name"]["type"].length == 40
    for model in (RemoteRedeemCode, AccountRedeemCodeState):
        table = model.__table__
        actual = inspector.get_columns(table.name)
        assert [(col["name"], str(col["type"]), col["nullable"]) for col in actual] == [
            (col.name, str(col.type), col.nullable) for col in table.columns
        ]
        assert inspector.get_pk_constraint(table.name)["constrained_columns"] == list(
            table.primary_key.columns.keys()
        )


@pytest.fixture
def database(tmp_path):
    engine, sessions = db.make_database(f"sqlite:///{tmp_path}/fresh.db")
    try:
        yield engine, sessions
    finally:
        engine.dispose()


def test_fresh_database(database):
    engine, _ = database
    with engine.connect() as connection:
        assert_revision(connection, "0017")
        assert connection.scalar(text("PRAGMA foreign_keys")) == 1


@pytest.mark.parametrize("legacy_sqlite", [False, True])
def test_upgrade_downgrade_and_reupgrade_preserve_existing_data(
    tmp_path, legacy_sqlite, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path}/existing.db")
    config = Config()
    config.set_main_option("script_location", str(Path(db.__file__).parents[1] / "migrations"))
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        with connection.begin():
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            command.upgrade(config, "0016")
            assert_revision(connection, "0016")
            connection.exec_driver_sql(
                "INSERT INTO accounts (id, name, enabled, auth_status, created_at) "
                "VALUES ('a', '原账号', 1, 'unknown', 1.0)"
            )
            connection.execute(
                Schedule.__table__.insert().values(account_id="a", task_id="x", cron="* * * * *")
            )
        with connection.begin():
            command.upgrade(config, "0017")
            assert_revision(connection, "0017")
            assert connection.scalar(select(Account.protagonist_name)) is None
            connection.execute(text("UPDATE accounts SET protagonist_name='昵称'"))
            connection.execute(
                AccountRedeemCodeState.__table__.insert().values(
                    account_id="a", region="国服", code="AB"
                )
            )
        if legacy_sqlite:
            monkeypatch.setattr(connection.dialect, "server_version_info", (3, 34, 1))
        with connection.begin():
            command.downgrade(config, "0016")
            assert_revision(connection, "0016")
        with connection.begin():
            command.upgrade(config, "0017")
            assert_revision(connection, "0017")
            assert connection.execute(select(Account.name, Account.protagonist_name)).one() == (
                "原账号",
                None,
            )
            assert connection.scalar(select(Schedule.account_id)) == "a"
            assert connection.scalar(select(AccountRedeemCodeState.code)) is None
            assert connection.scalar(text("PRAGMA foreign_keys")) == 1
            assert not connection.exec_driver_sql("PRAGMA foreign_key_check").all()
    engine.dispose()


def test_crud_keeps_catalog_separate_from_each_accounts_history(database):
    _, sessions = database
    sources = [{"name": "活动", "url": "https://example.org/event"}]
    with sessions.begin() as session:
        owner, other = Account(name="甲"), Account(name="乙", protagonist_name="昵称乙")
        session.add_all([owner, other])
        session.flush()
        assert owner.protagonist_name is None
        owner.protagonist_name = "昵称甲"
        for region in ("国服", "国际服"):
            session.add(
                RemoteRedeemCode(
                    region=region,
                    code="Ab12",
                    event="开服",
                    rewards="奖励",
                    verified_at="2026-12-12",
                    status="checked",
                    sources=sources,
                )
            )
            for account in (owner, other):
                session.add(
                    AccountRedeemCodeState(account_id=account.id, region=region, code="Ab12")
                )

    key = ("国服", "Ab12")
    with sessions.begin() as session:
        assert session.get(Account, owner.id).protagonist_name == "昵称甲"
        code = session.get(RemoteRedeemCode, key)
        assert code.sources == sources and code.expires_at is None
        first_seen = code.first_seen_at
        code.rewards = "补充奖励"
        code.expires_at = "2027-01-01T00:00:00Z"
        state = session.get(AccountRedeemCodeState, (owner.id, *key))
        assert (state.status, state.source, state.game_feedback) == ("unredeemed", "sync", "")
        assert state.last_attempt_at is None and state.redeemed_at is None
        state.status, state.source, state.game_feedback = "redeemed", "auto_game", "成功"
        state.last_attempt_at, state.redeemed_at = 1.0, 2.0
    with sessions.begin() as session:
        code = session.get(RemoteRedeemCode, key)
        assert (code.rewards, code.first_seen_at) == ("补充奖励", first_seen)
        state = session.get(AccountRedeemCodeState, (owner.id, *key))
        assert (state.status, state.source, state.game_feedback) == (
            "redeemed",
            "auto_game",
            "成功",
        )
        assert (state.last_attempt_at, state.redeemed_at) == (1.0, 2.0)
        session.delete(code)
        session.delete(session.get(AccountRedeemCodeState, (other.id, "国际服", "Ab12")))
    with sessions.begin() as session:
        assert session.get(RemoteRedeemCode, key) is None
        assert session.get(AccountRedeemCodeState, (owner.id, *key)).status == "redeemed"
        session.delete(session.get(Account, owner.id))
    with sessions() as session:
        assert session.get(Account, owner.id) is None
        remaining = session.scalars(select(AccountRedeemCodeState)).one()
        assert (remaining.account_id, remaining.region, remaining.status) == (
            other.id,
            "国服",
            "unredeemed",
        )
        assert session.scalars(select(RemoteRedeemCode)).one().region == "国际服"


@pytest.mark.parametrize("invalid", [{"status": "checked"}, {"source": "remote"}])
def test_account_state_rejects_unknown_values(database, invalid):
    _, sessions = database
    with sessions.begin() as session:
        owner = Account(name="甲")
        session.add(owner)
    with (
        pytest.raises(IntegrityError, match="CHECK constraint failed"),
        sessions.begin() as session,
    ):
        session.add(
            AccountRedeemCodeState(account_id=owner.id, region="国服", code="AB", **invalid)
        )
