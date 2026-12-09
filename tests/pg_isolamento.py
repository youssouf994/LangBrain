"""
Database dei test: Postgres, uno SCHEMA per ogni database temporaneo.

La suite richiede `TEST_PG_URL=postgresql://...` (un database di PROVA). Il database predefinito dei test e ogni database
temporaneo indicato con un percorso di file (`os.path.join(cartella, "x.db")`, il modo in cui i test si isolano) diventano
uno schema proprio dentro quel Postgres (`?lb_schema=...`): i test restano isolati e il codice sotto test è esattamente
quello di produzione. A fine sessione gli schemi creati vengono eliminati.

Locale:  docker compose -f docker-compose.test.yml up -d
         TEST_PG_URL=postgresql://postgres:prova@localhost:55433/langbrain_test python -m pytest tests
"""

import hashlib
import os
import sys

URL_BASE = (os.getenv("TEST_PG_URL") or "").strip()
_SEPARATORE = "&" if "?" in URL_BASE else "?"
_schemi: set[str] = set()


def richiedi() -> None:
    """Ferma la sessione con le istruzioni se manca il Postgres di prova."""
    if not URL_BASE:
        import pytest

        pytest.exit(
            "TEST_PG_URL non è impostato: i test girano su un Postgres di PROVA (SQLite non è più supportato).\n"
            "  docker compose -f docker-compose.test.yml up -d\n"
            "  TEST_PG_URL=postgresql://postgres:prova@localhost:55433/langbrain_test python -m pytest tests",
            returncode=4)


def url_schema(nome: str) -> str:
    """L'URL del Postgres di prova isolato nello schema `nome` (che verrà eliminato a fine sessione)."""
    _schemi.add(nome)
    return f"{URL_BASE}{_SEPARATORE}lb_schema={nome}"


def url_predefinito() -> str:
    """Il database predefinito della sessione (`DB_PATH` dei test): uno schema proprio per processo."""
    return url_schema("t_predefinito_" + hashlib.md5(f"{os.getpid()}".encode()).hexdigest()[:10])


def installa() -> None:
    """Fa mappare a `archivio.url_database` ogni percorso di file su uno schema Postgres dedicato."""
    from app.core import archivio

    originale = archivio.url_database

    def url_su_postgres(percorso=None):
        if percorso and "://" not in str(percorso):
            return originale(url_schema("t_" + hashlib.md5(os.path.abspath(str(percorso)).encode()).hexdigest()[:16]))
        return originale(percorso)

    url_su_postgres.originale = originale  # per i test dell'archivio, che provano la funzione vera
    archivio.url_database = url_su_postgres

    # Ogni test asincrono ha il suo event loop, e una connessione asyncpg resta legata al loop che l'ha aperta: senza pool
    # (una connessione per operazione) un motore riusato da un test all'altro non porta con sé connessioni di un loop morto.
    from sqlalchemy.pool import NullPool

    crea_originale = archivio.create_async_engine

    def crea_senza_pool(url, **opzioni):
        for chiave in ("pool_size", "max_overflow", "pool_pre_ping"):
            opzioni.pop(chiave, None)
        opzioni["poolclass"] = NullPool
        return crea_originale(url, **opzioni)

    archivio.create_async_engine = crea_senza_pool

    if sys.platform == "win32":  # psycopg asincrono (checkpointer) non funziona con il ProactorEventLoop
        import asyncio

        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def prima_di_ogni_test() -> None:
    """Dimentica i motori del test precedente (senza pool non hanno connessioni da chiudere): ognuno riparte dal suo event loop."""
    from app.core import archivio

    archivio._motori.clear()


def pulisci() -> None:
    """Toglie gli schemi creati dalla sessione (il database di prova resta pulito)."""
    if not URL_BASE or not _schemi:
        return
    try:
        import psycopg
        from app.core import archivio

        with psycopg.connect(archivio.url_per_psycopg(URL_BASE), autocommit=True) as conn:
            for schema in sorted(_schemi):
                conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    except Exception as errore:  # la pulizia non deve far fallire la suite
        print(f"[pg_isolamento] pulizia degli schemi non riuscita: {errore}")
