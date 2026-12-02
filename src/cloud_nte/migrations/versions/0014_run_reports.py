"""Freeze notification reports and track finalized diagnostic retention."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"


def upgrade():
    op.add_column("notification_deliveries", sa.Column("payload", sa.JSON(), nullable=True))
    op.add_column("runs", sa.Column("diagnostics_purged_at", sa.Float(), nullable=True))


def downgrade():
    op.drop_column("runs", "diagnostics_purged_at")
    op.drop_column("notification_deliveries", "payload")
