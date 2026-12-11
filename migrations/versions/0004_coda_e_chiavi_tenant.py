"""Tabelle `work_queue` (coda dei lavori dei tenant) e `tenant_keys` (chiavi dei dati dei tenant, cifrate).

Revisione: 0004
Precedente: 0003
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ispettore = inspect(op.get_bind())
    if not ispettore.has_table("work_queue"):
        op.create_table(
            "work_queue",
            sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
            sa.Column("tenant_id", sa.String(100), nullable=False),
            sa.Column("kind", sa.String(100), nullable=False),
            sa.Column("dedup_key", sa.Text()),
            sa.Column("payload", sa.Text(), nullable=False, server_default=sa.text("'{}'")),
            sa.Column("content", sa.LargeBinary()),
            sa.Column("filename", sa.Text()),
            sa.Column("status", sa.String(20), nullable=False, server_default=sa.text("'pending'")),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("max_attempts", sa.Integer(), nullable=False),
            sa.Column("error", sa.Text()),
            sa.Column("available_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("taken_at", sa.DateTime()),
            sa.Column("taken_by", sa.Text()),
            sa.Column("finished_at", sa.DateTime()),
        )
        op.create_index("idx_work_queue_ready", "work_queue", ["status", "available_at"])
        op.create_index("idx_work_queue_tenant", "work_queue", ["tenant_id", "status"])
        op.create_index("uq_work_queue_open_key", "work_queue", ["tenant_id", "kind", "dedup_key"], unique=True,
                        postgresql_where=sa.text("dedup_key IS NOT NULL AND status IN ('pending', 'running')"))
    if not ispettore.has_table("tenant_keys"):
        op.create_table(
            "tenant_keys",
            sa.Column("tenant_id", sa.String(100), primary_key=True),
            sa.Column("wrapped_key", sa.LargeBinary(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("tenant_keys")
    op.drop_table("work_queue")
