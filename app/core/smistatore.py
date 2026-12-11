"""
Smistatore della coda dei lavori: decide QUALE lavoro parte, in modo equo tra i tenant.

Una funzione deterministica, niente LLM. A ogni giro:
  1. legge i tenant con lavori pronti;
  2. li serve A TURNO, un lavoro per tenant per volta, ripartendo dal tenant dopo l'ultimo servito: un tenant con 300 lavori
     non passa davanti a uno con 2;
  3. non supera `[coda] paralleli` lavori in esecuzione insieme;
  4. esegue ogni lavoro DENTRO il contesto del suo tenant (`con_tenant`) e di un fatto interno (correlation id proprio):
     il gestore, il grafo e l'archivio vedono il tenant senza che nessuno lo passi.
Esito: il gestore che termina = `done`; un'eccezione = nuovo tentativo o `failed` (`CodaLavori.fallisci`); uno spegnimento
rimette il lavoro in coda senza contare il tentativo.

I gestori si registrano per tipo di lavoro: `{"invoice_intake": gestisci_fattura}`, con firma `async (lavoro, coda) -> None`.
I nodi installati li dichiarano in `Estensione.lavori`; l'API avvia lo smistatore (solo nel processo leader) se ce n'è almeno uno.
"""

import asyncio
import logging
import os
import socket
import uuid
from datetime import timedelta
from typing import Awaitable, Callable

from app.core import contesto
from app.core.coda_lavori import CodaLavori, Lavoro
from app.core.configurazione import get_configurazione
from app.core.tenant import con_tenant

logger = logging.getLogger(__name__)

Gestore = Callable[[Lavoro, CodaLavori], Awaitable[None]]

_attivo: "Smistatore | None" = None

INTERVALLO_SECONDI = 1.0
# Un lavoro `running` da più di così è di un processo caduto e torna in coda (`CodaLavori.recupera_orfani`).
DURATA_MASSIMA_LAVORO = timedelta(minutes=30)
INTERVALLO_RECUPERO_SECONDI = 60.0


class Smistatore:
    def __init__(self, coda: CodaLavori, gestori: dict[str, Gestore], paralleli: Callable[[], int] | None = None,
                 intervallo: float = INTERVALLO_SECONDI, durata_massima: timedelta = DURATA_MASSIMA_LAVORO):
        if not gestori:
            raise ValueError("Lo smistatore ha bisogno di almeno un gestore.")
        self.coda = coda
        self.gestori = dict(gestori)
        self._paralleli = paralleli or (lambda: get_configurazione().coda_paralleli)
        self._intervallo = intervallo
        self._durata_massima = durata_massima
        self.nome = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._in_corso: dict[int, asyncio.Task] = {}
        self._ultimo_servito: str | None = None
        self._sveglia = asyncio.Event()

    @property
    def in_corso(self) -> int:
        return len(self._in_corso)

    def sveglia(self) -> None:
        """Da chiamare dopo un `accoda` nello stesso processo: il giro parte subito invece che al prossimo intervallo."""
        self._sveglia.set()

    def _a_turno(self, tenant: list[str]) -> list[str]:
        """I tenant nell'ordine del turno: prima quelli dopo l'ultimo servito, poi gli altri."""
        if self._ultimo_servito is None:
            return tenant
        dopo = [t for t in tenant if t > self._ultimo_servito]
        return dopo + [t for t in tenant if t <= self._ultimo_servito]

    async def giro(self) -> int:
        """Fa partire i lavori che c'è posto per eseguire, a turno tra i tenant. Restituisce quanti ne ha fatti partire."""
        liberi = self._paralleli() - len(self._in_corso)
        if liberi <= 0:
            return 0
        turno = self._a_turno(await self.coda.tenant_in_attesa(self.gestori))
        partiti = 0
        while liberi > 0 and turno:
            for tenant in list(turno):
                if liberi <= 0:
                    break
                lavoro = await self.coda.prendi(tenant, self.gestori, self.nome)
                if lavoro is None:
                    turno.remove(tenant)
                    continue
                self._ultimo_servito = tenant
                self._in_corso[lavoro.id] = asyncio.create_task(self._esegui(lavoro), name=f"lavoro-{lavoro.id}")
                liberi -= 1
                partiti += 1
        return partiti

    async def _esegui(self, lavoro: Lavoro) -> None:
        try:
            with con_tenant(lavoro.tenant), contesto.fatto_interno():
                await self.gestori[lavoro.tipo](lavoro, self.coda)
            await self.coda.completa(lavoro.id)
        except asyncio.CancelledError:
            await asyncio.shield(self.coda.rilascia(lavoro.id))
            raise
        except Exception as errore:
            stato = await self.coda.fallisci(lavoro.id, f"{type(errore).__name__}: {errore}")
            logger.warning("[Coda] Lavoro %s (%s, tenant '%s') non riuscito al tentativo %s: %s -> %s.",
                           lavoro.id, lavoro.tipo, lavoro.tenant, lavoro.tentativi, errore, stato)
        finally:
            self._in_corso.pop(lavoro.id, None)
            self._sveglia.set()   # un posto si è liberato

    async def attendi(self) -> None:
        """Aspetta la fine dei lavori in esecuzione (test, spegnimento ordinato)."""
        while self._in_corso:
            await asyncio.gather(*list(self._in_corso.values()), return_exceptions=True)

    async def ferma(self) -> None:
        """Interrompe i lavori in esecuzione: tornano in coda senza perdere un tentativo."""
        compiti = list(self._in_corso.values())
        for compito in compiti:
            compito.cancel()
        await asyncio.gather(*compiti, return_exceptions=True)

    async def sorveglia(self) -> None:
        """Ciclo da eseguire in background per tutta la vita dell'applicazione (nel solo processo leader)."""
        ultimo_recupero = 0.0
        ciclo = asyncio.get_running_loop()
        try:
            while True:
                try:
                    if ciclo.time() - ultimo_recupero >= INTERVALLO_RECUPERO_SECONDI:
                        await self.coda.recupera_orfani(self._durata_massima)
                        ultimo_recupero = ciclo.time()
                    self._sveglia.clear()
                    await self.giro()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("[Coda] Errore nel giro dello smistatore.")
                try:
                    await asyncio.wait_for(self._sveglia.wait(), self._intervallo)
                except TimeoutError:
                    pass
        finally:
            await self.ferma()


def gestori_delle_estensioni(estensioni) -> dict[str, Gestore]:
    """I gestori dichiarati dai nodi installati (`Estensione.lavori`); lo stesso tipo in due nodi è un errore."""
    gestori: dict[str, Gestore] = {}
    for estensione in estensioni:
        for tipo, gestore in estensione.lavori.items():
            if tipo in gestori:
                raise ValueError(f"Il tipo di lavoro '{tipo}' è gestito da due nodi: deve averne uno solo.")
            gestori[tipo] = gestore
    return gestori


def crea_smistatore(estensioni, db_path: str | None = None) -> Smistatore | None:
    """Lo smistatore dell'applicazione con i gestori dei nodi installati, o None se nessuno ne ha. Diventa quello `attivo()`."""
    global _attivo
    gestori = gestori_delle_estensioni(estensioni)
    if not gestori:
        _attivo = None
        return None
    _attivo = Smistatore(CodaLavori() if db_path is None else CodaLavori(db_path), gestori)
    return _attivo


def attivo() -> Smistatore | None:
    """Lo smistatore dell'applicazione (per `sveglia()` dopo un `accoda`), o None se la coda non è attiva."""
    return _attivo
