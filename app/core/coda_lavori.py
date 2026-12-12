"""
Coda dei lavori dei tenant, su Postgres (tabella `work_queue`).

Chi riceve qualcosa da lavorare (un upload, una casella di posta, una cartella) non lo lavora subito: lo ACCODA e risponde.
Lo smistatore (`app/core/smistatore.py`) poi prende i lavori a turno tra i tenant e li passa al gestore del loro tipo.
Così il lavoro sopravvive ai riavvii, più processi non prendono mai lo stesso lavoro (`FOR UPDATE SKIP LOCKED`) e il carico
di ogni tenant si vede con una query.

Ciclo di vita: `pending` -> `running` -> `done` | `failed`. Un errore riporta il lavoro in `pending` con un'attesa crescente
finché restano tentativi (`[coda] tentativi`), poi `failed`. Un lavoro rimasto `running` troppo a lungo (processo caduto)
torna in coda con `recupera_orfani`.

Il file di un lavoro (`contenuto`) è cifrato con la chiave del tenant (`app/core/custode_chiavi.py`) e si cancella quando il
lavoro è `done`; con `failed` resta, perché qualcuno possa riprovare, finché `scarta` non lo cancella.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable

from sqlalchemy import and_, func, select, text, update

from app.core import archivio
from app.core.configurazione import get_configurazione
from app.core.custode_chiavi import CustodeChiavi, CustodeDiSistema
from app.core.tenant import valida_tenant
from app.db import schema
from app.db.database import DB_PATH

logger = logging.getLogger(__name__)

IN_ATTESA = "pending"
IN_CORSO = "running"
FATTO = "done"
FALLITO = "failed"
STATI = (IN_ATTESA, IN_CORSO, FATTO, FALLITO)

ATTESA_BASE_SECONDI = 5
ATTESA_MASSIMA_SECONDI = 300
LUNGHEZZA_MASSIMA_ERRORE = 2000

coda = schema.work_queue
_INDICE_CHIAVE_APERTA = text("dedup_key IS NOT NULL AND status IN ('pending', 'running')")


@dataclass(frozen=True)
class Lavoro:
    id: int
    tenant: str
    tipo: str
    chiave: str | None
    dati: dict[str, Any] = field(default_factory=dict)
    nome_file: str | None = None
    tentativi: int = 0
    tentativi_massimi: int = 1


def _attesa_dopo(tentativi: int) -> timedelta:
    """Attesa prima di riprovare: 5 s, 10 s, 20 s... fino a 5 minuti."""
    return timedelta(seconds=min(ATTESA_MASSIMA_SECONDI, ATTESA_BASE_SECONDI * 2 ** max(0, tentativi - 1)))


class CodaLavori:
    def __init__(self, db_path: str | None = DB_PATH, custode: CustodeChiavi | None = None,
                 orologio: Callable[[], datetime] = schema.adesso_utc):
        self.db_path = db_path
        self.custode = custode or CustodeDiSistema(db_path)
        self._orologio = orologio

    def _motore(self):
        return archivio.motore(self.db_path)

    # ------------------------------------------------------------------ ingresso

    async def accoda(self, tenant: str, tipo: str, dati: dict[str, Any] | None = None, contenuto: bytes | None = None,
                     nome_file: str | None = None, chiave: str | None = None, tentativi: int | None = None) -> int | None:
        """
        Mette in coda un lavoro e ne restituisce l'id. `chiave` (per esempio lo SHA del file) rende il lavoro unico finché è
        aperto: un secondo `accoda` con la stessa chiave restituisce None. Il contenuto si cifra prima di arrivare al database.
        """
        tenant = valida_tenant(tenant)
        if not tipo:
            raise ValueError("Serve il tipo del lavoro (il nome del suo gestore).")
        cifrato = await self.custode.cifra(tenant, contenuto) if contenuto is not None else None
        adesso = self._orologio()
        massimi = tentativi or get_configurazione().coda_tentativi
        istruzione = (archivio.inserimento(self._motore(), coda)
                      .values(tenant_id=tenant, kind=tipo, dedup_key=chiave, payload=json.dumps(dati or {}, ensure_ascii=False),
                              content=cifrato, filename=nome_file, status=IN_ATTESA, attempts=0, max_attempts=massimi,
                              available_at=adesso, created_at=adesso)
                      .on_conflict_do_nothing(index_elements=[coda.c.tenant_id, coda.c.kind, coda.c.dedup_key],
                                              index_where=_INDICE_CHIAVE_APERTA)
                      .returning(coda.c.id))
        async with self._motore().begin() as db:
            return (await db.execute(istruzione)).scalar_one_or_none()

    # ------------------------------------------------------------------ uscita

    async def prendi(self, tenant: str, tipi: Iterable[str] | None = None, lavoratore: str = "") -> Lavoro | None:
        """Il lavoro pronto più vecchio del tenant (tra i `tipi`, se indicati), già segnato `running`; None se non ce n'è."""
        adesso = self._orologio()
        condizioni = [coda.c.tenant_id == valida_tenant(tenant), coda.c.status == IN_ATTESA, coda.c.available_at <= adesso]
        if tipi is not None:
            condizioni.append(coda.c.kind.in_(list(tipi)))
        scelto = (select(coda.c.id).where(*condizioni).order_by(coda.c.id).limit(1)
                  .with_for_update(skip_locked=True).scalar_subquery())
        istruzione = (update(coda).where(coda.c.id == scelto)
                      .values(status=IN_CORSO, attempts=coda.c.attempts + 1, taken_at=adesso, taken_by=lavoratore,
                              waiting_reason=None)
                      .returning(coda.c.id, coda.c.tenant_id, coda.c.kind, coda.c.dedup_key, coda.c.payload, coda.c.filename,
                                 coda.c.attempts, coda.c.max_attempts))
        async with self._motore().begin() as db:
            riga = (await db.execute(istruzione)).first()
        if riga is None:
            return None
        id_, tenant_, tipo, chiave, dati, nome_file, tentativi, massimi = riga
        return Lavoro(id_, tenant_, tipo, chiave, json.loads(dati or "{}"), nome_file, tentativi, massimi)

    async def contenuto(self, lavoro: Lavoro) -> bytes | None:
        """Il file del lavoro, decifrato; None se il lavoro non ne ha (o è già stato cancellato)."""
        async with self._motore().connect() as db:
            cifrato = (await db.execute(select(coda.c.content).where(coda.c.id == lavoro.id))).scalar_one_or_none()
        return None if cifrato is None else await self.custode.decifra(lavoro.tenant, bytes(cifrato))

    async def tenant_in_attesa(self, tipi: Iterable[str] | None = None) -> list[str]:
        """I tenant con almeno un lavoro pronto, in ordine di nome (lo smistatore ci gira sopra a turno)."""
        condizioni = [coda.c.status == IN_ATTESA, coda.c.available_at <= self._orologio()]
        if tipi is not None:
            condizioni.append(coda.c.kind.in_(list(tipi)))
        async with self._motore().connect() as db:
            righe = (await db.execute(select(coda.c.tenant_id).where(*condizioni).distinct().order_by(coda.c.tenant_id))).all()
        return [r[0] for r in righe]

    async def segna_in_attesa(self, tenant: str, motivo: str | None) -> int:
        """
        Scrive accanto ai lavori `pending` del tenant perché non partono (`waiting_reason`; None lo toglie). Tocca solo le righe
        con un motivo diverso, quindi chiamarla a ogni giro non riscrive niente. Restituisce quante righe ha cambiato.
        """
        condizioni = [coda.c.tenant_id == valida_tenant(tenant), coda.c.status == IN_ATTESA,
                      coda.c.waiting_reason.is_distinct_from(motivo)]
        async with self._motore().begin() as db:
            esito = await db.execute(update(coda).where(*condizioni).values(waiting_reason=motivo))
        return esito.rowcount

    async def motivi_di_attesa(self, tenant: str) -> dict[str, int]:
        """I motivi per cui i lavori pronti del tenant non partono, con quanti lavori per motivo."""
        istruzione = (select(coda.c.waiting_reason, func.count())
                      .where(coda.c.tenant_id == valida_tenant(tenant), coda.c.status == IN_ATTESA, coda.c.waiting_reason.is_not(None))
                      .group_by(coda.c.waiting_reason))
        async with self._motore().connect() as db:
            return {motivo: numero for motivo, numero in (await db.execute(istruzione)).all()}

    # ------------------------------------------------------------------ esito

    async def completa(self, id_lavoro: int) -> None:
        """Lavoro riuscito: `done`, e il suo file cifrato si cancella."""
        async with self._motore().begin() as db:
            await db.execute(update(coda).where(coda.c.id == id_lavoro)
                             .values(status=FATTO, content=None, error=None, finished_at=self._orologio()))

    async def fallisci(self, id_lavoro: int, errore: str, riprova: bool = True) -> str:
        """
        Lavoro non riuscito. Se restano tentativi (e `riprova`) torna `pending` dopo un'attesa crescente, altrimenti `failed`.
        Restituisce lo stato in cui finisce.
        """
        adesso = self._orologio()
        async with self._motore().begin() as db:
            riga = (await db.execute(select(coda.c.attempts, coda.c.max_attempts).where(coda.c.id == id_lavoro)
                                     .with_for_update())).first()
            if riga is None:
                return FALLITO
            tentativi, massimi = riga
            stato = IN_ATTESA if riprova and tentativi < massimi else FALLITO
            valori = {"status": stato, "error": (errore or "")[:LUNGHEZZA_MASSIMA_ERRORE], "taken_by": None}
            if stato == IN_ATTESA:
                valori["available_at"] = adesso + _attesa_dopo(tentativi)
            else:
                valori["finished_at"] = adesso
            await db.execute(update(coda).where(coda.c.id == id_lavoro).values(**valori))
        return stato

    async def rilascia(self, id_lavoro: int) -> None:
        """Rimette in coda un lavoro interrotto non per colpa sua (spegnimento): il tentativo non conta."""
        async with self._motore().begin() as db:
            await db.execute(update(coda).where(coda.c.id == id_lavoro, coda.c.status == IN_CORSO)
                             .values(status=IN_ATTESA, attempts=func.greatest(coda.c.attempts - 1, 0), taken_by=None))

    async def recupera_orfani(self, piu_vecchi_di: timedelta) -> int:
        """
        I lavori `running` presi da più di `piu_vecchi_di` (il processo che li aveva è caduto): tornano `pending` se hanno
        ancora tentativi, altrimenti `failed`. Restituisce quanti.
        """
        limite = self._orologio() - piu_vecchi_di
        orfani = and_(coda.c.status == IN_CORSO, coda.c.taken_at < limite)
        async with self._motore().begin() as db:
            ripresi = await db.execute(update(coda).where(orfani, coda.c.attempts < coda.c.max_attempts)
                                       .values(status=IN_ATTESA, taken_by=None, error="interrotto: ripreso dopo la scadenza"))
            persi = await db.execute(update(coda).where(orfani).values(
                status=FALLITO, taken_by=None, finished_at=self._orologio(), error="interrotto: nessun tentativo rimasto"))
        totale = ripresi.rowcount + persi.rowcount
        if totale:
            logger.warning("[Coda] %s lavori interrotti recuperati (%s di nuovo in coda).", totale, ripresi.rowcount)
        return totale

    async def scarta(self, id_lavoro: int) -> None:
        """Un lavoro fallito che nessuno riproverà: il suo file cifrato si cancella."""
        async with self._motore().begin() as db:
            await db.execute(update(coda).where(coda.c.id == id_lavoro, coda.c.status == FALLITO).values(content=None))

    async def riprova(self, id_lavoro: int) -> bool:
        """Rimette in coda un lavoro `failed` con i tentativi azzerati. Vero se c'era."""
        async with self._motore().begin() as db:
            esito = await db.execute(update(coda).where(coda.c.id == id_lavoro, coda.c.status == FALLITO).values(
                status=IN_ATTESA, attempts=0, error=None, finished_at=None, available_at=self._orologio()))
        return bool(esito.rowcount)

    # ------------------------------------------------------------------ osservazione

    async def conteggi(self, tenant: str | None = None) -> dict[str, dict[str, int]]:
        """Quanti lavori per tenant e per stato: `{"acme": {"pending": 3, "running": 1, ...}}`."""
        istruzione = select(coda.c.tenant_id, coda.c.status, func.count()).group_by(coda.c.tenant_id, coda.c.status)
        if tenant is not None:
            istruzione = istruzione.where(coda.c.tenant_id == valida_tenant(tenant))
        risultato: dict[str, dict[str, int]] = {}
        async with self._motore().connect() as db:
            for tenant_, stato, numero in (await db.execute(istruzione)).all():
                risultato.setdefault(tenant_, {s: 0 for s in STATI})[stato] = numero
        return risultato
