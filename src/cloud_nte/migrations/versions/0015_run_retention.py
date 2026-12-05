"""Retain recordings and results on independent schedules."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"


def upgrade():
    op.add_column("runs", sa.Column("recording_purged_at", sa.Float(), nullable=True))
    op.add_column("runs", sa.Column("result_purged_at", sa.Float(), nullable=True))
    op.execute("UPDATE runs SET recording_purged_at = diagnostics_purged_at WHERE diagnostics_purged_at IS NOT NULL")
    op.create_index("ix_runs_created_id", "runs", ["created_at", "id"])


def downgrade():
    op.drop_index("ix_runs_created_id", table_name="runs")
    op.drop_column("runs", "result_purged_at")
    op.drop_column("runs", "recording_purged_at")
