"""audit_chain and audit_checkpoints: an audit log that shows when it was changed (ADR-0033).

Entries made before are chained in the order of their time. What happened to them earlier cannot
be known.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-22 23:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041"
down_revision: str | Sequence[str] | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Must stay what modules/audit/chain.py PAYLOAD builds: a test compares the two.
APPEND = r"""
CREATE FUNCTION agentrel_audit_append(e audit_events) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    last_seq bigint;
    last_hash text;
BEGIN
    -- One writer per workspace at a time, until its commit is done.
    PERFORM pg_advisory_xact_lock(hashtextextended('agentrel.audit:' || e.workspace_id, 0));
    SELECT seq, hash INTO last_seq, last_hash FROM audit_chain
        WHERE workspace_id = e.workspace_id ORDER BY seq DESC LIMIT 1;
    last_seq := coalesce(last_seq, 0) + 1;
    INSERT INTO audit_chain (workspace_id, seq, event_id, hash, chained_at) VALUES (
        e.workspace_id, last_seq, e.id,
        encode(sha256(convert_to(coalesce(last_hash, repeat('0', 64)) || E'\n' || jsonb_build_object(
            'v', 1, 'seq', last_seq, 'workspace', e.workspace_id, 'id', e.id,
            'at', to_char(e.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
            'actor', e.actor, 'action', e.action, 'resource_type', e.resource_type,
            'resource_id', e.resource_id, 'resource_version', e.resource_version,
            'correlation_id', e.correlation_id, 'data', e.data
        )::text, 'UTF8')), 'hex'),
        clock_timestamp());
END $$
"""


def upgrade() -> None:
    op.create_table(
        "audit_chain",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False),
        sa.Column("chained_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["event_id"], ["audit_events.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workspace_id", "seq"),
        sa.UniqueConstraint("event_id", name="uq_audit_chain_event"),
    )
    op.create_table(
        "audit_checkpoints",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("key_id", sa.String(128), nullable=False),
        sa.Column("envelope", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "seq", "key_id", name="uq_audit_checkpoint"),
    )
    op.execute(APPEND)
    # no entry may slip in between the old ones and the trigger
    op.execute("LOCK TABLE audit_events IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        DO $$ DECLARE e audit_events; BEGIN
            FOR e IN SELECT * FROM audit_events ORDER BY created_at, id LOOP
                PERFORM agentrel_audit_append(e);
            END LOOP;
        END $$
    """)
    op.execute("""
        CREATE FUNCTION agentrel_audit_link() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN PERFORM agentrel_audit_append(NEW); RETURN NULL; END $$
    """)
    # Deferred: it runs at commit, when the transaction takes no more locks, so waiting for the
    # chain cannot end in a deadlock and the chain is held only while the commit is written.
    op.execute(
        "CREATE CONSTRAINT TRIGGER audit_events_chained AFTER INSERT ON audit_events "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION agentrel_audit_link()"
    )
    for table in ("audit_chain", "audit_checkpoints"):
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION agentrel_forbid_mutation()"
        )


def downgrade() -> None:
    op.execute("DROP TRIGGER audit_events_chained ON audit_events")
    op.execute("DROP FUNCTION agentrel_audit_link()")
    op.execute("DROP FUNCTION agentrel_audit_append(audit_events)")
    op.drop_table("audit_checkpoints")
    op.drop_table("audit_chain")
