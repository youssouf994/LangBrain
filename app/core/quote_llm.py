"""
Quote dei modelli linguistici per tenant: quanto ha usato ogni azienda e se la coda può ancora lavorare per lei.

L'unità è il TOKEN letto dalla risposta del provider (`usage`), non l'euro: il prezzo dei modelli cambia, il conteggio no, e
nessuno deve tenere aggiornata una tabella di prezzi. Il provider non dà i token? Si usa la stima (`stima_token`).

Due piani per tenant (tabella `tenant_plans`). Un tenant senza riga parte in prova se `[llm.prova] attiva = 1` (il SaaS), altrimenti
con la chiave propria (l'installazione di una sola azienda, che usa le sue chiavi: nessun limite se non lo si configura):
  - **prova** (`trial`): il tenant usa la chiave della piattaforma per `[llm.prova] lavori` lavori gratuiti (le fatture della
    prova), con un tetto di sicurezza di `[llm.prova] token_massimi` token (0 = nessun tetto), per al massimo `[llm.prova]
    giorni` giorni dall'inizio (`trial_started_at`: il primo login o il primo uso; 0 = nessuna scadenza). Finita la prova
    l'azienda entra e vede i suoi dati, ma la coda non lavora più per lei finché non passa alla chiave propria;
  - **chiave propria** (`own_key`): il tenant paga il provider con la sua chiave; resta solo il freno mensile
    `[llm.chiave_propria] token_mese` (0 = nessuno), sostituibile per il singolo tenant (`monthly_token_limit`).

Chi registra: il MAO dopo ogni chiamata riuscita (`registra_chiamata`, solo dentro `con_tenant`), lo smistatore dopo ogni lavoro
riuscito (`registra_lavoro`). Chi decide: lo smistatore chiede `esiti(tenant)` prima di prendere i lavori; un tenant fuori quota non
viene servito e i suoi lavori restano `pending` con il motivo scritto accanto. Un lavoro già partito finisce comunque: si
sfora di poco, ma nessuna fattura resta a metà del grafo.

Tutto vive in Postgres: il conto è condiviso tra i processi e sopravvive ai riavvii. Mese = UTC, `YYYY-MM`.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Iterable

from sqlalchemy import case, func, select

from app.core import archivio
from app.core.configurazione import get_configurazione
from app.core.tenant import tenant_corrente, valida_tenant
from app.db import schema
from app.db.database import DB_PATH

logger = logging.getLogger(__name__)

PROVA = "trial"
CHIAVE_PROPRIA = "own_key"
PIANI = (PROVA, CHIAVE_PROPRIA)

uso = schema.llm_usage
piani = schema.tenant_plans


def mese_di(momento: datetime) -> str:
    return momento.strftime("%Y-%m")


def piano_iniziale() -> str:
    """Il piano di un tenant che non ha ancora una riga: prova solo se la configurazione la attiva."""
    return PROVA if get_configurazione().llm_prova_attiva else CHIAVE_PROPRIA


@dataclass(frozen=True)
class Esito:
    """Se la coda può lavorare per il tenant e, se no, perché (testo per l'operatore e per il cliente)."""
    tenant: str
    piano: str
    ammesso: bool
    motivo: str | None = None
    lavori_rimasti: int | None = None   # in prova: quanti lavori gratuiti restano (None: nessun limite in lavori)
    prova_fino_al: datetime | None = None   # in prova con `[llm.prova] giorni`: quando scade (UTC)


@dataclass(frozen=True)
class Riepilogo:
    tenant: str
    piano: str
    mese: str
    token_mese: int
    chiamate_mese: int
    limite_token_mese: int          # 0 = nessun limite
    lavori_prova: int
    limite_lavori_prova: int
    token_prova: int
    limite_token_prova: int         # 0 = nessun limite
    lavori_fatti: int
    token_per_lavoro: int | None    # media misurata; None finché nessun lavoro è finito
    lavori_rimasti_stimati: int | None
    ammesso: bool
    motivo: str | None
    prova_fino_al: str | None = None   # ISO, UTC: quando scade la prova (None: niente scadenza in giorni o non in prova)


class QuoteLlm:
    def __init__(self, db_path: str | None = DB_PATH, orologio: Callable[[], datetime] = schema.adesso_utc):
        self.db_path = db_path
        self._orologio = orologio

    def _motore(self):
        return archivio.motore(self.db_path)

    # ------------------------------------------------------------------ registrazione

    async def registra_chiamata(self, tenant: str, provider: str, token_in: int, token_out: int) -> None:
        """Una chiamata riuscita del tenant: token del mese (per provider) e, se è in prova, token della prova."""
        tenant = valida_tenant(tenant)
        token_in, token_out = max(0, int(token_in)), max(0, int(token_out))
        adesso = self._orologio()
        totale = token_in + token_out
        iniziale = piano_iniziale()
        motore = self._motore()
        nel_mese = (archivio.inserimento(motore, uso)
                    .values(tenant_id=tenant, month=mese_di(adesso), provider=provider or "?", tokens_in=token_in,
                            tokens_out=token_out, calls=1, updated_at=adesso))
        nel_mese = nel_mese.on_conflict_do_update(
            index_elements=[uso.c.tenant_id, uso.c.month, uso.c.provider],
            set_={"tokens_in": uso.c.tokens_in + token_in, "tokens_out": uso.c.tokens_out + token_out,
                  "calls": uso.c.calls + 1, "updated_at": adesso})
        nel_piano = (archivio.inserimento(motore, piani)
                     .values(tenant_id=tenant, plan=iniziale, trial_tokens=totale if iniziale == PROVA else 0,
                             tokens_total=totale, updated_at=adesso, trial_started_at=adesso))
        nel_piano = nel_piano.on_conflict_do_update(
            index_elements=[piani.c.tenant_id],
            set_={"trial_tokens": piani.c.trial_tokens + case((piani.c.plan == PROVA, totale), else_=0),
                  "tokens_total": piani.c.tokens_total + totale, "updated_at": adesso})
        async with motore.begin() as db:
            await db.execute(nel_mese)
            await db.execute(nel_piano)

    async def registra_lavoro(self, tenant: str) -> None:
        """Un lavoro del tenant finito bene: conta per la media dei token e, in prova, consuma un lavoro gratuito."""
        tenant = valida_tenant(tenant)
        adesso = self._orologio()
        iniziale = piano_iniziale()
        istruzione = (archivio.inserimento(self._motore(), piani)
                      .values(tenant_id=tenant, plan=iniziale, trial_jobs=1 if iniziale == PROVA else 0, jobs_done=1,
                              updated_at=adesso, trial_started_at=adesso))
        istruzione = istruzione.on_conflict_do_update(
            index_elements=[piani.c.tenant_id],
            set_={"trial_jobs": piani.c.trial_jobs + case((piani.c.plan == PROVA, 1), else_=0),
                  "jobs_done": piani.c.jobs_done + 1, "updated_at": adesso})
        async with self._motore().begin() as db:
            await db.execute(istruzione)

    async def imposta_piano(self, tenant: str, piano: str | None = None, limite_token_mese: int | None = None,
                            azzera_limite: bool = False) -> None:
        """
        Cambia il piano del tenant (`trial` / `own_key`) e/o il suo limite mensile (`limite_token_mese`; 0 = nessuno).
        `azzera_limite` torna al limite della configurazione. Tornare in prova NON ridà i lavori gratuiti già usati.
        """
        tenant = valida_tenant(tenant)
        if piano is not None and piano not in PIANI:
            raise ValueError(f"Piano non valido: {piano!r} (ammessi: {', '.join(PIANI)}).")
        if limite_token_mese is not None and limite_token_mese < 0:
            raise ValueError("Il limite mensile di token non può essere negativo (0 = nessun limite).")
        valori = {"updated_at": self._orologio()}
        if piano is not None:
            valori["plan"] = piano
        if azzera_limite:
            valori["monthly_token_limit"] = None
        elif limite_token_mese is not None:
            valori["monthly_token_limit"] = limite_token_mese
        istruzione = (archivio.inserimento(self._motore(), piani)
                      .values(tenant_id=tenant, trial_started_at=valori["updated_at"], **{"plan": piano_iniziale(), **valori})
                      .on_conflict_do_update(index_elements=[piani.c.tenant_id], set_=valori))
        async with self._motore().begin() as db:
            await db.execute(istruzione)

    async def inizia_prova(self, tenant: str) -> None:
        """
        Segna l'inizio della prova di un tenant che non ha ancora una riga (il primo login dell'azienda): da qui contano i
        `[llm.prova] giorni`. Un tenant che ha già una riga resta com'è. Con la prova spenta non fa nulla.
        """
        if piano_iniziale() != PROVA:
            return
        adesso = self._orologio()
        istruzione = (archivio.inserimento(self._motore(), piani)
                      .values(tenant_id=valida_tenant(tenant), plan=PROVA, updated_at=adesso, trial_started_at=adesso)
                      .on_conflict_do_nothing(index_elements=[piani.c.tenant_id]))
        async with self._motore().begin() as db:
            await db.execute(istruzione)

    # ------------------------------------------------------------------ decisione

    async def _leggi(self, tenant: Iterable[str]) -> tuple[dict[str, dict], dict[str, tuple[int, int]]]:
        """Righe del piano e (token, chiamate) del mese corrente per i tenant indicati."""
        elenco = [valida_tenant(t) for t in tenant]
        if not elenco:
            return {}, {}
        mese = mese_di(self._orologio())
        async with self._motore().connect() as db:
            righe = (await db.execute(select(piani).where(piani.c.tenant_id.in_(elenco)))).mappings().all()
            mensili = (await db.execute(
                select(uso.c.tenant_id, func.sum(uso.c.tokens_in + uso.c.tokens_out), func.sum(uso.c.calls))
                .where(uso.c.tenant_id.in_(elenco), uso.c.month == mese).group_by(uso.c.tenant_id))).all()
        return ({r["tenant_id"]: dict(r) for r in righe},
                {t: (int(token or 0), int(chiamate or 0)) for t, token, chiamate in mensili})

    @staticmethod
    def _limite_mese(riga: dict | None) -> int:
        proprio = (riga or {}).get("monthly_token_limit")
        return get_configurazione().llm_chiave_propria_token_mese if proprio is None else int(proprio)

    def _decidi(self, tenant: str, riga: dict | None, token_mese: int) -> Esito:
        configurazione = get_configurazione()
        piano = (riga or {}).get("plan") or piano_iniziale()
        if piano == PROVA:
            usati = int((riga or {}).get("trial_jobs") or 0)
            limite = configurazione.llm_prova_lavori
            rimasti = max(0, limite - usati)
            if rimasti <= 0:
                return Esito(tenant, piano, False, f"Prova gratuita terminata: {limite} lavori gratuiti usati. "
                             "Per continuare inserire la chiave del proprio provider LLM.", 0)
            tetto = configurazione.llm_prova_token_massimi
            token_prova = int((riga or {}).get("trial_tokens") or 0)
            if tetto and token_prova >= tetto:
                return Esito(tenant, piano, False, f"Prova gratuita terminata: usati {token_prova} token della prova "
                             f"(massimo {tetto}). Per continuare inserire la chiave del proprio provider LLM.", 0)
            inizio = (riga or {}).get("trial_started_at")
            giorni = configurazione.llm_prova_giorni
            fine = inizio + timedelta(days=giorni) if inizio is not None and giorni else None
            if fine is not None and self._orologio() >= fine:
                return Esito(tenant, piano, False, f"Prova gratuita scaduta: i {giorni} giorni sono finiti il "
                             f"{fine:%d/%m/%Y}. Per continuare inserire la chiave del proprio provider LLM.", 0, fine)
            return Esito(tenant, piano, True, None, rimasti, fine)
        limite = self._limite_mese(riga)
        if limite and token_mese >= limite:
            return Esito(tenant, piano, False, f"Quota del mese esaurita: {token_mese} token usati (limite {limite}). "
                         "I lavori ripartono il mese prossimo o quando il limite viene alzato.")
        return Esito(tenant, piano, True)

    async def esiti(self, tenant: Iterable[str]) -> dict[str, Esito]:
        """Per ogni tenant: ammesso o no, e perché. Due query per tutti i tenant insieme (lo smistatore la chiama a ogni giro)."""
        elenco = list(tenant)
        righe, mensili = await self._leggi(elenco)
        return {t: self._decidi(t, righe.get(t), mensili.get(t, (0, 0))[0]) for t in elenco}

    async def esito(self, tenant: str) -> Esito:
        return (await self.esiti([tenant]))[tenant]

    async def riepilogo(self, tenant: str) -> Riepilogo:
        """Uso e limiti del tenant, con la stima dei lavori (fatture) che restano: per la pagina del cliente e per l'operatore."""
        tenant = valida_tenant(tenant)
        righe, mensili = await self._leggi([tenant])
        riga = righe.get(tenant) or {}
        token_mese, chiamate_mese = mensili.get(tenant, (0, 0))
        esito = self._decidi(tenant, riga or None, token_mese)
        configurazione = get_configurazione()
        lavori_fatti = int(riga.get("jobs_done") or 0)
        media = round(int(riga.get("tokens_total") or 0) / lavori_fatti) if lavori_fatti else None
        token_prova = int(riga.get("trial_tokens") or 0)
        limite_mese = self._limite_mese(riga or None)
        if esito.piano == PROVA:
            rimasti = esito.lavori_rimasti or 0
            tetto = configurazione.llm_prova_token_massimi
            if tetto and media:
                rimasti = min(rimasti, max(0, tetto - token_prova) // media)
        elif limite_mese and media:
            rimasti = max(0, limite_mese - token_mese) // media
        else:
            rimasti = None   # nessun limite, o nessuna media ancora
        return Riepilogo(
            tenant=tenant, piano=esito.piano, mese=mese_di(self._orologio()), token_mese=token_mese,
            chiamate_mese=chiamate_mese, limite_token_mese=limite_mese, lavori_prova=int(riga.get("trial_jobs") or 0),
            limite_lavori_prova=configurazione.llm_prova_lavori, token_prova=token_prova,
            limite_token_prova=configurazione.llm_prova_token_massimi, lavori_fatti=lavori_fatti, token_per_lavoro=media,
            lavori_rimasti_stimati=rimasti, ammesso=esito.ammesso, motivo=esito.motivo,
            prova_fino_al=esito.prova_fino_al.isoformat() if esito.prova_fino_al else None,
        )


async def registra_se_tenant(provider: str, token_in: int, token_out: int, db_path: str | None = None) -> None:
    """
    Per il MAO: registra la chiamata se c'è un tenant nel contesto (un lavoro della coda), altrimenti niente. Un errore del
    database non ferma la chiamata già riuscita: si scrive nel log.
    """
    tenant = tenant_corrente()
    if tenant is None:
        return
    try:
        await (QuoteLlm() if db_path is None else QuoteLlm(db_path)).registra_chiamata(tenant, provider, token_in, token_out)
    except Exception:
        logger.exception("[Quote] Uso del modello del tenant '%s' non registrato (%s token).", tenant, token_in + token_out)


__all__ = ["QuoteLlm", "Esito", "Riepilogo", "PROVA", "CHIAVE_PROPRIA", "PIANI", "mese_di", "piano_iniziale", "registra_se_tenant"]
