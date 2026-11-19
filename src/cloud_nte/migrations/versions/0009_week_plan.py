"""Account week planner preferences and retirement of standalone cloud timers."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"


def upgrade():
    op.add_column(
        "accounts", sa.Column("week_settings", sa.JSON(), nullable=False, server_default="{}")
    )
    op.execute(
        "UPDATE schedules SET enabled = 0, next_run_at = NULL "
        "WHERE task_id IN ('cloud_management', 'cloud_time')"
    )


def downgrade():
    op.drop_column("accounts", "week_settings")
