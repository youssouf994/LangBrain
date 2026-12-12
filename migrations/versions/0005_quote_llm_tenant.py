"""Tabelle `llm_usage` (token dei modelli per tenant e mese) e `tenant_plans` (prova o chiave propria di ogni tenant);
colonna `waiting_reason` di `work_queue` (perché un lavoro pronto non parte).

Revisione: 0005
Precedente: 0004
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ispettore = inspect(op.get_bind())
    if "waiting_reason" not in {c["name"] for c in ispettore.get_columns("work_queue")}:
        op.add_column("work_queue", sa.Column("waiting_reason", sa.Text()))
    if not ispettore.has_table("llm_usage"):
        op.create_table(
            "llm_usage",
            sa.Column("tenant_id", sa.String(100), primary_key=True),
            sa.Column("month", sa.String(7), primary_key=True),
            sa.Column("provider", sa.String(100), primary_key=True),
            sa.Column("tokens_in", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
            sa.Column("tokens_out", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
            sa.Column("calls", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
    if not ispettore.has_table("tenant_plans"):
        op.create_table(
            "tenant_plans",
            sa.Column("tenant_id", sa.String(100), primary_key=True),
            sa.Column("plan", sa.String(20), nullable=False, server_default=sa.text("'trial'")),
            sa.Column("trial_jobs", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("trial_tokens", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
            sa.Column("jobs_done", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("tokens_total", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
            sa.Column("monthly_token_limit", sa.BigInteger()),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("tenant_plans")
    op.drop_table("llm_usage")
    op.drop_column("work_queue", "waiting_reason")
