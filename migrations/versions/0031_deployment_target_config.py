"""deployments.target_config: the target configuration a deployment ran with, so a rollback
restores the configuration together with the image.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-10 12:00:00

Existing deployments record no configuration ({}): rolling back to one runs the current target
configuration, as before, and says so.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0031"
down_revision: str | Sequence[str] | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "deployments",
        sa.Column("target_config", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("deployments", "target_config")
