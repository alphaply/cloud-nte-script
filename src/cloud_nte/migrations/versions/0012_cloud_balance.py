"""Last verified cloud time and membership for an account."""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"


def upgrade():
    op.add_column("accounts", sa.Column("cloud_balance", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("accounts", "cloud_balance")
