"""evidence trust and calibration runtime

Evaluation results record how far their evidence can be trusted (judged, self_reported,
observed, verified), and calibration runs record the judge + provider settings they measured,
so a calibration only counts for results produced with the same settings (ADR-0018).

Existing results keep NULL (they are immutable); their level is derived from the evaluator
when metrics are computed. Existing calibration runs keep NULL: the provider settings they
used are not known, so they no longer count as calibration evidence.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-01 14:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("evaluation_results", sa.Column("trust", sa.String(16), nullable=True))
    op.create_check_constraint(
        "trust_valid",
        "evaluation_results",
        "trust IS NULL OR trust IN ('judged', 'self_reported', 'observed', 'verified')",
    )
    op.add_column("calibration_runs", sa.Column("runtime_digest", sa.String(80), nullable=True))
    op.add_column("calibration_runs", sa.Column("runtime", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("calibration_runs", "runtime")
    op.drop_column("calibration_runs", "runtime_digest")
    op.drop_constraint("trust_valid", "evaluation_results", type_="check")
    op.drop_column("evaluation_results", "trust")
