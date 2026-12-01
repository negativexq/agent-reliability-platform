"""online evaluation revisions

A production trace can grow after it was checked: spans exported late or by another service.
Its evaluation is no longer one row per monitor and trace but one per revision. New spans
add a revision; earlier revisions stay as evidence (the table remains insert-only) and only
the newest one counts. Each revision records how many spans it saw and whether the trace was
complete (every span's parent present, and an ended root).

Existing evaluations become revision 1. Their span count is unknown (0), so the first new span
of such a trace checks it again; they are marked complete, which is what they were taken for.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-02 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "online_evaluations", sa.Column("revision", sa.Integer(), nullable=False, server_default="1")
    )
    op.add_column(
        "online_evaluations", sa.Column("span_count", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "online_evaluations",
        sa.Column("trace_complete", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.drop_constraint("online_evaluations_monitor_id_trace_id_key", "online_evaluations", type_="unique")
    op.create_unique_constraint(
        "uq_online_evaluations_revision", "online_evaluations", ["monitor_id", "trace_id", "revision"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_online_evaluations_revision", "online_evaluations", type_="unique")
    # fails while any trace has more than one revision: evidence is not deleted to downgrade
    op.create_unique_constraint(
        "online_evaluations_monitor_id_trace_id_key", "online_evaluations", ["monitor_id", "trace_id"]
    )
    op.drop_column("online_evaluations", "trace_complete")
    op.drop_column("online_evaluations", "span_count")
    op.drop_column("online_evaluations", "revision")
