"""deployments.behavior_digest: the behavioral fingerprint of a deployment (ADR-0024), the image
and the settings its target declares as behavior, so a release decision can name the agent it
evaluated and a deployment can be held to it.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-10 18:00:00

Existing deployments have none (NULL): their targets declared no behavior.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | Sequence[str] | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("deployments", sa.Column("behavior_digest", sa.String(71), nullable=True))


def downgrade() -> None:
    op.drop_column("deployments", "behavior_digest")
