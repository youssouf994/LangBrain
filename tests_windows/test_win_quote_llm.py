"""
Quote dei modelli per tenant (`app/core/quote_llm.py`): token reali dal provider, prova gratuita in lavori, freno mensile per chi
usa la propria chiave, e lo smistatore che lascia in attesa (senza perderli) i lavori di un tenant fuori quota.
"""

import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.core import metriche
from app.core.configurazione import ErroreConfigurazione, costruisci_configurazione, imposta_configurazione
from app.core.coda_lavori import FATTO, IN_ATTESA
from app.core.protezione_llm import protezione
from app.core.quote_llm import CHIAVE_PROPRIA, PROVA, QuoteLlm
from app.core.smistatore import Smistatore
from app.core.tenant import con_tenant
from app.MAO import model_access_object as modulo_mao
from app.MAO.model_access_object import Mao
from tests.db_diretto import connetti
from tests_windows.test_win_coda_tenant import BaseDb

import unittest


def configura(**llm):
    imposta_configurazione(costruisci_configurazione({"llm": llm}))


class ConfigurazioneTest(unittest.TestCase):
    def tearDown(self):
        imposta_configurazione(None)

    def test_valori_predefiniti(self):
        c = costruisci_configurazione({})
        self.assertFalse(c.llm_prova_attiva)
        self.assertEqual((c.llm_prova_lavori, c.llm_prova_token_massimi, c.llm_chiave_propria_token_mese), (15, 500_000, 0))
        self.assertEqual(c.llm_prova_giorni, 20)

    def test_nomi_italiani_e_inglesi(self):
        it = costruisci_configurazione({"llm": {"prova": {"attiva": 1, "lavori": 10, "token_massimi": 0, "giorni": 30},
                                                "chiave_propria": {"token_mese": 2_000_000}}})
        en = costruisci_configurazione({"llm": {"trial": {"enabled": True, "jobs": 10, "max_tokens": 0, "days": 30},
                                                "own_key": {"tokens_per_month": 2_000_000}}})
        for c in (it, en):
            self.assertTrue(c.llm_prova_attiva)
            self.assertEqual((c.llm_prova_lavori, c.llm_prova_token_massimi, c.llm_chiave_propria_token_mese), (10, 0, 2_000_000))
            self.assertEqual(c.llm_prova_giorni, 30)

    def test_voci_sbagliate_rifiutate(self):
        for dati in ({"prova": {"fatture": 3}}, {"prova": {"lavori": -1}}, {"chiave_propria": {"token_mese": "tanti"}},
                     {"prova": {"attiva": 2}}, {"prova": 5}):
            with self.assertRaises(ErroreConfigurazione, msg=repr(dati)):
                costruisci_configurazione({"llm": dati})


class Orologio:
    def __init__(self):
        self.ora = datetime(2026, 12, 12, 9, 0, 0)

    def __call__(self):
        return self.ora


class QuoteTest(BaseDb):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.addCleanup(imposta_configurazione, None)
        self.ora = Orologio()
        self.quote = QuoteLlm(self.db, self.ora)

    async def test_senza_prova_attiva_un_tenant_nuovo_usa_la_propria_chiave_senza_limiti(self):
        configura()
        esito = await self.quote.esito("acme")
        self.assertEqual((esito.piano, esito.ammesso, esito.lavori_rimasti), (CHIAVE_PROPRIA, True, None))
        for _ in range(30):
            await self.quote.registra_lavoro("acme")
        self.assertTrue((await self.quote.esito("acme")).ammesso)

    async def test_token_per_mese_e_provider(self):
        configura()
        await self.quote.registra_chiamata("acme", "anthropic", 1000, 200)
        await self.quote.registra_chiamata("acme", "anthropic", 500, 100)
        await self.quote.registra_chiamata("acme", "mistral", 10, 5)
        await self.quote.registra_chiamata("beta", "anthropic", 7, 3)
        self.ora.ora = datetime(2027, 1, 1, 0, 0, 1)
        await self.quote.registra_chiamata("acme", "anthropic", 1, 1)
        with connetti(self.db) as conn:
            righe = conn.execute("SELECT tenant_id, month, provider, tokens_in, tokens_out, calls FROM llm_usage "
                                 "ORDER BY tenant_id, month, provider").fetchall()
        self.assertEqual([tuple(r) for r in righe], [
            ("acme", "2026-12", "anthropic", 1500, 300, 2), ("acme", "2026-12", "mistral", 10, 5, 1),
            ("acme", "2027-01", "anthropic", 1, 1, 1), ("beta", "2026-12", "anthropic", 7, 3, 1)])
        riepilogo = await self.quote.riepilogo("acme")
        self.assertEqual((riepilogo.mese, riepilogo.token_mese, riepilogo.chiamate_mese), ("2027-01", 2, 1))

    async def test_la_prova_finisce_dopo_i_lavori_gratuiti(self):
        configura(prova={"attiva": 1, "lavori": 3})
        self.assertEqual((await self.quote.esito("acme")).lavori_rimasti, 3)
        for _ in range(3):
            await self.quote.registra_lavoro("acme")
        esito = await self.quote.esito("acme")
        self.assertEqual((esito.piano, esito.ammesso, esito.lavori_rimasti), (PROVA, False, 0))
        self.assertIn("Prova gratuita terminata", esito.motivo)
        self.assertTrue((await self.quote.esito("beta")).ammesso)   # un altro tenant non ne risente

    async def test_la_prova_scade_dopo_i_giorni_dal_primo_login(self):
        configura(prova={"attiva": 1, "lavori": 100, "giorni": 20})
        await self.quote.inizia_prova("acme")                      # il primo login
        self.ora.ora = datetime(2026, 12, 20, 9, 0, 0)
        await self.quote.inizia_prova("acme")                      # un login dopo non sposta l'inizio
        esito = await self.quote.esito("acme")
        self.assertTrue(esito.ammesso)
        self.assertEqual(esito.prova_fino_al, datetime(2027, 1, 1, 9, 0, 0))
        self.assertEqual((await self.quote.riepilogo("acme")).prova_fino_al, "2027-01-01T09:00:00")
        self.ora.ora = datetime(2027, 1, 1, 9, 0, 0)
        esito = await self.quote.esito("acme")
        self.assertEqual((esito.ammesso, esito.lavori_rimasti), (False, 0))
        self.assertIn("Prova gratuita scaduta", esito.motivo)
        self.assertIn("01/01/2027", esito.motivo)
        # chi passa alla propria chiave continua
        await self.quote.imposta_piano("acme", CHIAVE_PROPRIA)
        self.assertTrue((await self.quote.esito("acme")).ammesso)
        # senza login la prova parte dal primo uso; giorni = 0: nessuna scadenza
        await self.quote.registra_lavoro("beta")
        self.ora.ora = datetime(2027, 3, 1)
        self.assertFalse((await self.quote.esito("beta")).ammesso)
        configura(prova={"attiva": 1, "lavori": 100, "giorni": 0})
        self.assertTrue((await self.quote.esito("beta")).ammesso)

    async def test_senza_prova_attiva_il_login_non_scrive_nulla(self):
        configura()
        await self.quote.inizia_prova("acme")
        with connetti(self.db) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM tenant_plans").fetchone()[0], 0)

    async def test_la_prova_finisce_anche_al_tetto_di_token(self):
        configura(prova={"attiva": 1, "lavori": 100, "token_massimi": 1000})
        await self.quote.registra_chiamata("acme", "anthropic", 900, 50)
        self.assertTrue((await self.quote.esito("acme")).ammesso)
        await self.quote.registra_chiamata("acme", "anthropic", 40, 10)
        esito = await self.quote.esito("acme")
        self.assertFalse(esito.ammesso)
        self.assertIn("1000", esito.motivo)

    async def test_con_la_propria_chiave_resta_solo_il_freno_mensile(self):
        configura(prova={"attiva": 1, "lavori": 1}, chiave_propria={"token_mese": 1000})
        await self.quote.registra_lavoro("acme")
        self.assertFalse((await self.quote.esito("acme")).ammesso)
        await self.quote.imposta_piano("acme", CHIAVE_PROPRIA)
        self.assertTrue((await self.quote.esito("acme")).ammesso)
        await self.quote.registra_chiamata("acme", "anthropic", 800, 200)
        esito = await self.quote.esito("acme")
        self.assertFalse(esito.ammesso)
        self.assertIn("Quota del mese esaurita", esito.motivo)
        await self.quote.imposta_piano("acme", limite_token_mese=0)   # limite del tenant: nessuno
        self.assertTrue((await self.quote.esito("acme")).ammesso)
        await self.quote.imposta_piano("acme", azzera_limite=True)    # di nuovo quello della configurazione
        self.assertFalse((await self.quote.esito("acme")).ammesso)
        self.ora.ora = datetime(2027, 1, 1)                           # mese nuovo: si riparte
        self.assertTrue((await self.quote.esito("acme")).ammesso)

    async def test_con_la_propria_chiave_i_token_non_consumano_la_prova(self):
        configura(prova={"attiva": 1})
        await self.quote.imposta_piano("acme", CHIAVE_PROPRIA)
        await self.quote.registra_chiamata("acme", "anthropic", 100, 100)
        await self.quote.registra_lavoro("acme")
        riepilogo = await self.quote.riepilogo("acme")
        self.assertEqual((riepilogo.lavori_prova, riepilogo.token_prova, riepilogo.lavori_fatti), (0, 0, 1))
        with self.assertRaises(ValueError):
            await self.quote.imposta_piano("acme", "gratis")

    async def test_stima_delle_fatture_rimaste(self):
        configura(prova={"attiva": 1, "lavori": 10, "token_massimi": 10_000})
        self.assertIsNone((await self.quote.riepilogo("acme")).token_per_lavoro)
        for _ in range(2):
            await self.quote.registra_chiamata("acme", "anthropic", 1500, 500)
            await self.quote.registra_lavoro("acme")
        r = await self.quote.riepilogo("acme")
        self.assertEqual(r.token_per_lavoro, 2000)
        self.assertEqual(r.lavori_rimasti_stimati, 3)   # 8 lavori gratuiti, ma 6000 token di prova / 2000 = 3
        await self.quote.imposta_piano("acme", CHIAVE_PROPRIA, limite_token_mese=100_000)
        self.assertEqual((await self.quote.riepilogo("acme")).lavori_rimasti_stimati, 48)   # (100000 - 4000) / 2000


class SmistatoreConQuoteTest(BaseDb):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.addCleanup(imposta_configurazione, None)
        self.eseguiti: list[str] = []

    async def gestore(self, lavoro, coda):
        self.eseguiti.append(lavoro.tenant)

    def smistatore(self, paralleli=4):
        return Smistatore(self.coda, {"fattura": self.gestore}, paralleli=lambda: paralleli)

    async def svuota(self, smistatore):
        while await smistatore.giro() or smistatore.in_corso:
            await smistatore.attendi()

    def stati(self, tenant):
        with connetti(self.db) as conn:
            return [tuple(r) for r in conn.execute(
                "SELECT status, waiting_reason FROM work_queue WHERE tenant_id = ? ORDER BY id", (tenant,)).fetchall()]

    async def test_finita_la_prova_i_lavori_restano_in_attesa_con_il_motivo(self):
        configura(prova={"attiva": 1, "lavori": 2})
        for n in range(5):
            await self.coda.accoda("acme", "fattura", {"n": n})
        for n in range(2):
            await self.coda.accoda("beta", "fattura", {"n": n})
        smistatore = self.smistatore(paralleli=4)
        await self.svuota(smistatore)
        # mai più lavori di quelli gratuiti, anche con 4 posti liberi nello stesso giro
        self.assertEqual(self.eseguiti.count("acme"), 2)
        self.assertEqual(self.eseguiti.count("beta"), 2)
        await smistatore.giro()   # il giro dopo vede la prova finita e scrive il motivo
        stati = self.stati("acme")
        self.assertEqual([s for s, _ in stati], [FATTO, FATTO, IN_ATTESA, IN_ATTESA, IN_ATTESA])
        self.assertTrue(all("Prova gratuita terminata" in m for s, m in stati if s == IN_ATTESA))
        self.assertEqual(await self.coda.motivi_di_attesa("acme"), {stati[-1][1]: 3})
        self.assertEqual([m for _, m in self.stati("beta")], [None, None])

        # il cliente inserisce la propria chiave: i lavori ripartono e il motivo sparisce
        await smistatore.quote.imposta_piano("acme", CHIAVE_PROPRIA)
        await self.svuota(smistatore)
        self.assertEqual(self.stati("acme"), [(FATTO, None)] * 5)

    async def test_senza_prova_attiva_nulla_cambia(self):
        configura()
        for n in range(20):
            await self.coda.accoda("acme", "fattura", {"n": n})
        await self.svuota(self.smistatore())
        self.assertEqual(len(self.eseguiti), 20)
        self.assertEqual((await QuoteLlm(self.db).riepilogo("acme")).lavori_fatti, 20)

    async def test_un_lavoro_fallito_non_consuma_la_prova(self):
        configura(prova={"attiva": 1, "lavori": 1})
        await self.coda.accoda("acme", "fattura", {}, tentativi=1)
        await self.coda.accoda("acme", "fattura", {}, tentativi=1)

        chiamate = []

        async def gestore(lavoro, coda):
            chiamate.append(lavoro.id)
            if len(chiamate) == 1:
                raise RuntimeError("documento illeggibile")

        smistatore = Smistatore(self.coda, {"fattura": gestore}, paralleli=lambda: 1)
        await self.svuota(smistatore)
        self.assertEqual(len(chiamate), 2)   # il primo è fallito, il secondo ha usato l'unico lavoro gratuito
        self.assertEqual((await smistatore.quote.riepilogo("acme")).lavori_prova, 1)


class MaoRegistraTokenTest(BaseDb):
    """Il MAO legge `usage` dalla risposta e lo registra per il tenant del contesto."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.enterContext(patch.dict(os.environ, {"MISTRAL_API_KEY": "chiave-mistral", "DEFAULT_PROVIDER": "mistral",
                                                     "MAO_FALLBACK": "0", "MISTRAL_MODEL": "ministral-8b-latest"}))
        configura()
        self.addCleanup(imposta_configurazione, None)
        protezione.azzera()
        metriche.azzera()
        self.mao = Mao()
        self.addAsyncCleanup(self.mao.aclose)
        self.enterContext(patch.object(modulo_mao, "registra_se_tenant", self._registra))

    async def _registra(self, provider, token_in, token_out):
        # stessa funzione del modulo, ma sul database di prova
        from app.core.quote_llm import registra_se_tenant
        await registra_se_tenant(provider, token_in, token_out, db_path=self.db)

    def risposta_openai(self, testo, usage):
        scelta = SimpleNamespace(message=SimpleNamespace(content=testo), finish_reason="stop")
        return SimpleNamespace(choices=[scelta], usage=usage)

    def uso(self):
        with connetti(self.db) as conn:
            return [tuple(r) for r in conn.execute("SELECT tenant_id, provider, tokens_in, tokens_out, calls FROM llm_usage").fetchall()]

    async def chiama(self):
        return await self.mao.call_model("sistema", "utente", provider="mistral")

    async def test_token_reali_della_risposta(self):
        crea = AsyncMock(return_value=self.risposta_openai("ciao", SimpleNamespace(prompt_tokens=1234, completion_tokens=56)))
        self.mao.providers["mistral"]["client"].chat.completions.create = crea
        with con_tenant("acme"):
            self.assertEqual(await self.chiama(), "ciao")
        self.assertEqual(self.uso(), [("acme", "mistral", 1234, 56, 1)])

    async def test_le_rigenerazioni_di_una_risposta_troncata_si_sommano(self):
        troncata = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="mez"), finish_reason="length")],
                                   usage=SimpleNamespace(prompt_tokens=100, completion_tokens=2048))
        intera = self.risposta_openai("intera", SimpleNamespace(prompt_tokens=100, completion_tokens=3000))
        self.mao.providers["mistral"]["client"].chat.completions.create = AsyncMock(side_effect=[troncata, intera])
        with con_tenant("acme"):
            await self.mao.call_model("sistema", "utente", provider="mistral", rigenera_se_troncata=True)
        self.assertEqual(self.uso(), [("acme", "mistral", 200, 5048, 1)])

    async def test_senza_usage_si_usa_la_stima(self):
        self.mao.providers["mistral"]["client"].chat.completions.create = AsyncMock(
            return_value=self.risposta_openai("x" * 40, None))
        with con_tenant("acme"):
            await self.chiama()
        self.assertEqual(self.uso(), [("acme", "mistral", 4, 10, 1)])   # stima: "sistema" 2 + "utente" 2; 40 caratteri = 10

    async def test_fuori_da_un_tenant_non_si_scrive_niente(self):
        self.mao.providers["mistral"]["client"].chat.completions.create = AsyncMock(
            return_value=self.risposta_openai("ok", SimpleNamespace(prompt_tokens=5, completion_tokens=5)))
        await self.chiama()
        self.assertEqual(self.uso(), [])


class QuotaApiTest(unittest.IsolatedAsyncioTestCase):
    """Le rotte usano il database predefinito (lo schema di prova del conftest): tenant con un nome che nessun altro test usa."""

    TENANT = "quota-api-prova"

    async def asyncSetUp(self):
        from app.core import archivio
        from app.db.database import Database

        self.addAsyncCleanup(archivio.chiudi_motori)
        await Database().init_db()
        self.addCleanup(imposta_configurazione, None)
        self.addCleanup(self._pulisci)

    def _pulisci(self):
        from app.db.database import DB_PATH
        with connetti(DB_PATH) as conn:
            for tabella in ("tenant_plans", "llm_usage", "work_queue"):
                conn.execute(f"DELETE FROM {tabella} WHERE tenant_id = ?", (self.TENANT,))

    async def test_lettura_e_cambio_di_piano(self):
        from app.api import main

        configura(prova={"attiva": 1, "lavori": 2})
        for _ in range(2):
            await QuoteLlm().registra_lavoro(self.TENANT)
        client = TestClient(main.app)
        risposta = client.get("/llm/quota", params={"tenant": self.TENANT})
        self.assertEqual(risposta.status_code, 200, risposta.text)
        corpo = risposta.json()
        self.assertEqual((corpo["plan"], corpo["allowed"], corpo["trial_jobs_used"], corpo["trial_jobs_limit"]), ("trial", False, 2, 2))
        self.assertIn("Prova gratuita terminata", corpo["reason"])
        risposta = client.put(f"/llm/quota/{self.TENANT}", json={"plan": "own_key"})
        self.assertEqual(risposta.status_code, 200, risposta.text)
        self.assertEqual((risposta.json()["plan"], risposta.json()["allowed"]), ("own_key", True))
        self.assertEqual(client.put(f"/llm/quota/{self.TENANT}", json={"plan": "gratis"}).status_code, 422)
        self.assertEqual(client.get("/llm/quota", params={"tenant": "a:b"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
