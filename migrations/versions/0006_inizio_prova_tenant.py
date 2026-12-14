"""Colonna `trial_started_at` di `tenant_plans`: quando è cominciata la prova del tenant (`[llm.prova] giorni`).

Revisione: 0006
Precedente: 0005
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "trial_started_at" not in {c["name"] for c in inspect(op.get_bind()).get_columns("tenant_plans")}:
        op.add_column("tenant_plans", sa.Column("trial_started_at", sa.DateTime()))


def downgrade() -> None:
    op.drop_column("tenant_plans", "trial_started_at")
