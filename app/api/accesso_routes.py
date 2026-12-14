"""
Rotte del login delle aziende e della registrazione (vedi `app/core/accesso.py` e `app/core/registrazione.py`).

Sono rotte Starlette semplici, fuori dalla dipendenza della chiave API: servono proprio a chi non ce l'ha. Con il login
spento rispondono 404 (tranne `/auth/me`, che dice solo che il login non c'è).

  GET  /auth/login?next=/pagina   manda al provider; dopo il login si torna su `next` (solo percorsi interni)
  GET  /auth/callback             ritorno dal provider: crea la sessione (cookie cifrato) oppure spiega perché no (403)
  GET  /auth/logout               chiude la sessione dell'app e quella del provider
  GET  /auth/me                   chi è entrato: azienda, ruolo, scadenza (per la barra delle pagine)
  GET  /signup                    pagina di registrazione di una nuova azienda
  POST /auth/signup               crea azienda, utente e invito (JSON: company, first_name, last_name, email, accept)
"""

import asyncio
import html
import json
import logging
from pathlib import Path

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.core import accesso, registrazione
from app.core.pagine_web import INTESTAZIONI_PAGINA, lingua_richiesta, risposta_pagina, testi

logger = logging.getLogger(__name__)

_PAGINA_REGISTRAZIONE = Path(__file__).resolve().parent.parent / "static" / "registrazione.html"
_SENZA_CACHE = {"Cache-Control": "no-store"}

# I lavori lanciati dopo i login (`Estensione.al_login`): tenuti qui perché il garbage collector non li fermi a metà.
agganci_in_corso: set[asyncio.Task] = set()


async def _inizia_prova(sessione: accesso.Sessione) -> None:
    """Il primo login di un'azienda fa partire i giorni della prova (`[llm.prova] giorni`, app/core/quote_llm.py)."""
    from app.core.quote_llm import QuoteLlm

    await QuoteLlm().inizia_prova(sessione.tenant)


def dopo_il_login(sessione: accesso.Sessione) -> None:
    """Lancia in background l'inizio della prova e gli agganci `al_login` delle estensioni, nel tenant e con l'attore della persona."""
    from app.core.contesto import contesto
    from app.core.estensioni import estensioni
    from app.core.tenant import con_tenant

    agganci = [("core", _inizia_prova)] + [(e.nome, f) for e in estensioni() for f in e.al_login]
    for nome_estensione, aggancio in agganci:
        async def esegui(funzione=aggancio, nome=nome_estensione):
            try:
                with con_tenant(sessione.tenant), contesto(attore=sessione.attore):
                    await funzione(sessione)
            except Exception:
                logger.exception("Aggancio al login di %s non riuscito (azienda %s).", nome, sessione.tenant)

        lavoro = asyncio.create_task(esegui())
        agganci_in_corso.add(lavoro)
        lavoro.add_done_callback(agganci_in_corso.discard)


def _base(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _non_disponibile() -> JSONResponse:
    return JSONResponse({"detail": "Not found"}, status_code=404)


def _pagina_errore(request: Request, motivo: str, stato: int = 403) -> HTMLResponse:
    t = testi(lingua_richiesta(request), "access")
    messaggio = t.get(f"err_{motivo}", t.get("err_login_failed", motivo))
    corpo = (f'<!DOCTYPE html><html lang="{lingua_richiesta(request)}"><head><meta charset="utf-8">'
             f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(t["denied_title"])}</title>'
             '<style>body{font-family:system-ui,sans-serif;max-width:36rem;margin:4rem auto;padding:0 1rem;line-height:1.5}'
             'a{margin-right:1rem}</style></head><body>'
             f'<h1>{html.escape(t["denied_title"])}</h1><p>{html.escape(messaggio)}</p>'
             f'<p><a href="/auth/login">{html.escape(t["try_again"])}</a><a href="/auth/logout">{html.escape(t["logout"])}</a></p>'
             '</body></html>')
    return HTMLResponse(corpo, status_code=stato, headers=INTESTAZIONI_PAGINA)


async def login(request: Request) -> Response:
    if not accesso.attivo():
        return _non_disponibile()
    try:
        destinazione, cookie = await accesso.inizia_login(_base(request), request.query_params.get("next"))
    except accesso.ErroreAccesso as errore:
        return _pagina_errore(request, errore.motivo, 503)
    risposta = RedirectResponse(destinazione, status_code=303, headers=_SENZA_CACHE)
    risposta.set_cookie(accesso.COOKIE_LOGIN, cookie, max_age=accesso.DURATA_LOGIN_S, path="/auth", httponly=True,
                        samesite="lax", secure=accesso.cookie_sicuro(_base(request)))
    return risposta


async def callback(request: Request) -> Response:
    if not accesso.attivo():
        return _non_disponibile()
    try:
        sessione, pagina = await accesso.completa_login(dict(request.query_params), request.cookies.get(accesso.COOKIE_LOGIN),
                                                        _base(request))
    except accesso.ErroreAccesso as errore:
        logger.info("Login non riuscito (%s): %s", errore.motivo, errore)
        risposta = _pagina_errore(request, errore.motivo, 503 if errore.motivo == "provider_unreachable" else 403)
        risposta.delete_cookie(accesso.COOKIE_LOGIN, path="/auth")
        return risposta
    logger.info("Login: %s nell'azienda %s (ruoli %s).", sessione.attore, sessione.tenant, ",".join(sessione.ruoli))
    dopo_il_login(sessione)
    risposta = RedirectResponse(accesso.pagina_sicura(pagina), status_code=303, headers=_SENZA_CACHE)
    risposta.delete_cookie(accesso.COOKIE_LOGIN, path="/auth")
    # Sessione nuova a ogni login (mai quella di prima); niente access token nel cookie, solo i dati che servono all'app.
    risposta.set_cookie(accesso.COOKIE_SESSIONE, accesso.codifica_sessione(sessione), max_age=int(accesso.configurazione().ore * 3600),
                        path="/", httponly=True, samesite="lax", secure=accesso.cookie_sicuro(_base(request)))
    return risposta


async def logout(request: Request) -> Response:
    destinazione = await accesso.url_logout(_base(request)) if accesso.attivo() else "/"
    risposta = RedirectResponse(destinazione, status_code=303, headers=_SENZA_CACHE)
    risposta.delete_cookie(accesso.COOKIE_SESSIONE, path="/")
    return risposta


async def me(request: Request) -> Response:
    sessione = accesso.leggi_sessione(request.cookies.get(accesso.COOKIE_SESSIONE)) if accesso.attivo() else None
    return JSONResponse({"login": accesso.attivo(), "signup": registrazione.attiva(),
                         "user": sessione.come_dizionario() if sessione else None}, headers=_SENZA_CACHE)


async def pagina_registrazione(request: Request) -> Response:
    if not registrazione.attiva():
        return _non_disponibile()
    return risposta_pagina(_PAGINA_REGISTRAZIONE, "access", request, INTESTAZIONI_PAGINA)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


async def signup(request: Request) -> Response:
    if not registrazione.attiva():
        return _non_disponibile()
    intestazioni = {k.lower(): v for k, v in request.headers.items()}
    if not accesso.stessa_origine(intestazioni, request.headers.get("host", "")):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    try:
        dati = json.loads(await request.body() or b"{}")
    except ValueError:
        dati = None
    if not isinstance(dati, dict):
        return JSONResponse({"error": "invalid_request"}, status_code=400)
    if registrazione.e_un_robot(dati):
        logger.info("Registrazione scartata (campo nascosto compilato) da %s.", _ip(request))
        return JSONResponse({"status": "invited"}, status_code=201)   # al robot sembra riuscita
    try:
        richiesta = registrazione.valida(dati)
        if not registrazione.limitatore.consenti(_ip(request)):
            raise registrazione.ErroreRegistrazione("too_many", 429)
        await registrazione.registra(richiesta)
    except registrazione.ErroreRegistrazione as errore:
        return JSONResponse({"error": errore.motivo}, status_code=errore.stato)
    return JSONResponse({"status": "invited", "email": richiesta.email}, status_code=201)


ROTTE = [
    ("/auth/login", login, ["GET"]),
    ("/auth/callback", callback, ["GET"]),
    ("/auth/logout", logout, ["GET"]),
    ("/auth/me", me, ["GET"]),
    ("/auth/signup", signup, ["POST"]),
    ("/signup", pagina_registrazione, ["GET"]),
]


def registra_rotte(app) -> None:
    for percorso, gestore, metodi in ROTTE:
        app.add_route(percorso, gestore, methods=metodi)
