"""
Accesso delle persone delle aziende (tenant): login OIDC e sessione nel browser.

Le chiavi API (`app/core/ruoli.py`) restano il modo di entrare di chi GESTISCE l'installazione e dei servizi. Con il login
OIDC entrano invece le persone delle aziende clienti: ognuna lavora solo nella propria azienda e solo con le rotte che i nodi
dichiarano «per azienda» (`ROTTE_AZIENDA`, `Estensione.rotte_azienda`); tutto il resto (impostazioni dei file, riavvio,
reset, agenti, simulazioni...) resta dell'installazione, anche per l'amministratore di un'azienda.

Si accende con le variabili d'ambiente (gli stessi nomi del file `secrets/<app>.env` che crea il kit di provisioning di
ZITADEL, oppure quelli `LANGBRAIN_OIDC_*`):

  LANGBRAIN_OIDC_ISSUER        / ZITADEL_ISSUER         l'indirizzo del provider (discovery in `/.well-known/openid-configuration`)
  LANGBRAIN_OIDC_CLIENT_ID     / ZITADEL_CLIENT_ID      l'applicazione web registrata nel provider
  LANGBRAIN_OIDC_CLIENT_SECRET / ZITADEL_CLIENT_SECRET  facoltativo (senza: client pubblico, basta PKCE)
  LANGBRAIN_SESSION_SECRET     obbligatorio con il login: cifra i cookie (almeno 32 caratteri, uguale in tutti i processi)
  LANGBRAIN_PUBLIC_URL         l'indirizzo pubblico dell'app (es. https://demo.example.com), per il redirect URI;
                               senza, si usa quello della richiesta (dietro un proxy può essere sbagliato)
  LANGBRAIN_SESSION_HOURS      durata massima della sessione dell'app (predefinito 8)

Il flusso è Authorization Code + PKCE (S256). Lo stato del login (`state`, `nonce`, verificatore PKCE, pagina di ritorno) e
poi la sessione stanno in cookie cifrati e autenticati (Fernet), niente nella memoria del processo: con più processi o
istanze il callback può arrivare a chiunque. L'ID token arriva direttamente dal token endpoint su TLS, quindi se ne
controllano emittente, destinatario, scadenza e `nonce` senza verificarne la firma (OpenID Connect Core 3.1.3.7, punto 6).

Azienda e ruoli si leggono dai claim di ZITADEL (userinfo):
  - azienda (tenant) = `urn:zitadel:iam:user:resourceowner:id` (l'organizzazione dell'utente), nome in `...:name`;
  - ruoli = `urn:zitadel:iam:org:project:roles` -> `{"admin": {"<id org>": "<dominio>"}}`: conta solo un ruolo assegnato
    nella PROPRIA organizzazione (nel dubbio nessun ruolo). `admin`/`user`/`viewer` (o i nomi del core) diventano
    primario/medico_di_guardia/tirocinante, ma sempre dentro le sole rotte dell'azienda.

Ogni richiesta con una sessione valida gira dentro `con_tenant(<azienda>)` (Row Level Security e dati del nodo) e con
l'attore `user:<email>` nel registro delle decisioni. Una richiesta con `X-API-Key` ignora la sessione.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken

from app.core.contesto import contesto, mappa_attore
from app.core.ruoli import Ruolo
from app.core.tenant import ErroreTenant, con_tenant, valida_tenant

logger = logging.getLogger(__name__)

COOKIE_SESSIONE = "langbrain_session"
COOKIE_LOGIN = "langbrain_login"
DURATA_LOGIN_S = 600            # il tempo per completare il login sul provider
ORE_SESSIONE_PREDEFINITE = 8
LUNGHEZZA_MINIMA_SEGRETO = 32
SCOPE = "openid profile email urn:zitadel:iam:user:resourceowner"
CLAIM_RUOLI = "urn:zitadel:iam:org:project:roles"
CLAIM_AZIENDA = "urn:zitadel:iam:user:resourceowner:id"
CLAIM_NOME_AZIENDA = "urn:zitadel:iam:user:resourceowner:name"

VARIABILI = {
    "issuer": ("LANGBRAIN_OIDC_ISSUER", "ZITADEL_ISSUER"),
    "client_id": ("LANGBRAIN_OIDC_CLIENT_ID", "ZITADEL_CLIENT_ID"),
    "client_secret": ("LANGBRAIN_OIDC_CLIENT_SECRET", "ZITADEL_CLIENT_SECRET"),
    "segreto": ("LANGBRAIN_SESSION_SECRET",),
    "url_pubblico": ("LANGBRAIN_PUBLIC_URL",),
    "ore": ("LANGBRAIN_SESSION_HOURS",),
}

# Ruoli del provider -> ruoli del core (i nomi del core valgono anche così).
MAPPA_RUOLI: dict[str, Ruolo] = {
    "admin": Ruolo.PRIMARIO, "primario": Ruolo.PRIMARIO,
    "user": Ruolo.MEDICO_DI_GUARDIA, "operator": Ruolo.MEDICO_DI_GUARDIA, "medico_di_guardia": Ruolo.MEDICO_DI_GUARDIA,
    "viewer": Ruolo.TIROCINANTE, "tirocinante": Ruolo.TIROCINANTE,
}

# Le rotte (metodo, percorso) che una persona di un'azienda può chiamare. Le pagine dell'azienda (GET di una pagina HTML)
# senza sessione rimandano al login. I nodi aggiungono le proprie con `Estensione.rotte_azienda`.
ROTTE_AZIENDA: set[tuple[str, str]] = {
    ("GET", "/llm/quota"),           # la quota della PROPRIA azienda: il parametro `tenant` viene ignorato
    ("GET", "/agents/hierarchy"),    # solo la forma della gerarchia (la vista del corpo nel cruscotto)
}

# Trasporto HTTP verso il provider: i test lo sostituiscono con un `httpx.MockTransport`.
trasporto: httpx.AsyncBaseTransport | None = None
_discovery: dict[str, tuple[float, dict[str, Any]]] = {}
DURATA_DISCOVERY_S = 3600


class ErroreAccesso(Exception):
    """Il login non può concludersi: `motivo` è la chiave del testo da mostrare (sezione `access` dei testi)."""

    def __init__(self, motivo: str, dettaglio: str = ""):
        super().__init__(dettaglio or motivo)
        self.motivo = motivo


@dataclass(frozen=True)
class ConfigAccesso:
    issuer: str
    client_id: str
    client_secret: str
    segreto: str
    url_pubblico: str
    ore: float


def _variabile(nome: str) -> str:
    return next((v.strip() for n in VARIABILI[nome] if (v := os.getenv(n, "")).strip()), "")


def configurazione() -> ConfigAccesso:
    """Letta dall'ambiente a ogni chiamata (il `.env` si ricarica a caldo)."""
    try:
        ore = float(_variabile("ore") or ORE_SESSIONE_PREDEFINITE)
    except ValueError:
        ore = ORE_SESSIONE_PREDEFINITE
    return ConfigAccesso(
        issuer=_variabile("issuer").rstrip("/"), client_id=_variabile("client_id"),
        client_secret=_variabile("client_secret"), segreto=_variabile("segreto"),
        url_pubblico=_variabile("url_pubblico").rstrip("/"), ore=ore if ore > 0 else ORE_SESSIONE_PREDEFINITE)


def attivo() -> bool:
    """Vero se il login OIDC è configurato (provider e applicazione)."""
    c = configurazione()
    return bool(c.issuer and c.client_id)


def problemi_configurazione() -> list[str]:
    """Cosa impedisce di avviare il login in sicurezza (vuoto se è tutto a posto o se il login è spento)."""
    if not attivo():
        return []
    c = configurazione()
    problemi = []
    if len(c.segreto) < LUNGHEZZA_MINIMA_SEGRETO:
        problemi.append(f"Login OIDC configurato ma LANGBRAIN_SESSION_SECRET manca o ha meno di {LUNGHEZZA_MINIMA_SEGRETO} "
                        "caratteri: serve per cifrare i cookie di sessione.")
    if c.url_pubblico and urlsplit(c.url_pubblico).scheme not in ("http", "https"):
        problemi.append("LANGBRAIN_PUBLIC_URL deve iniziare con http:// o https://.")
    return problemi


# ---------------------------------------------------------------------------
# Cookie cifrati
# ---------------------------------------------------------------------------

def _fernet(scopo: str) -> Fernet:
    segreto = configurazione().segreto
    if len(segreto) < LUNGHEZZA_MINIMA_SEGRETO:
        raise ErroreAccesso("not_configured", "LANGBRAIN_SESSION_SECRET mancante o troppo corto.")
    chiave = hashlib.sha256(f"langbrain:{scopo}:".encode() + segreto.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(chiave))


def cifra(scopo: str, dati: dict[str, Any]) -> str:
    return _fernet(scopo).encrypt(json.dumps(dati, separators=(",", ":")).encode()).decode()


def decifra(scopo: str, valore: str | None, durata_s: float) -> dict[str, Any] | None:
    """I dati del cookie, oppure None se manca, è stato alterato, è di un altro scopo o è scaduto."""
    if not valore:
        return None
    try:
        return json.loads(_fernet(scopo).decrypt(valore.encode(), ttl=int(durata_s)))
    except (InvalidToken, ValueError, ErroreAccesso):
        return None


# ---------------------------------------------------------------------------
# Sessione
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Sessione:
    sub: str
    tenant: str
    nome_azienda: str = ""
    nome: str = ""
    email: str = ""
    ruoli: tuple[str, ...] = ()
    amr: tuple[str, ...] = ()
    inizio: float = field(default_factory=time.time)

    @property
    def ruolo(self) -> Ruolo | None:
        """Il ruolo più alto tra quelli riconosciuti; None = nessun ruolo utile (accesso negato)."""
        validi = [MAPPA_RUOLI[r] for r in self.ruoli if r in MAPPA_RUOLI]
        return max(validi) if validi else None

    @property
    def attore(self) -> str:
        return mappa_attore(self.email) or f"user:{self.sub}"

    def come_dizionario(self) -> dict[str, Any]:
        ruolo = self.ruolo
        return {"name": self.nome, "email": self.email, "tenant": self.tenant, "company": self.nome_azienda,
                "roles": list(self.ruoli), "role": ruolo.nome_inglese if ruolo else None,
                "mfa": "mfa" in self.amr, "expires_at": int(self.inizio + configurazione().ore * 3600)}


def codifica_sessione(sessione: Sessione) -> str:
    return cifra("sessione", asdict(sessione))


def leggi_sessione(valore: str | None) -> Sessione | None:
    """La sessione del cookie se è valida, non scaduta e con un tenant valido."""
    durata = configurazione().ore * 3600
    dati = decifra("sessione", valore, durata)
    if not dati:
        return None
    try:
        sessione = Sessione(sub=str(dati["sub"]), tenant=valida_tenant(dati["tenant"]),
                            nome_azienda=str(dati.get("nome_azienda", "")), nome=str(dati.get("nome", "")),
                            email=str(dati.get("email", "")), ruoli=tuple(map(str, dati.get("ruoli", ()))),
                            amr=tuple(map(str, dati.get("amr", ()))), inizio=float(dati["inizio"]))
    except (KeyError, TypeError, ValueError, ErroreTenant):
        return None
    if time.time() - sessione.inizio > durata:   # scadenza assoluta dal login, non dall'ultima cifratura
        return None
    return sessione


def ruoli_nell_azienda(claim: Any, tenant: str) -> tuple[str, ...]:
    """Le chiavi dei ruoli assegnati nell'organizzazione `tenant` (claim di ZITADEL `{ruolo: {id_org: dominio}}`)."""
    if not isinstance(claim, dict):
        return ()
    return tuple(sorted(r for r, organizzazioni in claim.items()
                        if isinstance(organizzazioni, dict) and tenant in organizzazioni))


# ---------------------------------------------------------------------------
# Flusso OIDC
# ---------------------------------------------------------------------------

def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=trasporto, timeout=15.0, follow_redirects=False)


async def discovery() -> dict[str, Any]:
    """Il documento di discovery del provider (tenuto in memoria per un'ora)."""
    issuer = configurazione().issuer
    salvato = _discovery.get(issuer)
    if salvato and time.monotonic() - salvato[0] < DURATA_DISCOVERY_S:
        return salvato[1]
    try:
        async with _client() as client:
            risposta = await client.get(f"{issuer}/.well-known/openid-configuration")
            risposta.raise_for_status()
            documento = risposta.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Discovery OIDC non riuscita su %s: %s", issuer, exc)
        raise ErroreAccesso("provider_unreachable", str(exc)) from exc
    for chiave in ("authorization_endpoint", "token_endpoint"):
        if not documento.get(chiave):
            raise ErroreAccesso("provider_unreachable", f"discovery senza {chiave}")
    _discovery[issuer] = (time.monotonic(), documento)
    return documento


def pagina_sicura(valore: str | None) -> str:
    """Solo percorsi interni (`/pagina?x=1`): indirizzi esterni, `//sito` e `/\\sito` riportano alla home."""
    if not valore or not valore.startswith("/") or valore.startswith(("//", "/\\")):
        return "/"
    parti = urlsplit(valore)
    if parti.scheme or parti.netloc or any(c in valore for c in "\r\n\t\\"):
        return "/"
    return valore


def url_pubblico(base_richiesta: str) -> str:
    return configurazione().url_pubblico or base_richiesta.rstrip("/")


def redirect_uri(base_richiesta: str) -> str:
    return f"{url_pubblico(base_richiesta)}/auth/callback"


def _b64(dati: bytes) -> str:
    return base64.urlsafe_b64encode(dati).rstrip(b"=").decode()


async def inizia_login(base_richiesta: str, pagina: str | None) -> tuple[str, str]:
    """L'indirizzo del provider a cui mandare il browser e il cookie (cifrato) con lo stato del login."""
    c = configurazione()
    documento = await discovery()
    stato, nonce, verificatore = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    parametri = {
        "response_type": "code", "client_id": c.client_id, "redirect_uri": redirect_uri(base_richiesta), "scope": SCOPE,
        "state": stato, "nonce": nonce, "code_challenge": _b64(hashlib.sha256(verificatore.encode()).digest()),
        "code_challenge_method": "S256",
    }
    cookie = cifra("login", {"state": stato, "nonce": nonce, "verifier": verificatore, "next": pagina_sicura(pagina)})
    return f"{documento['authorization_endpoint']}?{urlencode(parametri)}", cookie


def _claim_id_token(id_token: str) -> dict[str, Any]:
    try:
        corpo = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(corpo + "=" * (-len(corpo) % 4)))
    except (IndexError, ValueError) as exc:
        raise ErroreAccesso("login_failed", "ID token illeggibile") from exc


def _verifica_id_token(claim: dict[str, Any], nonce: str) -> None:
    c = configurazione()
    destinatari = claim.get("aud")
    destinatari = [destinatari] if isinstance(destinatari, str) else (destinatari or [])
    if str(claim.get("iss", "")).rstrip("/") != c.issuer:
        raise ErroreAccesso("login_failed", "ID token di un altro emittente")
    if c.client_id not in destinatari:
        raise ErroreAccesso("login_failed", "ID token per un'altra applicazione")
    if not secrets.compare_digest(str(claim.get("nonce", "")), nonce):
        raise ErroreAccesso("login_failed", "nonce diverso")
    if float(claim.get("exp", 0)) < time.time() - 60:
        raise ErroreAccesso("login_failed", "ID token scaduto")


async def completa_login(parametri: dict[str, str], cookie_login: str | None, base_richiesta: str) -> tuple[Sessione, str]:
    """Il ritorno dal provider: scambia il codice, legge l'utente e restituisce la sessione e la pagina di ritorno."""
    stato_login = decifra("login", cookie_login, DURATA_LOGIN_S)
    if parametri.get("error"):
        raise ErroreAccesso("provider_denied", parametri.get("error_description") or parametri["error"])
    if not stato_login or not secrets.compare_digest(parametri.get("state", ""), str(stato_login.get("state", ""))):
        raise ErroreAccesso("login_expired")
    if not parametri.get("code"):
        raise ErroreAccesso("login_failed", "codice mancante")
    c = configurazione()
    documento = await discovery()
    corpo = {"grant_type": "authorization_code", "code": parametri["code"], "redirect_uri": redirect_uri(base_richiesta),
             "code_verifier": stato_login["verifier"]}
    autenticazione = None
    if c.client_secret:
        autenticazione = httpx.BasicAuth(c.client_id, c.client_secret)
    else:
        corpo["client_id"] = c.client_id
    try:
        async with _client() as client:
            risposta = await client.post(documento["token_endpoint"], data=corpo, auth=autenticazione)
            if risposta.status_code >= 400:
                raise ErroreAccesso("login_failed", f"token endpoint: HTTP {risposta.status_code}")
            token = risposta.json()
            claim = _claim_id_token(str(token.get("id_token", "")))
            _verifica_id_token(claim, str(stato_login.get("nonce", "")))
            if documento.get("userinfo_endpoint") and token.get("access_token"):
                info = await client.get(documento["userinfo_endpoint"],
                                        headers={"Authorization": f"Bearer {token['access_token']}"})
                if info.status_code >= 400:
                    raise ErroreAccesso("login_failed", f"userinfo: HTTP {info.status_code}")
                dati_utente = info.json()
                if str(dati_utente.get("sub")) != str(claim.get("sub")):
                    raise ErroreAccesso("login_failed", "userinfo di un altro utente")
                claim = {**claim, **dati_utente}
    except httpx.HTTPError as exc:
        raise ErroreAccesso("provider_unreachable", str(exc)) from exc
    except ValueError as exc:
        raise ErroreAccesso("login_failed", "risposta del provider illeggibile") from exc
    return sessione_dai_claim(claim), str(stato_login.get("next") or "/")


def sessione_dai_claim(claim: dict[str, Any]) -> Sessione:
    tenant = str(claim.get(CLAIM_AZIENDA) or "")
    try:
        valida_tenant(tenant)
    except ErroreTenant as exc:
        raise ErroreAccesso("no_company", "l'utente non appartiene a un'organizzazione riconoscibile") from exc
    sessione = Sessione(
        sub=str(claim.get("sub", "")), tenant=tenant, nome_azienda=str(claim.get(CLAIM_NOME_AZIENDA) or ""),
        nome=str(claim.get("name") or claim.get("preferred_username") or ""), email=str(claim.get("email") or ""),
        ruoli=ruoli_nell_azienda(claim.get(CLAIM_RUOLI), tenant), amr=tuple(map(str, claim.get("amr") or ())))
    if not sessione.sub:
        raise ErroreAccesso("login_failed", "utente senza sub")
    if sessione.ruolo is None:
        raise ErroreAccesso("no_role")
    return sessione


async def url_logout(base_richiesta: str) -> str:
    """Dove mandare il browser per chiudere anche la sessione del provider; la home se il provider non lo prevede."""
    home = f"{url_pubblico(base_richiesta)}/"
    try:
        documento = await discovery()
    except ErroreAccesso:
        return "/"
    fine = documento.get("end_session_endpoint")
    if not fine:
        return "/"
    return f"{fine}?{urlencode({'client_id': configurazione().client_id, 'post_logout_redirect_uri': home})}"


# ---------------------------------------------------------------------------
# Autorizzazione delle richieste con una sessione
# ---------------------------------------------------------------------------

METODI_SICURI = {"GET", "HEAD", "OPTIONS"}


def registra_rotte_azienda(rotte) -> None:
    ROTTE_AZIENDA.update((m.upper(), p) for m, p in rotte)


def rotta_aziendale(metodo: str, percorso: str) -> bool:
    return (metodo.upper(), percorso) in ROTTE_AZIENDA


# Le pagine dell'installazione che una persona di un'azienda non vede (404, come se non ci fossero), salvo che un nodo le
# dichiari dell'azienda. Le loro API sono già chiuse dai ruoli: qui si nasconde ciò che il browser aprirebbe.
PAGINE_INSTALLAZIONE = frozenset({"/config", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json", "/demo"})


def pagina_nascosta(percorso: str) -> bool:
    return percorso in PAGINE_INSTALLAZIONE and not rotta_aziendale("GET", percorso)


def pagina_iniziale() -> str | None:
    """La prima pagina della barra che un'azienda può aprire (dove porta `/`); None se i nodi non ne hanno."""
    from app.core.pagine_web import voci_visibili

    voci = voci_visibili(azienda=True)
    return voci[0].href if voci else None


def stessa_origine(intestazioni: dict[str, str], host: str) -> bool:
    """
    Protezione CSRF per le richieste che cambiano qualcosa con il cookie di sessione: se il browser dichiara l'origine
    (`Origin`, oppure `Sec-Fetch-Site`), deve essere questa stessa app. I browser moderni mandano sempre almeno una delle due.
    """
    sito = intestazioni.get("sec-fetch-site")
    if sito and sito not in ("same-origin", "none"):
        return False
    origine = intestazioni.get("origin")
    if origine:
        pubblico = configurazione().url_pubblico
        consentite = {f"http://{host}", f"https://{host}"} | ({pubblico} if pubblico else set())
        return origine.rstrip("/") in consentite
    return True


def _intestazioni(scope) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}


def _cookie(intestazioni: dict[str, str], nome: str) -> str | None:
    for parte in intestazioni.get("cookie", "").split(";"):
        chiave, _, valore = parte.strip().partition("=")
        if chiave == nome:
            return valore
    return None


class MiddlewareAccesso:
    """
    Middleware ASGI puro: con una sessione valida (e nessuna `X-API-Key`) mette la sessione in `request.state.sessione` ed
    esegue la richiesta dentro `con_tenant(<azienda>)` con l'attore della persona. Senza sessione, una pagina dell'azienda
    rimanda al login. Con una sessione, le pagine dell'installazione (`PAGINE_INSTALLAZIONE`) rispondono 404 e la radice
    aperta nel browser porta alla prima pagina dell'azienda. Con il login spento non fa nulla.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not attivo():
            await self.app(scope, receive, send)
            return
        intestazioni = _intestazioni(scope)
        if "x-api-key" in intestazioni:
            await self.app(scope, receive, send)
            return
        sessione = leggi_sessione(_cookie(intestazioni, COOKIE_SESSIONE))
        if sessione is None:
            percorso = scope.get("path", "/")
            if scope.get("method") == "GET" and rotta_aziendale("GET", percorso) and "text/html" in intestazioni.get("accept", ""):
                destinazione = percorso + (f"?{scope['query_string'].decode('latin-1')}" if scope.get("query_string") else "")
                await _redirect(send, f"/auth/login?{urlencode({'next': destinazione})}")
                return
            await self.app(scope, receive, send)
            return
        percorso, metodo = scope.get("path", "/"), scope.get("method")
        if metodo in ("GET", "HEAD") and pagina_nascosta(percorso):
            await _vuota(send, 404)
            return
        if metodo == "GET" and percorso == "/" and "text/html" in intestazioni.get("accept", ""):
            iniziale = pagina_iniziale()   # nel browser la radice (JSON di stato) non serve a un'azienda
            if iniziale:
                await _redirect(send, iniziale)
                return
        scope.setdefault("state", {})["sessione"] = sessione
        with con_tenant(sessione.tenant), contesto(attore=sessione.attore):
            await self.app(scope, receive, send)


async def _redirect(send, destinazione: str) -> None:
    await send({"type": "http.response.start", "status": 303,
                "headers": [(b"location", destinazione.encode("latin-1")), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": b""})


async def _vuota(send, stato: int) -> None:
    await send({"type": "http.response.start", "status": stato,
                "headers": [(b"content-length", b"0"), (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": b""})


def cookie_sicuro(base_richiesta: str) -> bool:
    return url_pubblico(base_richiesta).startswith("https://")
