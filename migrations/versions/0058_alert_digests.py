"""alert_deliveries.digest_id: the message that tells many alerts at once (ADR-0019).

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-24 23:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0058"
down_revision: str | Sequence[str] | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUS = "alert_delivery_status_valid"


def upgrade() -> None:
    op.drop_constraint(STATUS, "alert_deliveries", type_="check")
    op.create_check_constraint(
        STATUS, "alert_deliveries", "status IN ('queued', 'sent', 'failed', 'grouped')"
    )
    op.add_column(
        "alert_deliveries",
        sa.Column(
            "digest_id",
            sa.UUID(),
            sa.ForeignKey("alert_deliveries.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_alert_deliveries_channel_created", "alert_deliveries", ["channel_id", "created_at"])
    op.create_index(
        "ix_alert_deliveries_digest",
        "alert_deliveries",
        ["digest_id"],
        postgresql_where=sa.text("digest_id IS NOT NULL"),
    )


def downgrade() -> None:
    # nothing sends them on their own any more, and the older code knows no other word for that
    op.execute("UPDATE alert_deliveries SET status = 'failed' WHERE status = 'grouped'")
    op.drop_constraint(STATUS, "alert_deliveries", type_="check")
    op.create_check_constraint(STATUS, "alert_deliveries", "status IN ('queued', 'sent', 'failed')")
    op.drop_index("ix_alert_deliveries_digest", table_name="alert_deliveries")
    op.drop_index("ix_alert_deliveries_channel_created", table_name="alert_deliveries")
    op.drop_column("alert_deliveries", "digest_id")
