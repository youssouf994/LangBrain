"""Colonna `ambito` in `hitl_scadenze`: ogni grafo vede e cancella solo le proprie scadenze.

Prima la tabella non diceva a quale grafo appartenesse una scadenza: un `GestoreTimerHitl` che non trovava l'interrupt nel suo grafo
la considerava chiusa e la cancellava, anche se era di un altro grafo. Le righe esistenti sono del grafo del core (`langbrain`).
La chiave primaria diventa (`ambito`, `thread_id`): due grafi possono usare lo stesso id di thread.

Revisione: 0003
Precedente: 0002
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TABELLA = "hitl_scadenze"
AMBITO_DEL_CORE = "langbrain"


def _chiave_primaria() -> tuple[str | None, list[str]]:
    vincolo = inspect(op.get_bind()).get_pk_constraint(TABELLA)
    return vincolo.get("name"), list(vincolo.get("constrained_columns") or [])


def upgrade() -> None:
    colonne = {c["name"] for c in inspect(op.get_bind()).get_columns(TABELLA)}
    if "ambito" not in colonne:
        op.add_column(TABELLA, sa.Column("ambito", sa.String(100), nullable=False,
                                         server_default=sa.text(f"'{AMBITO_DEL_CORE}'")))
    nome, colonne_chiave = _chiave_primaria()
    if colonne_chiave != ["ambito", "thread_id"]:
        if nome:
            op.drop_constraint(nome, TABELLA, type_="primary")
        op.create_primary_key(f"{TABELLA}_pkey", TABELLA, ["ambito", "thread_id"])


def downgrade() -> None:
    # Le scadenze degli altri grafi non avrebbero più posto nella tabella con la chiave di prima.
    op.execute(sa.text(f"DELETE FROM {TABELLA} WHERE ambito <> '{AMBITO_DEL_CORE}'"))
    nome, _ = _chiave_primaria()
    if nome:
        op.drop_constraint(nome, TABELLA, type_="primary")
    op.drop_column(TABELLA, "ambito")
    op.create_primary_key(f"{TABELLA}_pkey", TABELLA, ["thread_id"])
