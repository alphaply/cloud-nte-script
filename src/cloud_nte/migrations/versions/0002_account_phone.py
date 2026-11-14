"""Optional phone number for user-authorized login autofill."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.add_column("accounts", sa.Column("login_phone", sa.String(11), nullable=True))


def downgrade():
    op.drop_column("accounts", "login_phone")
