"""Account capabilities, durable automation state and concurrent workers."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    op.drop_index("uq_runs_legacy_active", table_name="runs")
    op.create_index("uq_runs_legacy_active", "runs", ["account_id"], unique=True,
                    sqlite_where=sa.text("status IN ('queued', 'running') AND task_id NOT IN ('routine_plan', 'daily_routine', 'cloud_management')"))
    op.create_table(
        "account_shares",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("account_id", sa.String(32), sa.ForeignKey("accounts.id"), unique=True, nullable=False),
        sa.Column("generation", sa.String(32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
    )
    op.create_table(
        "account_automation",
        sa.Column("account_id", sa.String(32), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("cloud", sa.JSON(), nullable=False),
        sa.Column("cloud_provisioned", sa.Boolean(), nullable=False),
        sa.Column("recovery", sa.JSON(), nullable=False),
    )
    op.create_table(
        "cloud_receipts",
        sa.Column("account_id", sa.String(32), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("receipt_id", sa.String(160), primary_key=True),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )


def downgrade():
    raise RuntimeError("请使用升级前的数据库备份回退")
