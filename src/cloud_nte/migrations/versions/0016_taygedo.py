"""Independent Taygedo accounts and check-in history."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"


def upgrade():
    op.create_table(
        "taygedo_accounts",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("note", sa.String(200), nullable=False),
        sa.Column("phone", sa.String(16), nullable=False),
        sa.Column("credentials", sa.Text, nullable=False),
        sa.Column("device", sa.JSON, nullable=False),
        sa.Column("auth_status", sa.String(16), nullable=False),
        sa.Column("tasks", sa.JSON, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("daily_time", sa.String(5), nullable=False),
        sa.Column("scheduled_day", sa.String(10), nullable=False),
        sa.Column("result_day", sa.String(10), nullable=False),
        sa.Column("results", sa.JSON, nullable=False),
        sa.Column("last_results", sa.JSON, nullable=False),
        sa.Column("last_status", sa.String(16), nullable=False),
        sa.Column("last_run_at", sa.Float),
        sa.Column("created_at", sa.Float, nullable=False),
    )
    op.create_table(
        "taygedo_checkin_logs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "taygedo_account_id",
            sa.String(32),
            sa.ForeignKey("taygedo_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("day", sa.String(10), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("details", sa.JSON, nullable=False),
        sa.Column("error", sa.Text, nullable=False),
        sa.Column("started_at", sa.Float, nullable=False),
        sa.Column("finished_at", sa.Float, nullable=False),
    )
    op.create_index(
        "ix_taygedo_history", "taygedo_checkin_logs", ["taygedo_account_id", "started_at"]
    )


def downgrade():
    op.drop_table("taygedo_checkin_logs")
    op.drop_table("taygedo_accounts")
