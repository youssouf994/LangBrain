"""
Login delle aziende (`app/core/accesso.py`) e registrazione self-service (`app/core/registrazione.py`), con un provider OIDC
e uno ZITADEL finti (httpx.MockTransport): flusso Authorization Code + PKCE, sessione cifrata, tenant e attore della
richiesta, rotte riservate all'installazione, CSRF, scadenze, e i passi della registrazione con la pulizia se uno fallisce.
"""

import base64
import hashlib
import json
import os
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.core import accesso, registrazione
from app.core.contesto import attore_corrente
from app.core.ruoli import Ruolo
from app.core.tenant import tenant_corrente

ISSUER = "https://idp.test"
AZIENDA = "31337"
ALTRA_AZIENDA = "424242"
CHIAVE_PRIMARIO = "chiave-del-primario-di-prova"
CHIAVE_TIROCINANTE = "chiave-del-tirocinante-di-prova"
AMBIENTE = {
    "ZITADEL_ISSUER": ISSUER, "ZITADEL_CLIENT_ID": "app-web", "ZITADEL_CLIENT_SECRET": "segreto-app",
    "LANGBRAIN_SESSION_SECRET": "s" * 40, "API_KEY_PRIMARIO": CHIAVE_PRIMARIO, "API_KEY_TIROCINANTE": CHIAVE_TIROCINANTE,
}


def _b64(dati: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(dati).encode()).rstrip(b"=").decode()


class ProviderFinto:
    """Discovery, token endpoint e userinfo di un provider OIDC; più le API v2 di ZITADEL per la registrazione."""

    def __init__(self):
        self.ruoli = {"admin": {AZIENDA: "acme.idp.test"}}
        self.nonce_restituito: str | None = None
        self.sfida: str | None = None
        self.nonce: str | None = None
        self.chiamate: list[tuple[str, dict]] = []
        self.errori: dict[str, int] = {}     # metodo ZITADEL -> stato HTTP da restituire

    def __call__(self, richiesta: httpx.Request) -> httpx.Response:
        percorso = richiesta.url.path
        if percorso == "/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/oauth/v2/authorize",
                "token_endpoint": f"{ISSUER}/oauth/v2/token", "userinfo_endpoint": f"{ISSUER}/oidc/v1/userinfo",
                "end_session_endpoint": f"{ISSUER}/oidc/v1/end_session"})
        if percorso == "/oauth/v2/token":
            corpo = parse_qs(richiesta.content.decode())
            verificatore = corpo["code_verifier"][0]
            atteso = base64.urlsafe_b64encode(hashlib.sha256(verificatore.encode()).digest()).rstrip(b"=").decode()
            if corpo["code"] != ["codice-buono"] or atteso != self.sfida or "authorization" not in richiesta.headers:
                return httpx.Response(400, json={"error": "invalid_grant"})
            id_token = ".".join([_b64({"alg": "RS256"}), _b64({
                "iss": ISSUER, "aud": ["app-web", "progetto"], "sub": "utente-1", "exp": time.time() + 300,
                "nonce": self.nonce_restituito or self.nonce, "amr": ["pwd", "otp", "mfa"]}), "firma"])
            return httpx.Response(200, json={"access_token": "at-1", "id_token": id_token, "token_type": "Bearer"})
        if percorso == "/oidc/v1/userinfo":
            if richiesta.headers.get("authorization") != "Bearer at-1":
                return httpx.Response(401)
            return httpx.Response(200, json={
                "sub": "utente-1", "name": "Anna Rossi", "email": "anna@acme.test",
                accesso.CLAIM_AZIENDA: AZIENDA, accesso.CLAIM_NOME_AZIENDA: "Acme Srl", accesso.CLAIM_RUOLI: self.ruoli})
        # API v2 di ZITADEL: /<servizio>/<metodo>
        metodo = percorso.rsplit("/", 1)[-1]
        corpo = json.loads(richiesta.content or b"{}")
        self.chiamate.append((metodo, corpo))
        if metodo in self.errori:
            return httpx.Response(self.errori[metodo], json={"code": "already_exists", "message": "esiste già"})
        risposte = {"AddOrganization": {"organizationId": "org-nuova"}, "CreateUser": {"id": "utente-nuovo"}}
        return httpx.Response(200, json=risposte.get(metodo, {}))


class BaseAccesso(unittest.IsolatedAsyncioTestCase):
    ambiente = AMBIENTE

    async def asyncSetUp(self):
        from app.core import archivio
        from app.db.database import Database

        self.addAsyncCleanup(archivio.chiudi_motori)
        await Database().init_db()
        ambiente = patch.dict(os.environ, self.ambiente)
        ambiente.start()
        self.addCleanup(ambiente.stop)
        for nome in ("LANGBRAIN_PUBLIC_URL", "LANGBRAIN_OIDC_ISSUER", "LANGBRAIN_OIDC_CLIENT_ID", "LANGBRAIN_SIGNUP"):
            if nome not in self.ambiente:
                os.environ.pop(nome, None)
        self.provider = ProviderFinto()
        accesso.trasporto = httpx.MockTransport(self.provider)
        accesso._discovery.clear()
        self.addCleanup(setattr, accesso, "trasporto", None)
        self.addCleanup(accesso._discovery.clear)
        from app.api import main
        self.client = TestClient(main.app)

    def entra(self, pagina: str = "/llm/quota") -> httpx.Response:
        """Login completo: /auth/login -> provider (finto) -> /auth/callback. Restituisce la risposta del callback."""
        risposta = self.client.get("/auth/login", params={"next": pagina}, follow_redirects=False)
        self.assertEqual(risposta.status_code, 303, risposta.text)
        parametri = parse_qs(urlsplit(risposta.headers["location"]).query)
        self.provider.sfida, self.provider.nonce = parametri["code_challenge"][0], parametri["nonce"][0]
        self.assertEqual(parametri["code_challenge_method"], ["S256"])
        self.assertEqual(parametri["redirect_uri"], ["http://testserver/auth/callback"])
        return self.client.get("/auth/callback", params={"code": "codice-buono", "state": parametri["state"][0]},
                               follow_redirects=False)


class LoginTest(BaseAccesso):
    async def test_login_completo_e_quota_della_propria_azienda(self):
        risposta = self.entra("/llm/quota?x=1")
        self.assertEqual(risposta.status_code, 303, risposta.text)
        self.assertEqual(risposta.headers["location"], "/llm/quota?x=1")
        self.assertIn(accesso.COOKIE_SESSIONE, self.client.cookies)
        quota = self.client.get("/llm/quota", params={"tenant": "un-altro"})   # il parametro viene ignorato
        self.assertEqual(quota.status_code, 200, quota.text)
        self.assertEqual(quota.json()["tenant"], AZIENDA)
        me = self.client.get("/auth/me").json()
        self.assertTrue(me["login"])
        self.assertEqual((me["user"]["company"], me["user"]["role"], me["user"]["email"], me["user"]["mfa"]),
                         ("Acme Srl", "admin", "anna@acme.test", True))

    async def test_le_funzioni_dell_installazione_restano_chiuse_anche_all_admin_dell_azienda(self):
        self.entra()
        for metodo, percorso in (("GET", "/events"), ("GET", "/config/api/fields"), ("DELETE", "/system/reset"),
                                 ("PUT", f"/llm/quota/{AZIENDA}")):
            risposta = self.client.request(metodo, percorso, json={} if metodo == "PUT" else None)
            self.assertEqual(risposta.status_code, 403, f"{metodo} {percorso}: {risposta.text}")
        # con la chiave dell'installazione la sessione non conta
        self.assertEqual(self.client.get("/events", headers={"X-API-Key": CHIAVE_TIROCINANTE}).status_code, 200)
        self.assertEqual(self.client.get("/llm/quota", headers={"X-API-Key": CHIAVE_TIROCINANTE}).status_code, 422)

    async def test_senza_sessione_e_senza_chiave_401(self):
        self.assertEqual(self.client.get("/llm/quota", params={"tenant": AZIENDA}).status_code, 401)
        self.client.cookies.set(accesso.COOKIE_SESSIONE, "non-cifrato")
        self.assertEqual(self.client.get("/llm/quota", params={"tenant": AZIENDA}).status_code, 401)

    async def test_ruoli_di_un_altra_azienda_non_contano(self):
        self.provider.ruoli = {"admin": {ALTRA_AZIENDA: "altra"}}
        risposta = self.entra()
        self.assertEqual(risposta.status_code, 403)
        self.assertNotIn(accesso.COOKIE_SESSIONE, self.client.cookies)

    async def test_nonce_diverso_rifiutato(self):
        self.provider.nonce_restituito = "un-altro-nonce"
        self.assertEqual(self.entra().status_code, 403)

    async def test_stato_sbagliato_o_login_scaduto(self):
        self.client.get("/auth/login", follow_redirects=False)
        risposta = self.client.get("/auth/callback", params={"code": "codice-buono", "state": "falso"}, follow_redirects=False)
        self.assertEqual(risposta.status_code, 403)
        self.assertIn("scaduta" if "scaduta" in risposta.text else "expired", risposta.text)

    async def test_il_provider_nega_l_accesso(self):
        self.client.get("/auth/login", follow_redirects=False)
        risposta = self.client.get("/auth/callback", params={"error": "access_denied"}, follow_redirects=False)
        self.assertEqual(risposta.status_code, 403)

    async def test_provider_irraggiungibile(self):
        def giu(_richiesta):
            raise httpx.ConnectError("giù")
        accesso.trasporto = httpx.MockTransport(giu)
        self.assertEqual(self.client.get("/auth/login", follow_redirects=False).status_code, 503)

    async def test_logout_chiude_anche_il_provider(self):
        self.entra()
        risposta = self.client.get("/auth/logout", follow_redirects=False)
        self.assertEqual(risposta.status_code, 303)
        destinazione = urlsplit(risposta.headers["location"])
        self.assertEqual(f"{destinazione.scheme}://{destinazione.netloc}{destinazione.path}", f"{ISSUER}/oidc/v1/end_session")
        self.assertEqual(parse_qs(destinazione.query)["post_logout_redirect_uri"], ["http://testserver/"])
        self.assertNotIn(accesso.COOKIE_SESSIONE, self.client.cookies)
        self.assertIsNone(self.client.get("/auth/me").json()["user"])

    async def test_pagina_dell_azienda_senza_sessione_rimanda_al_login(self):
        accesso.ROTTE_AZIENDA.add(("GET", "/demo"))
        self.addCleanup(accesso.ROTTE_AZIENDA.discard, ("GET", "/demo"))
        risposta = self.client.get("/demo?lang=it", headers={"Accept": "text/html"}, follow_redirects=False)
        self.assertEqual(risposta.status_code, 303)
        self.assertEqual(parse_qs(urlsplit(risposta.headers["location"]).query)["next"], ["/demo?lang=it"])
        self.entra()
        self.assertNotEqual(self.client.get("/demo", headers={"Accept": "text/html"}, follow_redirects=False).status_code, 303)

    async def test_pagine_dell_installazione_nascoste_all_azienda(self):
        for percorso in ("/config", "/docs", "/openapi.json", "/demo"):
            self.assertNotEqual(self.client.get(percorso).status_code, 404, percorso)   # senza sessione restano come prima
        self.entra()
        for percorso in ("/config", "/docs", "/redoc", "/openapi.json", "/demo"):
            self.assertEqual(self.client.get(percorso, headers={"Accept": "text/html"}).status_code, 404, percorso)
        # con la chiave dell'installazione la sessione non conta
        self.assertEqual(self.client.get("/openapi.json", headers={"X-API-Key": CHIAVE_TIROCINANTE}).status_code, 200)
        # una pagina che un nodo dichiara dell'azienda resta aperta
        accesso.ROTTE_AZIENDA.add(("GET", "/demo"))
        self.addCleanup(accesso.ROTTE_AZIENDA.discard, ("GET", "/demo"))
        self.assertNotEqual(self.client.get("/demo", headers={"Accept": "text/html"}).status_code, 404)

    async def test_la_radice_porta_alla_prima_pagina_dell_azienda(self):
        from app.core.estensioni import VoceNav

        self.entra()
        with patch("app.core.pagine_web.voci_nav", return_value=()):   # nessuna pagina dell'azienda: resta la radice
            self.assertEqual(self.client.get("/", headers={"Accept": "text/html"}, follow_redirects=False).status_code, 200)
        voci = (VoceNav("casa", "/casa", "casa", 20), VoceNav("prima", "/prima", "prima", 10))
        accesso.ROTTE_AZIENDA.update({("GET", "/casa"), ("GET", "/prima")})
        self.addCleanup(accesso.ROTTE_AZIENDA.difference_update, {("GET", "/casa"), ("GET", "/prima")})
        with patch("app.core.pagine_web.voci_nav", return_value=voci):
            risposta = self.client.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
            self.assertEqual((risposta.status_code, risposta.headers.get("location")), (303, "/prima"))
            self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 200)   # un client JSON resta sulla radice

    async def test_barra_dell_azienda_e_attributo_della_pagina(self):
        from app.core.estensioni import VoceNav
        from app.core.pagine_web import componi

        voci = (VoceNav("fatture", "/fatture", "fatture", 10), VoceNav("azienda", "/azienda", "azienda", 20, solo_azienda=True))
        accesso.ROTTE_AZIENDA.update({("GET", "/fatture"), ("GET", "/azienda")})
        self.addCleanup(accesso.ROTTE_AZIENDA.difference_update, {("GET", "/fatture"), ("GET", "/azienda")})
        with patch("app.core.pagine_web.voci_nav", return_value=voci):
            installazione = componi('<html lang="en"><!--NAV:x--></html>', "it", "access")
            azienda = componi('<html lang="en"><!--NAV:x--></html>', "it", "access", azienda=True)
        self.assertIn('href="/config"', installazione)
        self.assertNotIn("data-account", installazione)
        self.assertNotIn('href="/config"', azienda)
        self.assertIn('href="/fatture"', azienda)
        self.assertIn('href="/azienda"', azienda)
        self.assertNotIn('href="/azienda"', installazione)
        self.assertIn('<html lang="it" data-account="company">', azienda)

    async def test_agganci_dopo_il_login_nel_tenant_della_persona(self):
        import asyncio

        from app.api import accesso_routes
        from app.core.estensioni import Estensione

        visti = []

        async def buono(sessione):
            visti.append((sessione.email, tenant_corrente(), attore_corrente()))

        async def rotto(_sessione):
            raise RuntimeError("guasto")

        finta = Estensione(nome="finta", al_login=(rotto, buono))
        with patch("app.core.estensioni.estensioni", return_value=[finta]):
            sessione = accesso.Sessione(sub="u", tenant=AZIENDA, email="anna@acme.test", ruoli=("admin",))
            with self.assertLogs("app.api.accesso_routes", "ERROR"):
                accesso_routes.dopo_il_login(sessione)
                await asyncio.gather(*accesso_routes.agganci_in_corso)
        self.assertEqual(visti, [("anna@acme.test", AZIENDA, sessione.attore)])
        self.assertIsNone(tenant_corrente())

    async def test_barra_delle_pagine(self):
        from app.core.pagine_web import componi
        pagina = componi("<html lang=\"en\"><body><!--NAV:x--></body></html>", "it", "access")
        self.assertIn('id="account"', pagina)
        with patch.dict(os.environ, {"ZITADEL_ISSUER": ""}):
            self.assertNotIn('id="account"', componi("<html lang=\"en\"><!--NAV:x--></html>", "it", "access"))


class SessioneTest(unittest.TestCase):
    def setUp(self):
        ambiente = patch.dict(os.environ, AMBIENTE)
        ambiente.start()
        self.addCleanup(ambiente.stop)

    def test_cookie_alterato_o_scaduto(self):
        sessione = accesso.Sessione(sub="u", tenant=AZIENDA, ruoli=("viewer",))
        valore = accesso.codifica_sessione(sessione)
        self.assertEqual(accesso.leggi_sessione(valore), sessione)
        self.assertIsNone(accesso.leggi_sessione(valore[:-4] + "AAAA"))
        self.assertIsNone(accesso.leggi_sessione(accesso.cifra("login", {"sub": "u"})))   # cookie di un altro scopo
        vecchia = accesso.Sessione(sub="u", tenant=AZIENDA, ruoli=("viewer",), inizio=time.time() - 9 * 3600)
        self.assertIsNone(accesso.leggi_sessione(accesso.codifica_sessione(vecchia)))
        with patch.dict(os.environ, {"LANGBRAIN_SESSION_SECRET": "t" * 40}):
            self.assertIsNone(accesso.leggi_sessione(valore))   # segreto cambiato: tutte le sessioni decadono

    def test_ruoli(self):
        self.assertEqual(accesso.ruoli_nell_azienda({"admin": {"1": "a"}, "viewer": {"2": "b"}}, "2"), ("viewer",))
        self.assertEqual(accesso.ruoli_nell_azienda(["admin"], "1"), ())
        self.assertEqual(accesso.Sessione(sub="u", tenant="1", ruoli=("viewer", "user")).ruolo, Ruolo.MEDICO_DI_GUARDIA)
        self.assertIsNone(accesso.Sessione(sub="u", tenant="1", ruoli=("ospite",)).ruolo)

    def test_pagina_di_ritorno_solo_interna(self):
        for valore, atteso in (("/fatture?x=1", "/fatture?x=1"), ("https://evil.test", "/"), ("//evil.test", "/"),
                               ("/\\evil.test", "/"), ("", "/"), (None, "/"), ("fatture", "/"), ("/a\r\nSet-Cookie:x", "/")):
            self.assertEqual(accesso.pagina_sicura(valore), atteso, valore)

    def test_configurazione_all_avvio(self):
        self.assertEqual(accesso.problemi_configurazione(), [])
        with patch.dict(os.environ, {"LANGBRAIN_SESSION_SECRET": "corto"}):
            self.assertTrue(accesso.problemi_configurazione())
            from app.core.avvio import ErroreAvvio, verifica_avvio
            with self.assertRaises(ErroreAvvio):
                verifica_avvio()
        with patch.dict(os.environ, {"ZITADEL_ISSUER": "", "LANGBRAIN_SESSION_SECRET": ""}):
            self.assertFalse(accesso.attivo())
            self.assertEqual(accesso.problemi_configurazione(), [])

    def test_stessa_origine(self):
        self.assertTrue(accesso.stessa_origine({}, "app.test"))
        self.assertTrue(accesso.stessa_origine({"origin": "https://app.test", "sec-fetch-site": "same-origin"}, "app.test"))
        self.assertFalse(accesso.stessa_origine({"origin": "https://evil.test"}, "app.test"))
        self.assertFalse(accesso.stessa_origine({"sec-fetch-site": "cross-site"}, "app.test"))


class AutorizzazioneTest(unittest.TestCase):
    """`_ruolo_della_sessione` di main.py: rotte dell'azienda, ruolo nell'azienda, origine."""

    def setUp(self):
        accesso.ROTTE_AZIENDA.add(("POST", "/prova/azione"))
        self.addCleanup(accesso.ROTTE_AZIENDA.discard, ("POST", "/prova/azione"))
        from app.core import ruoli
        ruoli.PERMESSI[("POST", "/prova/azione")] = Ruolo.MEDICO_DI_GUARDIA
        self.addCleanup(ruoli.PERMESSI.pop, ("POST", "/prova/azione"))

    @staticmethod
    def richiesta(origine: str | None = None) -> Request:
        intestazioni = [(b"host", b"app.test")] + ([(b"origin", origine.encode())] if origine else [])
        return Request({"type": "http", "method": "POST", "path": "/prova/azione", "headers": intestazioni})

    def test_ruolo_e_origine(self):
        from fastapi import HTTPException
        from app.api.main import _ruolo_della_sessione

        utente = accesso.Sessione(sub="u", tenant=AZIENDA, ruoli=("user",))
        visitatore = accesso.Sessione(sub="v", tenant=AZIENDA, ruoli=("viewer",))
        self.assertEqual(_ruolo_della_sessione(self.richiesta("http://app.test"), utente, "/prova/azione"), Ruolo.MEDICO_DI_GUARDIA)
        for richiesta, sessione in ((self.richiesta("http://app.test"), visitatore), (self.richiesta("https://evil.test"), utente)):
            with self.assertRaises(HTTPException) as errore:
                _ruolo_della_sessione(richiesta, sessione, "/prova/azione")
            self.assertEqual(errore.exception.status_code, 403)


class MiddlewareTest(unittest.IsolatedAsyncioTestCase):
    async def test_tenant_e_attore_della_richiesta(self):
        visti = {}

        async def applicazione(scope, receive, send):
            visti.update(tenant=tenant_corrente(), attore=attore_corrente(), sessione=scope["state"].get("sessione"))

        with patch.dict(os.environ, AMBIENTE):
            cookie = accesso.codifica_sessione(accesso.Sessione(sub="u", tenant=AZIENDA, email="anna@acme.test", ruoli=("admin",)))
            scope = {"type": "http", "method": "GET", "path": "/x", "query_string": b"",
                     "headers": [(b"cookie", f"altro=1; {accesso.COOKIE_SESSIONE}={cookie}".encode())]}
            await accesso.MiddlewareAccesso(applicazione)(scope, None, None)
        self.assertEqual((visti["tenant"], visti["attore"]), (AZIENDA, "user:anna@acme.test"))
        self.assertIsNone(tenant_corrente())


class LoginSpentoTest(BaseAccesso):
    ambiente = {"ZITADEL_ISSUER": "", "ZITADEL_CLIENT_ID": "", "API_KEY_PRIMARIO": CHIAVE_PRIMARIO}

    async def test_rotte_assenti(self):
        self.assertEqual(self.client.get("/auth/login", follow_redirects=False).status_code, 404)
        self.assertEqual(self.client.get("/signup").status_code, 404)
        self.assertEqual(self.client.get("/auth/me").json(), {"login": False, "signup": False, "user": None})


class RegistrazioneTest(BaseAccesso):
    ambiente = {**AMBIENTE, "LANGBRAIN_SIGNUP": "1", "ZITADEL_SERVICE_TOKEN": "pat-di-prova", "ZITADEL_PROJECT_ID": "prog-1",
                "LANGBRAIN_SIGNUP_APP_NAME": "InvoicerOne"}
    DATI = {"company": "  Rossi   Srl ", "first_name": "Mario", "last_name": "Rossi", "email": "Mario@Rossi.test", "accept": True}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        registrazione.limitatore = registrazione.Limitatore()

    def registra(self, dati=None, **intestazioni) -> httpx.Response:
        return self.client.post("/auth/signup", json=dati or self.DATI, headers=intestazioni)

    async def test_crea_azienda_utente_ruolo_e_invito(self):
        self.assertEqual(self.client.get("/signup").status_code, 200)
        risposta = self.registra(Origin="http://testserver")
        self.assertEqual(risposta.status_code, 201, risposta.text)
        self.assertEqual(risposta.json(), {"status": "invited", "email": "mario@rossi.test"})
        metodi = [m for m, _ in self.provider.chiamate]
        self.assertEqual(metodi, ["AddOrganization", "CreateProjectGrant", "CreateUser", "CreateAuthorization",
                                  "CreateAdministrator", "CreateInviteCode"])
        corpi = dict(self.provider.chiamate)
        self.assertEqual(corpi["AddOrganization"], {"name": "Rossi Srl"})
        self.assertEqual(corpi["CreateProjectGrant"]["roleKeys"], ["admin", "user", "viewer"])
        self.assertEqual(corpi["CreateUser"]["username"], "mario@rossi.test")
        self.assertNotIn("password", corpi["CreateUser"]["human"])
        self.assertEqual(corpi["CreateAuthorization"], {"userId": "utente-nuovo", "projectId": "prog-1",
                                                        "organizationId": "org-nuova", "roleKeys": ["admin"]})
        self.assertEqual(corpi["CreateInviteCode"]["sendCode"], {"applicationName": "InvoicerOne"})

    async def test_un_passo_fallito_cancella_l_azienda(self):
        self.provider.errori["CreateUser"] = 409
        risposta = self.registra()
        self.assertEqual((risposta.status_code, risposta.json()["error"]), (409, "email_exists"))
        self.assertEqual(self.provider.chiamate[-1], ("DeleteOrganization", {"organizationId": "org-nuova"}))

    async def test_azienda_gia_registrata(self):
        self.provider.errori["AddOrganization"] = 409
        risposta = self.registra()
        self.assertEqual((risposta.status_code, risposta.json()["error"]), (409, "company_exists"))
        self.assertEqual([m for m, _ in self.provider.chiamate], ["AddOrganization"])

    async def test_dati_non_validi(self):
        for campo, valore in (("email", "non-una-email"), ("company", "x"), ("first_name", "<b>"), ("accept", False)):
            risposta = self.registra({**self.DATI, campo: valore})
            self.assertEqual((risposta.status_code, risposta.json()["error"]), (400, f"invalid_{campo}"), campo)
        self.assertEqual(self.provider.chiamate, [])

    async def test_robot_e_limiti(self):
        self.assertEqual(self.registra({**self.DATI, "website": "spam"}).status_code, 201)
        self.assertEqual(self.provider.chiamate, [])
        self.assertEqual(self.registra(Origin="https://evil.test").status_code, 403)
        with patch.dict(os.environ, {"LANGBRAIN_SIGNUP_PER_HOUR": "1"}):
            self.assertEqual(self.registra().status_code, 201)
            risposta = self.registra({**self.DATI, "email": "altra@rossi.test"})
            self.assertEqual((risposta.status_code, risposta.json()["error"]), (429, "too_many"))

    def test_limitatore_giornaliero(self):
        limitatore = registrazione.Limitatore()
        with patch.dict(os.environ, {"LANGBRAIN_SIGNUP_PER_HOUR": "0", "LANGBRAIN_SIGNUP_PER_DAY": "2"}):
            self.assertEqual([limitatore.consenti(f"ip{i}", ora=1000.0 + i) for i in range(3)], [True, True, False])
            self.assertTrue(limitatore.consenti("ip9", ora=1000.0 + 86401))


if __name__ == "__main__":
    unittest.main()
