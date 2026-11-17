"""Independent checklists and immutable execution snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    op.add_column("runs", sa.Column("config_snapshot", sa.JSON(), nullable=False,
                                   server_default="{}"))
    op.create_table(
        "routine_plans",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("account_id", sa.String(32), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_routine_plans_account_id", "routine_plans", ["account_id"])
    op.create_index("uq_default_plan", "routine_plans", ["account_id"], unique=True,
                    sqlite_where=sa.text("is_default = 1"))
    op.create_table("app_preferences", sa.Column("key", sa.String(80), primary_key=True),
                    sa.Column("value", sa.JSON(), nullable=False))
    # Queue independent checklists; execution remains globally serial.
    op.drop_index("uq_runs_active_account", table_name="runs")
    op.create_index("uq_runs_running_account", "runs", ["account_id"], unique=True,
                    sqlite_where=sa.text("status = 'running'"))
    op.create_index("uq_runs_legacy_active", "runs", ["account_id"], unique=True,
                    sqlite_where=sa.text("status IN ('queued', 'running') AND task_id NOT IN ('routine_plan', 'daily_routine')"))


def downgrade():
    # Pending checklists cannot safely be collapsed into the old unique queue.
    raise RuntimeError("请使用升级前的数据库备份回退")
