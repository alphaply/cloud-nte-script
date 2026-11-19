"""Per-game-day patrols and per-game-week safe receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "overworld_periods",
        sa.Column("account_id", sa.String(32), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("game_uid", sa.String(64), primary_key=True),
        sa.Column("period", sa.String(20), primary_key=True),
        sa.Column("progress", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("overworld_periods")
