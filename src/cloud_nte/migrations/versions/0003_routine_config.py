"""Per-account daily routine, cultivation priority and weekday plans."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.add_column(
        "accounts", sa.Column("routine_config", sa.JSON(), nullable=False, server_default="{}")
    )


def downgrade():
    op.drop_column("accounts", "routine_config")
