"""model_requests: a record may be deleted once it is a day old, for the retention period.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-23 02:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0043"
down_revision: str | Sequence[str] | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DROP TRIGGER model_requests_immutable ON model_requests")
    op.execute(  # agentrel_forbid_mutation() comes from 0001
        "CREATE TRIGGER model_requests_immutable BEFORE UPDATE ON model_requests "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )
    op.execute(
        "CREATE TRIGGER model_requests_kept BEFORE DELETE ON model_requests FOR EACH ROW "
        "WHEN (OLD.received_at > now() - interval '1 day') EXECUTE FUNCTION agentrel_forbid_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER model_requests_kept ON model_requests")
    op.execute("DROP TRIGGER model_requests_immutable ON model_requests")
    op.execute(
        "CREATE TRIGGER model_requests_immutable BEFORE UPDATE OR DELETE ON model_requests "
        "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
    )
