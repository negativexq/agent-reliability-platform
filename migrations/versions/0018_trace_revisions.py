"""trace revisions

Every ingest into a trace is a revision of it. The trace row counts them (`revision`), and each
span records the revision it arrived in (`ingest_revision`; a span sent again keeps its first).
A paged read of a trace stays on the revision it started from, so spans that arrive meanwhile,
even ones that started earlier, neither shift its pages nor slip into it.

Existing traces become revision 0 and their spans carry no revision (NULL, read as 0): both are
part of every read. Adding the columns rewrites neither table.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-02 21:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("traces", sa.Column("revision", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("spans", sa.Column("ingest_revision", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("spans", "ingest_revision")
    op.drop_column("traces", "revision")
