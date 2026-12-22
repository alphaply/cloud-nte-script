"""Bind protagonist nicknames and separate remote codes from account redemption history."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"


def upgrade():
    op.add_column("accounts", sa.Column("protagonist_name", sa.String(40), nullable=True))
    op.create_table(
        "remote_redeem_codes",
        sa.Column("region", sa.String(16), primary_key=True),
        sa.Column("code", sa.String(64), primary_key=True),
        sa.Column("event", sa.String(120), nullable=False),
        sa.Column("rewards", sa.Text, nullable=False),
        sa.Column("expires_at", sa.String(40), nullable=True),
        sa.Column("verified_at", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("sources", sa.JSON, nullable=False),
        sa.Column("first_seen_at", sa.Float, nullable=False),
        sa.Column("updated_at", sa.Float, nullable=False),
        sa.CheckConstraint(
            "status IN ('checked', 'unconfirmed', 'expired')", name="ck_remote_code_status"
        ),
    )
    op.create_table(
        "account_redeem_code_states",
        sa.Column(
            "account_id",
            sa.String(32),
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("region", sa.String(16), primary_key=True),
        sa.Column("code", sa.String(64), primary_key=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("source", sa.String(24), nullable=False),
        sa.Column("game_feedback", sa.Text, nullable=False),
        sa.Column("redeemed_at", sa.Float, nullable=True),
        sa.Column("last_attempt_at", sa.Float, nullable=True),
        sa.Column("updated_at", sa.Float, nullable=False),
        sa.CheckConstraint(
            "status IN ('unredeemed', 'redeemed', 'already_used', 'expired', 'failed', 'ignored')",
            name="ck_account_code_status",
        ),
        sa.CheckConstraint(
            "source IN ('auto_game', 'manual_mark', 'sync')", name="ck_account_code_source"
        ),
    )


def downgrade():
    op.drop_table("account_redeem_code_states")
    op.drop_table("remote_redeem_codes")
    connection = op.get_bind()
    dialect = connection.dialect
    if dialect.name != "sqlite" or dialect.server_version_info >= (3, 35):
        op.drop_column("accounts", "protagonist_name")
        return

    # Older SQLite rebuilds accounts. Defer references from schedules, runs, etc.
    # until the replacement has its original name, then verify before committing.
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN")
    connection.exec_driver_sql("PRAGMA defer_foreign_keys=ON")
    with op.batch_alter_table("accounts") as batch:
        batch.drop_column("protagonist_name")
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first():
        raise RuntimeError("降级后存在无效的外键引用")
    connection.exec_driver_sql("PRAGMA defer_foreign_keys=OFF")
