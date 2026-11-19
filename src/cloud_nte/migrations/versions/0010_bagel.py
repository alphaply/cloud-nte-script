"""Keep confirmed and in-flight Bagel actions across daily runs."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"


def upgrade():
    op.create_table(
        "bagel_days",
        sa.Column("account_id", sa.String(32), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("game_uid", sa.String(64), primary_key=True),
        sa.Column("game_date", sa.String(10), primary_key=True),
        sa.Column("progress", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("bagel_days")
