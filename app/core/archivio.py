"""
Archivio: l'unico punto da cui il core (e i nodi) aprono il database.

Il database è Postgres, indicato da `LANGBRAIN_DB_URL=postgresql://...` (Scaleway, Supabase, RDS, un container locale...).
SQLite non è più supportato. Le query si scrivono con SQLAlchemy Core: i valori viaggiano sempre come parametri legati dal
driver, mai incollati nel testo SQL, e segnaposto, upsert e tipi sono tradotti dal dialetto, non da codice nostro.

  - `url_database(percorso)`: l'URL SQLAlchemy asincrono (`None` = il database configurato in `LANGBRAIN_DB_URL`).
  - `motore(percorso)`: l'`AsyncEngine` per quel database (uno per URL, riusato).
  - `chiudi_motori()`: chiude tutti i motori (spegnimento dell'applicazione, fine dei test).
  - `url_per_psycopg(percorso)`: URL nel formato di psycopg, per il checkpointer LangGraph.

Un nodo non scrive mai una stringa di connessione: chiede il motore all'archivio. Il segreto dell'URL non finisce nei log
(`url_mascherato`).
"""

import logging
import os
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import event
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

logger = logging.getLogger(__name__)

# Attesa massima (secondi) per aprire il pool di connessioni.
TIMEOUT_DB_SECONDI = 30.0

_motori: dict[str, AsyncEngine] = {}


class ErroreConfigurazioneDb(RuntimeError):
    """La scelta del database è incompleta o incoerente: l'avvio si ferma con un messaggio chiaro."""


def _e_url(valore: str) -> bool:
    return "://" in valore


def url_configurato() -> str:
    """L'URL di Postgres (`LANGBRAIN_DB_URL`). Se manca solleva `ErroreConfigurazioneDb`."""
    valore = (os.getenv("LANGBRAIN_DB_URL") or "").strip()
    if not valore:
        raise ErroreConfigurazioneDb(
            "LANGBRAIN_DB_URL non è impostata: LangBrain usa solo Postgres "
            "(es. postgresql://utente:password@host:5432/database). In locale: `docker compose up -d postgres` e l'URL come in "
            ".env.example.")
    return valore


def _avvisa_variabili_dismesse() -> None:
    """`LANGBRAIN_DB_BACKEND`, `DATABASE_URL` e un `DB_PATH` a file non si usano più: lo si dice, senza fallback silenzioso."""
    scelto = (os.getenv("LANGBRAIN_DB_BACKEND") or "").strip().lower()
    if scelto and scelto not in ("postgres", "postgresql", "pg"):
        raise ErroreConfigurazioneDb(
            f"LANGBRAIN_DB_BACKEND='{scelto}': SQLite non è più supportato. Togli la variabile e imposta LANGBRAIN_DB_URL.")
    if scelto:
        logger.warning("LANGBRAIN_DB_BACKEND non serve più (il database è sempre Postgres): puoi toglierla.")
    percorso = (os.getenv("DB_PATH") or "").strip()
    if percorso and not _e_url(percorso):
        raise ErroreConfigurazioneDb(
            f"DB_PATH='{percorso}' indica un file SQLite, che non è più supportato: togli DB_PATH dal .env e imposta "
            "LANGBRAIN_DB_URL (postgresql://...).")
    if (os.getenv("DATABASE_URL") or "").strip() and not (os.getenv("LANGBRAIN_DB_URL") or "").strip():
        logger.warning("DATABASE_URL è impostata ma il nucleo non la legge: usa LANGBRAIN_DB_URL con lo stesso URL.")


def verifica_configurazione() -> None:
    """
    Da chiamare all'avvio: rifiuta una scelta di database incompleta (URL mancante o non Postgres, variabili di SQLite
    rimaste impostate).
    """
    _avvisa_variabili_dismesse()
    if not url_database().startswith("postgresql"):
        raise ErroreConfigurazioneDb("LANGBRAIN_DB_URL deve essere un URL postgresql://...")


def url_database(percorso: str | None = None) -> str:
    """
    L'URL SQLAlchemy asincrono del database: `percorso` se è un URL Postgres, altrimenti (`None`) `LANGBRAIN_DB_URL`.
    Un percorso di file è un errore: era un database SQLite, che non è più supportato.
    """
    if not percorso:
        return _normalizza(url_configurato())
    if _e_url(percorso):
        return _normalizza(percorso)
    raise ErroreConfigurazioneDb(
        f"'{percorso}' è un percorso di file (SQLite), che non è più supportato: usa un URL postgresql://... "
        "(LANGBRAIN_DB_URL).")


def _normalizza(url: str) -> str:
    """Porta l'URL al driver asincrono (`postgresql://` -> `postgresql+asyncpg://`)."""
    schema, resto = url.split("://", 1)
    base = schema.split("+", 1)[0].lower()
    if base in ("postgres", "postgresql"):
        return "postgresql+asyncpg://" + _traduci_ssl(resto)
    raise ErroreConfigurazioneDb(f"Database non supportato: '{base}' (solo postgresql; SQLite non è più supportato).")


def _traduci_ssl(resto: str) -> str:
    """asyncpg non conosce `sslmode=` di libpq: lo traduce nel parametro `ssl=` che capisce."""
    parti = urlsplit("//" + resto)
    domanda = [(k, v) for k, v in parse_qsl(parti.query, keep_blank_values=True)]
    tradotta = []
    for chiave, valore in domanda:
        if chiave == "sslmode":
            tradotta.append(("ssl", "false" if valore == "disable" else valore))
        else:
            tradotta.append((chiave, valore))
    return urlunsplit(("", parti.netloc, parti.path, urlencode(tradotta), ""))[2:]


# Parametro dell'URL di Postgres che isola il database in uno schema (`?lb_schema=nome`): serve ai test, che danno a ogni
# database temporaneo il suo schema nello stesso database Postgres, e a chi vuole più istanze nello stesso database.
PARAMETRO_SCHEMA = "lb_schema"


_NOME_SCHEMA = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def url_con_schema(schema: str, url: str | None = None) -> str:
    """
    L'URL del database configurato (o di `url`) isolato nello schema `schema`: per le demo e gli scenari che non devono
    toccare i dati veri (prima era un file SQLite a parte). Lo schema si crea da solo al primo collegamento.
    """
    if not _NOME_SCHEMA.match(schema):
        raise ValueError(f"Nome di schema non valido: '{schema}' (minuscole, cifre e _, al massimo 63 caratteri).")
    base = url or url_configurato()
    return f"{base}{'&' if '?' in base else '?'}{PARAMETRO_SCHEMA}={schema}"


def schema_dell_url(url: str) -> str | None:
    return make_url(url).query.get(PARAMETRO_SCHEMA)


def url_per_psycopg(percorso: str | None = None) -> str:
    """URL `postgresql://...` per psycopg (il checkpointer LangGraph usa quello), con `sslmode` di libpq."""
    url = make_url(url_database(percorso))
    if not url.drivername.startswith("postgresql"):
        raise ValueError("L'URL di psycopg esiste solo per Postgres.")
    query = dict(url.query)
    schema = query.pop(PARAMETRO_SCHEMA, None)
    if schema:
        query["options"] = f"-csearch_path={schema}"
    if "ssl" in query:
        valore = query.pop("ssl")
        query["sslmode"] = "disable" if valore == "false" else valore
    return url.set(drivername="postgresql", query=query).render_as_string(hide_password=False)


def url_mascherato(percorso: str | None = None) -> str:
    """L'URL senza la password, adatto ai log."""
    return make_url(url_database(percorso)).render_as_string(hide_password=True)


def motore(percorso: str | None = None) -> AsyncEngine:
    """Il motore asincrono del database indicato (uno per URL), con un pool di connessioni e `pre_ping`."""
    url = url_database(percorso)
    esistente = _motori.get(url)
    if esistente is not None:
        return esistente

    schema = schema_dell_url(url)
    url_driver = make_url(url).difference_update_query([PARAMETRO_SCHEMA]) if schema else url
    argomenti = {"server_settings": {"search_path": schema}} if schema else {}
    nuovo = create_async_engine(url_driver, pool_pre_ping=True, pool_size=5, max_overflow=5, connect_args=argomenti)
    if schema:
        _crea_schema_al_collegamento(nuovo, schema)
    _tenant_alla_presa(nuovo)
    _motori[url] = nuovo
    logger.info("[Archivio] Motore creato: %s", make_url(url).render_as_string(hide_password=True))
    return nuovo


def _crea_schema_al_collegamento(motore_pg: AsyncEngine, schema: str) -> None:
    @event.listens_for(motore_pg.sync_engine, "connect")
    def _al_collegamento(connessione_dbapi, _record):
        cursore = connessione_dbapi.cursor()
        try:
            # Con più processi che si collegano insieme `CREATE SCHEMA IF NOT EXISTS` può comunque collidere: un blocco lo serializza.
            cursore.execute(f"SELECT pg_advisory_lock({_CHIAVE_BLOCCO_SCHEMA})")
            try:
                cursore.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')  # `schema` è un identificatore nostro (esadecimale)
            finally:
                cursore.execute(f"SELECT pg_advisory_unlock({_CHIAVE_BLOCCO_SCHEMA})")
        finally:
            cursore.close()


def _tenant_alla_presa(motore_pg: AsyncEngine) -> None:
    """
    Ogni connessione presa dal pool porta in `app.tenant_id` di Postgres il tenant del contesto (`app/core/tenant.py`), o
    niente fuori da un contesto: le tabelle con Row Level Security filtrano su `current_setting('app.tenant_id', true)`.
    Si scrive solo quando il valore cambia rispetto a quello già sulla connessione: senza tenant non costa nulla.
    """
    from app.core import tenant as modulo_tenant

    @event.listens_for(motore_pg.sync_engine.pool, "checkout")
    def _alla_presa(connessione_dbapi, record, _proxy):
        voluto = modulo_tenant.tenant_corrente() or ""
        if record.info.get("tenant", "") == voluto:
            return
        cursore = connessione_dbapi.cursor()
        try:
            # `voluto` è già validato (lettere, cifre, `_`, `.`, `-`): nessun apice può chiudere la stringa.
            cursore.execute(f"SELECT set_config('app.tenant_id', '{voluto}', false)")
        finally:
            cursore.close()
        record.info["tenant"] = voluto


def inserimento(motore_db: AsyncEngine, tabella):
    """Un `INSERT` di Postgres, che supporta `on_conflict_do_update` / `on_conflict_do_nothing` / `returning`."""
    return insert(tabella)


# Chiave del blocco di Postgres che serializza le creazioni di tabelle tra processi (valore qualunque, fisso).
_CHIAVE_BLOCCO_SCHEMA = 7_361_204_001


def _blocca_schema(connessione_sincrona) -> None:
    """Blocco fino a fine transazione, così due processi non creano la stessa tabella insieme (altrimenti `CREATE TABLE`
    fallisce con `pg_type_typname_nsp_index`)."""
    connessione_sincrona.exec_driver_sql(f"SELECT pg_advisory_xact_lock({_CHIAVE_BLOCCO_SCHEMA})")


def crea_tabelle(connessione_sincrona, metadata, tabelle=None) -> None:
    """
    Crea le tabelle e gli indici di `metadata` (o solo `tabelle`) che mancano; da usare con
    `await conn.run_sync(crea_tabelle, metadata)`. Sicura con più processi che partono insieme.
    """
    _blocca_schema(connessione_sincrona)
    metadata.create_all(connessione_sincrona, tables=tabelle, checkfirst=True)


def aggiungi_colonne_mancanti(connessione_sincrona, metadata) -> list[str]:
    """
    Migrazione additiva: aggiunge a ogni tabella esistente le colonne che lo schema prevede e il database non ha ancora
    (un database creato da una versione precedente). Non toglie né cambia mai nulla. Restituisce `tabella.colonna` aggiunte.
    """
    from sqlalchemy import inspect
    from sqlalchemy.schema import CreateColumn

    _blocca_schema(connessione_sincrona)
    ispettore = inspect(connessione_sincrona)
    aggiunte: list[str] = []
    for tabella in metadata.sorted_tables:
        if not ispettore.has_table(tabella.name):
            continue
        presenti = {c["name"] for c in ispettore.get_columns(tabella.name)}
        for colonna in tabella.columns:
            if colonna.name in presenti:
                continue
            definizione = CreateColumn(colonna).compile(dialect=connessione_sincrona.dialect)
            nome_tabella = connessione_sincrona.dialect.identifier_preparer.format_table(tabella)
            connessione_sincrona.exec_driver_sql(f"ALTER TABLE {nome_tabella} ADD COLUMN {definizione}")
            aggiunte.append(f"{tabella.name}.{colonna.name}")
            logger.info("Migrazione DB: aggiunta colonna '%s' a '%s'.", colonna.name, tabella.name)
    aggiunte.extend(_crea_indici_mancanti(connessione_sincrona, metadata, ispettore))
    return aggiunte


def _crea_indici_mancanti(connessione_sincrona, metadata, ispettore) -> list[str]:
    """Gli indici dello schema che una tabella già esistente non ha ancora (un database creato da una versione precedente)."""
    creati: list[str] = []
    for tabella in metadata.sorted_tables:
        if not ispettore.has_table(tabella.name):
            continue
        presenti = {i["name"] for i in ispettore.get_indexes(tabella.name)}
        for indice in tabella.indexes:
            if indice.name not in presenti:
                indice.create(connessione_sincrona, checkfirst=True)
                creati.append(f"indice {indice.name}")
                logger.info("Migrazione DB: creato l'indice '%s' su '%s'.", indice.name, tabella.name)
    return creati


async def chiudi_motori() -> None:
    """Chiude tutti i motori aperti. Sicura da chiamare più volte."""
    motori = list(_motori.values())
    _motori.clear()
    for m in motori:
        await m.dispose()
