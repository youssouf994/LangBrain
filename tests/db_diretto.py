"""
Accesso diretto al database di un test, per i test che lo ispezionano o lo modificano "a mano" (fuori dall'applicazione).

Ogni database temporaneo dei test è uno schema Postgres (`tests/pg_isolamento.py`): qui ci si collega a quello schema con
psycopg, in modo sincrono, come faceva `sqlite3` quando i test giravano su SQLite.

    with connetti(percorso) as db:
        db.execute("UPDATE agents_registry SET parent_agent_name = ? WHERE name = ?", ("x", "organo"))
        n = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

I segnaposto `?` sono tradotti in `%s` (psycopg). All'uscita dal `with` la transazione è confermata (annullata se c'è
un'eccezione) e la connessione si chiude. `tabelle`, `colonne` e `indici` sostituiscono `sqlite_master` e `PRAGMA`.
"""

import contextlib
from typing import Iterator

import psycopg

from app.core import archivio


def _schema(percorso: str) -> str:
    schema = archivio.schema_dell_url(archivio.url_database(percorso))
    if not schema:
        raise RuntimeError(f"'{percorso}' non è un database di test isolato in uno schema.")
    return schema


class _Connessione:
    def __init__(self, connessione: psycopg.Connection):
        self._c = connessione

    def execute(self, sql: str, parametri: tuple | list = ()):
        return self._c.execute(sql.replace("?", "%s"), tuple(parametri))


@contextlib.contextmanager
def connetti(percorso: str) -> Iterator[_Connessione]:
    """Connessione allo schema del database `percorso` (creato se manca): commit all'uscita, rollback se c'è un errore."""
    schema = _schema(percorso)
    with psycopg.connect(archivio.url_per_psycopg(percorso)) as connessione:
        connessione.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')  # nome generato dai test (esadecimale)
        yield _Connessione(connessione)


def tabelle(percorso: str) -> set[str]:
    with connetti(percorso) as db:
        return {r[0] for r in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ?",
                                         (_schema(percorso),))}


def colonne(percorso: str, tabella: str) -> set[str]:
    with connetti(percorso) as db:
        return {r[0] for r in db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = ? AND table_name = ?",
            (_schema(percorso), tabella))}


def indici(percorso: str, tabella: str | None = None) -> set[str]:
    sql = "SELECT indexname FROM pg_indexes WHERE schemaname = ?"
    parametri: tuple = (_schema(percorso),)
    if tabella:
        sql += " AND tablename = ?"
        parametri += (tabella,)
    with connetti(percorso) as db:
        return {r[0] for r in db.execute(sql, parametri)}
