"""Remember verified heist camera settings independently for each account."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade():
    op.add_column("account_automation", sa.Column(
        "heist_camera", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))


def downgrade():
    raise RuntimeError("请使用升级前的数据库备份回退")
