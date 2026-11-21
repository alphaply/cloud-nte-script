"""Optional display note, independent of the cloud account identity."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"


def upgrade():
    op.add_column("accounts", sa.Column("note", sa.String(200), nullable=False, server_default=""))


def downgrade():
    op.drop_column("accounts", "note")
