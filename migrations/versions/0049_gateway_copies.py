"""gateways.copy_of: another process of the same gateway (ADR-0041).

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-23 23:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | Sequence[str] | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("gateways", sa.Column("copy_of", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_gateways_copy_of_gateways", "gateways", "gateways", ["copy_of"], ["id"], ondelete="CASCADE"
    )
    op.create_index("ix_gateways_copy_of", "gateways", ["copy_of"])


def downgrade() -> None:
    op.drop_index("ix_gateways_copy_of", "gateways")
    op.drop_constraint("fk_gateways_copy_of_gateways", "gateways", type_="foreignkey")
    op.drop_column("gateways", "copy_of")
