"""Per-account notification overrides and pending delivery receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"


def upgrade():
    op.add_column("accounts", sa.Column("notification_settings", sa.JSON(), nullable=True))
    op.create_table(
        "notification_deliveries",
        sa.Column(
            "run_id", sa.String(32), sa.ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("channel", sa.String(16), primary_key=True),
        sa.Column("revision", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
    )
    op.create_index("ix_notification_deliveries_status", "notification_deliveries", ["status"])


def downgrade():
    op.drop_table("notification_deliveries")
    op.drop_column("accounts", "notification_settings")
