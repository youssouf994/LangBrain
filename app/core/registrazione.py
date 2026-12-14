"""
Registrazione self-service di un'azienda su ZITADEL: chi prova l'app crea da solo la propria azienda (tenant) e il primo
amministratore, senza passare da chi gestisce l'installazione.

Si accende con `LANGBRAIN_SIGNUP=1` (serve anche il login, `app/core/accesso.py`) e con:

  ZITADEL_SERVICE_TOKEN  il PAT di un service user dell'organizzazione fornitore che può creare organizzazioni, utenti,
                         concessioni e autorizzazioni (il kit lo crea al primo avvio: `provisioner`, IAM_OWNER)
  ZITADEL_PROJECT_ID     il progetto dell'app, concesso a ogni azienda nuova
  LANGBRAIN_SIGNUP_ROLES ruoli concessi all'azienda (predefinito `admin,user,viewer`); il primo utente riceve `admin`
  LANGBRAIN_SIGNUP_APP_NAME nome dell'app nell'email di invito (predefinito `LangBrain`)

I passi, con le API v2 di ZITADEL in stile Connect (le stesse del kit di provisioning):
  1. `OrganizationService/AddOrganization`: l'azienda (il suo id diventa il tenant);
  2. `ProjectService/CreateProjectGrant`: l'azienda riceve il progetto con i ruoli;
  3. `UserService/CreateUser`: la persona, con l'email come username, ancora senza password né email verificata;
  4. `AuthorizationService/CreateAuthorization`: ruolo `admin` nell'app;
  5. `InternalPermissionService/CreateAdministrator`: ORG_OWNER, così invita da sola i colleghi;
  6. `UserService/CreateInviteCode`: l'email con il link per scegliere password o passkey. Aprire il link conferma
     anche l'indirizzo: senza conferma non si entra.
Se un passo dopo il primo fallisce, l'organizzazione appena creata viene cancellata (`DeleteOrganization`), per non
lasciare aziende a metà.

Freni per una registrazione aperta a tutti: un campo nascosto che solo i robot compilano (risposta finta di successo),
al massimo `LANGBRAIN_SIGNUP_PER_HOUR` registrazioni l'ora per indirizzo IP (predefinito 5) e
`LANGBRAIN_SIGNUP_PER_DAY` in tutto al giorno (predefinito 100), contati per processo.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

import httpx

from app.core import accesso

logger = logging.getLogger(__name__)

_VERO = ("1", "true", "yes", "on", "si", "sì")
_EMAIL = re.compile(r"^[^@\s<>\"']{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
RUOLI_PREDEFINITI = ("admin", "user", "viewer")

ORGANIZZAZIONI = "zitadel.org.v2.OrganizationService"
PROGETTI = "zitadel.project.v2.ProjectService"
UTENTI = "zitadel.user.v2.UserService"
AUTORIZZAZIONI = "zitadel.authorization.v2.AuthorizationService"
AMMINISTRATORI = "zitadel.internal_permission.v2.InternalPermissionService"


class ErroreRegistrazione(Exception):
    """`motivo` è la chiave del testo per chi si registra (sezione `access`); `stato` il codice HTTP da restituire."""

    def __init__(self, motivo: str, stato: int = 400, dettaglio: str = ""):
        super().__init__(dettaglio or motivo)
        self.motivo, self.stato = motivo, stato


class ErroreZitadel(Exception):
    def __init__(self, stato: int, messaggio: str):
        super().__init__(messaggio)
        self.stato = stato


@dataclass(frozen=True)
class Richiesta:
    azienda: str
    nome: str
    cognome: str
    email: str


@dataclass(frozen=True)
class Esito:
    tenant: str
    user_id: str


def _intero(nome: str, predefinito: int) -> int:
    try:
        return max(0, int(os.getenv(nome, "") or predefinito))
    except ValueError:
        return predefinito


def attiva() -> bool:
    """Vero se la registrazione è accesa e configurata (login compreso)."""
    return ((os.getenv("LANGBRAIN_SIGNUP") or "").strip().lower() in _VERO and accesso.attivo()
            and bool(os.getenv("ZITADEL_SERVICE_TOKEN", "").strip()) and bool(os.getenv("ZITADEL_PROJECT_ID", "").strip()))


def ruoli_concessi() -> list[str]:
    valore = os.getenv("LANGBRAIN_SIGNUP_ROLES", "").strip()
    ruoli = [r.strip() for r in valore.split(",") if r.strip()] if valore else list(RUOLI_PREDEFINITI)
    return ruoli if "admin" in ruoli else [*ruoli, "admin"]


def valida(dati: dict[str, Any]) -> Richiesta:
    """La richiesta pulita, oppure `ErroreRegistrazione("invalid_<campo>")`."""
    def testo(chiave: str, minimo: int, massimo: int) -> str:
        valore = dati.get(chiave)
        valore = " ".join(valore.split()) if isinstance(valore, str) else ""
        if not minimo <= len(valore) <= massimo or any(c in valore for c in "<>\"\\"):
            raise ErroreRegistrazione(f"invalid_{chiave}")
        return valore

    richiesta = Richiesta(azienda=testo("company", 2, 100), nome=testo("first_name", 1, 80),
                          cognome=testo("last_name", 1, 80), email=testo("email", 6, 254).lower())
    if not _EMAIL.match(richiesta.email):
        raise ErroreRegistrazione("invalid_email")
    if dati.get("accept") is not True:
        raise ErroreRegistrazione("invalid_accept")
    return richiesta


def e_un_robot(dati: dict[str, Any]) -> bool:
    """Il campo `website` è nascosto nella pagina: una persona lo lascia vuoto."""
    return bool(str(dati.get("website") or "").strip())


class Limitatore:
    """Quante registrazioni per indirizzo nell'ultima ora e in tutto nelle ultime 24 ore (memoria del processo)."""

    def __init__(self):
        self._per_ip: dict[str, deque[float]] = defaultdict(deque)
        self._tutte: deque[float] = deque()

    @staticmethod
    def _pulisci(coda: deque[float], finestra: float, ora: float) -> None:
        while coda and ora - coda[0] > finestra:
            coda.popleft()

    def consenti(self, ip: str, ora: float | None = None) -> bool:
        ora = time.time() if ora is None else ora
        per_ora, al_giorno = _intero("LANGBRAIN_SIGNUP_PER_HOUR", 5), _intero("LANGBRAIN_SIGNUP_PER_DAY", 100)
        coda = self._per_ip[ip]
        self._pulisci(coda, 3600, ora)
        self._pulisci(self._tutte, 86400, ora)
        if (per_ora and len(coda) >= per_ora) or (al_giorno and len(self._tutte) >= al_giorno):
            return False
        coda.append(ora)
        self._tutte.append(ora)
        return True


limitatore = Limitatore()


class ClientZitadel:
    """Chiamate `POST {issuer}/{servizio}/{metodo}` con il PAT del service user."""

    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.intestazioni = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                             "Accept": "application/json", "Connect-Protocol-Version": "1"}

    async def chiama(self, client: httpx.AsyncClient, servizio: str, metodo: str, corpo: dict[str, Any]) -> dict[str, Any]:
        risposta = await client.post(f"{self.base_url}/{servizio}/{metodo}", json=corpo, headers=self.intestazioni)
        if risposta.status_code >= 400:
            try:
                dettaglio = risposta.json().get("message", "")
            except ValueError:
                dettaglio = risposta.text[:200]
            raise ErroreZitadel(risposta.status_code, f"{metodo}: HTTP {risposta.status_code} {dettaglio}".strip())
        return risposta.json() if risposta.content else {}


async def registra(richiesta: Richiesta) -> Esito:
    """Crea azienda, concessione, utente, ruolo e invito. Solleva `ErroreRegistrazione` con un motivo leggibile."""
    if not attiva():
        raise ErroreRegistrazione("signup_disabled", 404)
    zitadel = ClientZitadel(accesso.configurazione().issuer, os.environ["ZITADEL_SERVICE_TOKEN"].strip())
    progetto = os.environ["ZITADEL_PROJECT_ID"].strip()
    nome_app = os.getenv("LANGBRAIN_SIGNUP_APP_NAME", "").strip() or "LangBrain"
    async with httpx.AsyncClient(transport=accesso.trasporto, timeout=20.0) as client:
        try:
            organizzazione = (await zitadel.chiama(client, ORGANIZZAZIONI, "AddOrganization",
                                                   {"name": richiesta.azienda}))["organizationId"]
        except ErroreZitadel as exc:
            logger.warning("Registrazione: organizzazione non creata: %s", exc)
            if exc.stato == 409:
                raise ErroreRegistrazione("company_exists", 409) from exc
            raise ErroreRegistrazione("signup_failed", 503) from exc
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            logger.warning("Registrazione: organizzazione non creata: %s", exc)
            raise ErroreRegistrazione("signup_failed", 503) from exc
        try:
            await zitadel.chiama(client, PROGETTI, "CreateProjectGrant", {
                "projectId": progetto, "grantedOrganizationId": organizzazione, "roleKeys": ruoli_concessi()})
            utente = (await zitadel.chiama(client, UTENTI, "CreateUser", {
                "organizationId": organizzazione, "username": richiesta.email,
                "human": {"profile": {"givenName": richiesta.nome, "familyName": richiesta.cognome},
                          # il codice di verifica non si spedisce: la conferma la dà il link dell'invito
                          "email": {"email": richiesta.email, "returnCode": {}}},
            }))["id"]
            await zitadel.chiama(client, AUTORIZZAZIONI, "CreateAuthorization", {
                "userId": utente, "projectId": progetto, "organizationId": organizzazione, "roleKeys": ["admin"]})
            await zitadel.chiama(client, AMMINISTRATORI, "CreateAdministrator", {
                "userId": utente, "resource": {"organizationId": organizzazione}, "roles": ["ORG_OWNER"]})
            await zitadel.chiama(client, UTENTI, "CreateInviteCode", {
                "userId": utente, "sendCode": {"applicationName": nome_app}})
        except (ErroreZitadel, httpx.HTTPError, KeyError, ValueError) as exc:
            logger.warning("Registrazione dell'azienda %s interrotta, la cancello: %s", organizzazione, exc)
            try:
                await zitadel.chiama(client, ORGANIZZAZIONI, "DeleteOrganization", {"organizationId": organizzazione})
            except (ErroreZitadel, httpx.HTTPError) as pulizia:
                logger.error("Azienda %s rimasta a metà in ZITADEL (da cancellare a mano): %s", organizzazione, pulizia)
            if isinstance(exc, ErroreZitadel) and exc.stato == 409:
                raise ErroreRegistrazione("email_exists", 409) from exc
            raise ErroreRegistrazione("signup_failed", 503) from exc
    logger.info("Registrazione: azienda %s creata, invito inviato al primo amministratore.", organizzazione)
    return Esito(tenant=organizzazione, user_id=utente)
