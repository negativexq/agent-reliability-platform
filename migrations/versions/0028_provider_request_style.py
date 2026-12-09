"""provider request style

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-09 22:30:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | Sequence[str] | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "model_providers",
        sa.Column("request_style", sa.String(length=16), nullable=False, server_default="chat"),
    )
    op.create_check_constraint(
        "request_style_valid", "model_providers", "request_style IN ('chat', 'reasoning')"
    )


def downgrade() -> None:
    op.drop_constraint("request_style_valid", "model_providers", type_="check")
    op.drop_column("model_providers", "request_style")
