"""
Timer di attesa dell'operatore per le richieste Human-in-the-Loop.

Quando il grafo si ferma in attesa dell'operatore (interrupt di qualunque tipo: approvazione di un nodo o di
un'escalation, guasto di un dispositivo, LLM non utilizzabile) e il timer è attivo in `configurazione.toml`
([hitl] timer_attivo = 1), il gestore registra la scadenza in `hitl_scadenze` e ne espone il tempo rimanente.
Alla scadenza applica l'azione scelta in configurazione ([hitl] azione_alla_scadenza):

  sistema    decide il sistema: la richiesta torna al grafo con la decisione SISTEMA e prosegue come se l'HITL non
             fosse configurato (il Brain la valuta con il suo modello). Ogni tipo di pausa la interpreta a modo suo,
             vedi `DECISIONE_SISTEMA` in hitl_config.
  respingi   la richiesta viene respinta in automatico (RESPINGI): nessuna azione fisica viene eseguita.
  umano      il grafo resta in pausa e l'API segnala soltanto che il timer è scaduto.

La durata è `max_wait_seconds` di POST /hitl/config se impostato, altrimenti `timer_predefinito_secondi`.
Le scadenze sono nel database, quindi sopravvivono ai riavvii insieme agli interrupt del checkpointer.

Lo stesso gestore serve anche altri grafi (per esempio quello di un nodo installato): a chi lo crea basta passare il
grafo, il database, un `ambito` proprio, e se servono regole proprie quando il timer è attivo, quanto dura, che cosa fa
alla scadenza e per quali tipi di interrupt vale. L'ambito separa le scadenze dei grafi che condividono la tabella: ogni
gestore legge, riprende e cancella soltanto le sue (prima un gestore cancellava le scadenze che non trovava nel proprio
grafo, comprese quelle degli altri).
"""

import asyncio
import contextlib
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import delete, inspect, select, update
from sqlalchemy.exc import SQLAlchemyError

from app.core import archivio, contesto, multiprocesso
from langgraph.types import Command

from app.core.configurazione import SCADENZA_SISTEMA, SCADENZA_UMANO, get_configurazione
from app.db import schema
from app.db.database import DB_PATH
from app.graph.hitl_config import DECISIONE_SISTEMA, hitl_manager
from app.tools.nervous_system import NervousSystem

logger = logging.getLogger(__name__)

INTERVALLO_CONTROLLO_SECONDI = 1.0

STATO_ATTESA = "attesa"
STATO_SCADUTA_IN_ATTESA = "scaduta_in_attesa"
STATO_ERRORE = "errore"

# Ambito delle scadenze del grafo del core; un altro grafo ne passa uno suo a `GestoreTimerHitl`.
AMBITO_PREDEFINITO = "langbrain"

scadenze = schema.hitl_scadenze
_COLONNE = (scadenze.c.interrupt_id, scadenze.c.tipo, scadenze.c.creato_il, scadenze.c.scade_il,
            scadenze.c.durata_secondi, scadenze.c.stato)


def timer_attivo() -> bool:
    return get_configurazione().hitl_timer_attivo


def durata_timer_secondi() -> int | None:
    """Durata del timer in secondi, oppure None se il timer non è attivo."""
    if not timer_attivo():
        return None
    da_api = hitl_manager.get_config().max_wait_seconds
    return da_api if isinstance(da_api, int) and da_api > 0 else get_configurazione().hitl_timer_secondi


def attesa_massima_secondi() -> int | None:
    """Attesa massima mostrata all'operatore nei payload: la durata del timer se attivo, altrimenti il solo metadato."""
    return durata_timer_secondi() or hitl_manager.get_config().max_wait_seconds


def _iso(epoca: float) -> str:
    return datetime.fromtimestamp(epoca, tz=timezone.utc).isoformat(timespec="seconds")


def _porta_tabella_all_ambito(connessione_sincrona) -> None:
    """
    Una tabella delle scadenze creata fuori da Alembic prima della colonna `ambito` (per esempio nello schema proprio di un nodo)
    riceve la colonna e la nuova chiave primaria, come fa la revisione 0003 sul database del core.
    """
    ispettore = inspect(connessione_sincrona)
    nome_tabella = connessione_sincrona.dialect.identifier_preparer.format_table(scadenze)
    if "ambito" not in {c["name"] for c in ispettore.get_columns(scadenze.name)}:
        connessione_sincrona.exec_driver_sql(
            f"ALTER TABLE {nome_tabella} ADD COLUMN ambito VARCHAR(100) NOT NULL DEFAULT '{AMBITO_PREDEFINITO}'")
    chiave = ispettore.get_pk_constraint(scadenze.name)
    if list(chiave.get("constrained_columns") or []) != ["ambito", "thread_id"]:
        if chiave.get("name"):
            connessione_sincrona.exec_driver_sql(f'ALTER TABLE {nome_tabella} DROP CONSTRAINT "{chiave["name"]}"')
        connessione_sincrona.exec_driver_sql(f"ALTER TABLE {nome_tabella} ADD PRIMARY KEY (ambito, thread_id)")
        logger.info("[TimerHITL] Tabella delle scadenze portata alla colonna 'ambito'.")


class GestoreTimerHitl:
    def __init__(self, ottieni_grafo: Callable[[], Any], db_path: str = DB_PATH, orologio: Callable[[], float] = time.time,
                 attivo: Callable[[], bool] = timer_attivo, durata: Callable[[], int | None] = durata_timer_secondi,
                 azione: Callable[[], str] | None = None, tipi: frozenset[str] | None = None,
                 ambito: str = AMBITO_PREDEFINITO):
        """
        `tipi`: i tipi di interrupt (campo "type" del payload) con il timer; None: tutti.
        `ambito`: il nome del grafo nella tabella delle scadenze; due grafi sullo stesso database ne usano due diversi.
        """
        if not ambito:
            raise ValueError("Serve un ambito non vuoto per il timer HITL.")
        self._ottieni_grafo = ottieni_grafo
        self.ambito = ambito
        self.db_path = db_path
        self._orologio = orologio
        self._attivo = attivo
        self._durata = durata
        self._azione = azione or (lambda: get_configurazione().hitl_azione_alla_scadenza)
        self._tipi = tipi
        self._blocchi: dict[str, asyncio.Lock] = {}

    @contextlib.asynccontextmanager
    async def blocco(self, thread_id: str):
        """
        Serializza le operazioni sullo stesso thread: una ripresa dell'operatore e una scadenza non si sovrappongono, né
        nello stesso processo né, con più processi, tra processi diversi (app/core/multiprocesso.py).
        """
        async with self._blocchi.setdefault(thread_id, asyncio.Lock()):
            async with multiprocesso.blocco(f"thread:{thread_id}", attesa=300, durata=600):
                yield

    async def assicura_tabella(self) -> None:
        async with archivio.motore(self.db_path).begin() as db:
            await db.run_sync(archivio.crea_tabelle, schema.metadata, [scadenze])
            await db.run_sync(_porta_tabella_all_ambito)

    def _mia(self, thread_id: str | None = None):
        """La condizione SQL delle righe di questo gestore (e del thread, se indicato)."""
        condizione = scadenze.c.ambito == self.ambito
        return condizione if thread_id is None else condizione & (scadenze.c.thread_id == thread_id)

    # ------------------------------------------------------------------ lettura dello stato del grafo

    async def _interrupt_corrente(self, thread_id: str) -> tuple[str | None, str | None]:
        """(id, tipo) dell'interrupt in attesa sul thread, oppure (None, None)."""
        grafo = self._ottieni_grafo()
        if grafo is None:
            return None, None
        istantanea = await grafo.aget_state({"configurable": {"thread_id": thread_id}})
        for task in istantanea.tasks:
            for interruzione in task.interrupts:
                valore = getattr(interruzione, "value", None)
                tipo = str(valore.get("type", "sconosciuto")) if isinstance(valore, dict) else "sconosciuto"
                return str(getattr(interruzione, "id", None) or interruzione), tipo
        return None, None

    # ------------------------------------------------------------------ registrazione e stato

    async def _riga(self, thread_id: str):
        async with archivio.motore(self.db_path).connect() as db:
            riga = (await db.execute(select(*_COLONNE).where(self._mia(thread_id)))).first()
        return tuple(riga) if riga else None

    async def _elimina(self, thread_id: str) -> None:
        async with archivio.motore(self.db_path).begin() as db:
            await db.execute(delete(scadenze).where(self._mia(thread_id)))

    async def sincronizza(self, thread_id: str) -> dict[str, Any]:
        """
        Allinea la scadenza registrata con l'interrupt realmente in attesa sul thread: ne registra una nuova se serve
        (senza azzerare quella di un interrupt già noto) o la elimina se l'attesa è finita. Restituisce lo stato del timer.
        """
        interrupt_id, tipo = await self._interrupt_corrente(thread_id)
        if interrupt_id is None:
            await self._elimina(thread_id)
            return self._stato(None, in_pausa=False)
        if not self._attivo() or (self._tipi is not None and tipo not in self._tipi):
            await self._elimina(thread_id)
            return self._stato(None, in_pausa=True, tipo=tipo)

        riga = await self._riga(thread_id)
        if riga is None or riga[0] != interrupt_id:
            ora = self._orologio()
            durata = self._durata()
            valori = {"interrupt_id": interrupt_id, "tipo": tipo, "creato_il": ora, "scade_il": ora + durata,
                      "durata_secondi": durata, "stato": STATO_ATTESA}
            motore = archivio.motore(self.db_path)
            async with motore.begin() as db:
                await db.execute(archivio.inserimento(motore, scadenze).values(ambito=self.ambito, thread_id=thread_id, **valori)
                                 .on_conflict_do_update(index_elements=[scadenze.c.ambito, scadenze.c.thread_id], set_=valori))
            riga = await self._riga(thread_id)
        return self._stato(riga, in_pausa=True, tipo=tipo)

    async def stato(self, thread_id: str) -> dict[str, Any]:
        """Stato del timer del thread (registra la scadenza se l'interrupt è nuovo)."""
        try:
            return await self.sincronizza(thread_id)
        except SQLAlchemyError:
            await self.assicura_tabella()
            return await self.sincronizza(thread_id)

    def _stato(self, riga, in_pausa: bool, tipo: str | None = None) -> dict[str, Any]:
        stato: dict[str, Any] = {
            "attivo": self._attivo(),
            "in_pausa": in_pausa,
            "tipo": tipo,
            "azione_alla_scadenza": self._azione(),
        }
        if riga is None:
            stato.update(secondi_totali=None, secondi_rimanenti=None, scade_il=None, scaduto=False)
            return stato
        _, tipo_riga, _, scade_il, durata, stato_riga = riga
        rimanenti = max(0, math.ceil(scade_il - self._orologio()))
        stato.update(
            tipo=tipo_riga or tipo,
            secondi_totali=durata,
            secondi_rimanenti=rimanenti,
            scade_il=_iso(scade_il),
            scaduto=rimanenti == 0 or stato_riga != STATO_ATTESA,
            stato_timer=stato_riga,
        )
        return stato

    async def elenco(self) -> list[dict[str, Any]]:
        """Le richieste di questo grafo in attesa con scadenza registrata, dalla più urgente."""
        try:
            async with archivio.motore(self.db_path).connect() as db:
                righe = (await db.execute(select(scadenze.c.thread_id, *_COLONNE).where(self._mia())
                                          .order_by(scadenze.c.scade_il))).all()
        except SQLAlchemyError:
            return []
        risultato = []
        for thread_id, interrupt_id, tipo, creato, scade, durata, stato_riga in righe:
            voce = self._stato((interrupt_id, tipo, creato, scade, durata, stato_riga), in_pausa=True, tipo=tipo)
            risultato.append({"thread_id": thread_id, **voce})
        return risultato

    # ------------------------------------------------------------------ scadenza

    async def processa_scadute(self) -> list[str]:
        """
        Applica l'azione di scadenza alle richieste il cui timer è finito. Restituisce i thread ripresi dal sistema
        (respinti o lasciati decidere al Brain). Se nel frattempo l'operatore ha già risposto non fa nulla.
        """
        if not self._attivo():
            return []
        try:
            async with archivio.motore(self.db_path).connect() as db:
                scadute = (await db.execute(
                    select(scadenze.c.thread_id, scadenze.c.interrupt_id, scadenze.c.durata_secondi)
                    .where(self._mia(), scadenze.c.stato == STATO_ATTESA, scadenze.c.scade_il <= self._orologio())
                )).all()
        except SQLAlchemyError:
            return []

        respinti: list[str] = []
        for thread_id, interrupt_id, durata in scadute:
            with contesto.fatto_interno():  # la scadenza è un fatto interno: ha il suo correlation id
                async with self.blocco(thread_id):
                    corrente, _ = await self._interrupt_corrente(thread_id)
                    if corrente != interrupt_id:
                        await self.sincronizza(thread_id)  # già gestita dall'operatore
                        continue
                    azione = self._azione()
                    if azione == SCADENZA_UMANO:
                        await self._imposta_stato(thread_id, STATO_SCADUTA_IN_ATTESA)
                        logger.warning("[TimerHITL] Timer scaduto sul thread '%s': il grafo resta in attesa dell'operatore.", thread_id)
                        continue
                    if azione == SCADENZA_SISTEMA:
                        decisione = {
                            "decision": DECISIONE_SISTEMA,
                            "reasoning": f"Timer HITL scaduto: nessuna risposta dell'operatore entro {durata}s, decide il sistema.",
                        }
                    else:
                        decisione = {
                            "decision": "RESPINGI",
                            "reasoning": f"Timer HITL scaduto: nessuna risposta dell'operatore entro {durata}s, respinto automaticamente.",
                        }
                    try:
                        logger.warning(
                            "[TimerHITL] Timer di %ss scaduto sul thread '%s': azione '%s'.", durata, thread_id, azione,
                        )
                        await self._ottieni_grafo().ainvoke(
                            Command(resume=decisione), config={"configurable": {"thread_id": thread_id}},
                        )
                    except Exception:
                        logger.exception("[TimerHITL] Errore nel respingere la richiesta scaduta del thread '%s'.", thread_id)
                        await self._imposta_stato(thread_id, STATO_ERRORE)
                        continue
                    respinti.append(thread_id)
                    await self._registra_scadenza(thread_id, interrupt_id, azione, durata)
                    await self._elimina(thread_id)
                    await self.sincronizza(thread_id)  # se il grafo si è fermato di nuovo parte un nuovo timer
        return respinti

    async def _registra_scadenza(self, thread_id: str, interrupt_id: str, azione: str, durata: int) -> None:
        """Scrive nel registro che l'approvazione è scaduta (`approval_id` = id dell'interrupt): non solleva, il grafo è già ripreso."""
        try:
            await NervousSystem(db_path=self.db_path).log_event(
                contesto.ATTORE_SISTEMA, "APPROVAL_EXPIRED", thread_id, "PENDING", "EXPIRED",
                f"Nessuna risposta entro {durata}s: azione alla scadenza '{azione}'.",
                outcome="rejected" if azione != SCADENZA_SISTEMA else "informational", approval_id=interrupt_id)
        except Exception:
            logger.exception("[TimerHITL] Scadenza dell'approvazione '%s' non registrata.", interrupt_id)

    async def _imposta_stato(self, thread_id: str, stato: str) -> None:
        async with archivio.motore(self.db_path).begin() as db:
            await db.execute(update(scadenze).where(self._mia(thread_id)).values(stato=stato))

    async def sorveglia(self) -> None:
        """Ciclo di controllo da eseguire come task in background per tutta la vita dell'applicazione."""
        while True:
            try:
                await self.processa_scadute()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[TimerHITL] Errore nel controllo delle scadenze.")
            await asyncio.sleep(INTERVALLO_CONTROLLO_SECONDI)
