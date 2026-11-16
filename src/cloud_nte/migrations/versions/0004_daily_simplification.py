"""Retire F2 rewards from routines and automatic diagnostic/reading jobs."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    connection = op.get_bind()
    accounts = sa.table(
        "accounts", sa.column("id", sa.String), sa.column("routine_config", sa.JSON)
    )
    for account_id, config in connection.execute(
        sa.select(accounts.c.id, accounts.c.routine_config)
    ):
        if isinstance(config, dict) and "battle_pass" in config.get("steps", []):
            updated = {**config, "steps": [s for s in config["steps"] if s != "battle_pass"]}
            connection.execute(
                accounts.update().where(accounts.c.id == account_id).values(routine_config=updated)
            )
    schedules = sa.table(
        "schedules",
        sa.column("task_id", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("next_run_at", sa.Float),
    )
    connection.execute(
        schedules.update()
        .where(schedules.c.task_id.in_(["account_status", "cultivation_plan", "browser_probe"]))
        .values(enabled=False, next_run_at=None)
    )


def downgrade():
    # Do not unexpectedly restore removed rewards or enable old automatic jobs.
    pass
