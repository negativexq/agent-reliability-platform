"""api_keys.expires_at: a key may have an end. Keys made before have none.

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-22 22:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040"
down_revision: str | Sequence[str] | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    # without the column such a key would work for good
    op.execute("UPDATE api_keys SET revoked_at = now() WHERE expires_at IS NOT NULL AND revoked_at IS NULL")
    op.drop_column("api_keys", "expires_at")
