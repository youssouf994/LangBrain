"""
Checkpointer LangGraph persistente.

Usa `AsyncPostgresSaver` su un pool di connessioni dedicato, nello stesso database dell'applicazione (`LANGBRAIN_DB_URL`).
Le tabelle dei checkpoint conservano thread, stato e interrupt HITL pendenti, che sopravvivono a riavvii e ricompilazioni
del grafo. Il pool va aperto nel lifespan dell'applicazione e chiuso allo spegnimento.

Con più processi (`python -m app.serve --workers N`) lo stato che prima stava solo in memoria (configurazione HITL,
valore degli effettori simulati, grafo compilato) è condiviso: vedi `app/core/multiprocesso.py`.

Scritture in parallelo: `AsyncPostgresSaver` ha UN `asyncio.Lock` per istanza e lo prende a ogni operazione, quindi tutte le scritture
dei checkpoint del processo andavano in fila (circa 25 ms l'una verso un Postgres in Docker Desktop). Il lock serve solo quando il saver
usa UNA connessione; con un pool ogni operazione ne prende una sua, e `senza_lock_globale` lo toglie (vedi lì le condizioni).

Nota per Windows: psycopg asincrono non funziona con il ProactorEventLoop; per Postgres in locale su Windows serve il
SelectorEventLoop (`asyncio.WindowsSelectorEventLoopPolicy`). Su Linux (Docker, server) non c'è nulla da fare.
"""

import contextlib
import inspect
import logging
import re
from typing import Any

from app.core import archivio
from app.db.database import DB_PATH

logger = logging.getLogger(__name__)

# Attesa massima (secondi) per aprire il pool di connessioni.
TIMEOUT_DB_SECONDI = 30.0

# Tabelle del checkpointer.
_TABELLE = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")

# Un uso di `self.lock` che non sia la sua creazione (`self.lock = ...`).
_USO_DEL_LOCK = re.compile(r"self\.lock\b(?!\s*=[^=])")

_pool: Any | None = None  # psycopg_pool.AsyncConnectionPool
_saver: Any | None = None  # AsyncPostgresSaver
_percorso_aperto: str | None = None


async def apri_checkpointer(db_path: str | None = DB_PATH):
    """
    Apre il checkpointer sul database indicato e crea le tabelle se mancano.
    Chiamarla di nuovo con lo stesso database restituisce l'istanza già aperta.
    """
    global _pool, _saver, _percorso_aperto
    if _saver is not None and _percorso_aperto == db_path:
        return _saver
    if _saver is not None:
        await chiudi_checkpointer()

    saver, pool = await _apri_postgres(db_path)
    _pool, _saver, _percorso_aperto = pool, saver, db_path
    logger.info("[Checkpointer] Persistenza LangGraph attiva su %s", archivio.url_mascherato(db_path))
    return saver


async def _apri_postgres(db_path: str | None):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    # Le impostazioni richieste da AsyncPostgresSaver: autocommit, nessuna istruzione preparata, righe come dizionari.
    pool = AsyncConnectionPool(conninfo=archivio.url_per_psycopg(db_path), min_size=1, max_size=5, open=False,
                               kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
    try:
        await pool.open(wait=True, timeout=TIMEOUT_DB_SECONDI)
        schema = archivio.schema_dell_url(archivio.url_database(db_path))
        if schema:  # database isolato in uno schema (test): lo schema esiste prima che il checkpointer crei le tabelle
            async with pool.connection() as conn:
                await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        saver = senza_lock_globale(AsyncPostgresSaver(pool))
        await saver.setup()
    except Exception:
        await pool.close()
        raise
    return saver, pool


def lock_usato_solo_per_la_connessione(classe=None) -> bool:
    """
    Vero se il lock del saver protegge soltanto l'uso della connessione: a parte la sua creazione, compare una volta sola nel
    sorgente della classe e delle sue basi, nel `_cursor` che prende la connessione. Se un aggiornamento di LangGraph (o una
    sottoclasse) lo usasse altrove, il lock resta (e un test lo segnala).
    """
    if classe is None:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver as classe
    usi = 0
    try:
        for base in classe.__mro__:
            if base.__module__ in ("builtins", "typing", "abc"):
                continue
            usi += len(_USO_DEL_LOCK.findall(inspect.getsource(base)))
        cursore = inspect.getsource(classe._cursor)
    except (OSError, TypeError, AttributeError):
        return False
    return usi == 1 and len(_USO_DEL_LOCK.findall(cursore)) == 1


def senza_lock_globale(saver):
    """
    Toglie il lock unico di `AsyncPostgresSaver` quando il saver usa un pool di connessioni: ogni operazione prende una connessione
    sua dal pool, quindi il lock metteva in fila senza motivo le scritture di thread diversi. Con una connessione singola o in
    modalità pipeline il lock resta (lì protegge davvero la connessione condivisa). Restituisce lo stesso saver.
    """
    from psycopg_pool import AsyncConnectionPool

    if isinstance(saver.conn, AsyncConnectionPool) and saver.pipe is None and lock_usato_solo_per_la_connessione(type(saver)):
        saver.lock = contextlib.nullcontext()
    elif isinstance(saver.conn, AsyncConnectionPool):
        logger.warning("[Checkpointer] Il lock di AsyncPostgresSaver è usato in modo diverso dal previsto: resta attivo "
                       "e le scritture dei checkpoint vanno in fila.")
    return saver


async def chiudi_checkpointer() -> None:
    """Chiude il pool del checkpointer. Sicura da chiamare anche se non è stato aperto."""
    global _pool, _saver, _percorso_aperto
    pool = _pool
    _pool = _saver = _percorso_aperto = None
    if pool is not None:
        await pool.close()


def get_checkpointer():
    """Restituisce il checkpointer aperto, oppure None se `apri_checkpointer()` non è stata chiamata."""
    return _saver


async def svuota_checkpoint() -> None:
    """Elimina tutti i thread persistiti (usato dal reset di sistema)."""
    if _pool is None:
        return
    async with _pool.connection() as conn:
        for tabella in _TABELLE:
            await conn.execute(f"DELETE FROM {tabella}")  # nomi fissi qui sopra, nessun valore esterno
