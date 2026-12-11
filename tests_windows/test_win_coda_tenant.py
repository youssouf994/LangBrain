"""
Più tenant su un solo motore: contesto del tenant, chiavi per tenant, coda dei lavori e smistatore equo.

Il test che conta di più è `IsolamentoTest`: due aziende, nessuna vede i dati dell'altra, e quella con molti lavori non
blocca quella con pochi.
"""

import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from typing import TypedDict
from unittest.mock import patch

from cryptography.fernet import Fernet
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from sqlalchemy import text

from app.core import archivio, coda_lavori, smistatore as modulo_smistatore
from app.core.coda_lavori import FALLITO, FATTO, IN_ATTESA, IN_CORSO, CodaLavori
from app.core.custode_chiavi import CustodeDiSistema, ErroreChiavi, genera_chiave_principale
from app.core.estensioni import Estensione
from app.core.smistatore import Smistatore, crea_smistatore, gestori_delle_estensioni
from app.core.tenant import (ErroreTenant, con_tenant, nodo_set_tenant, richiedi_tenant, tenant_corrente, tenant_del_thread,
                             thread_id_di, valida_tenant)
from app.db.database import Database
from tests.db_diretto import connetti


class Orologio:
    def __init__(self):
        self.ora = datetime(2026, 12, 11, 9, 0, 0)

    def __call__(self):
        return self.ora


RUOLO_LIMITATO = "lb_rls_prova"   # le query dei test RLS girano con questo ruolo: il superutente di prova ignora la RLS


def prepara_ruolo_limitato(db, tabella: str) -> None:
    """Un ruolo senza privilegi speciali che può usare `tabella`: come l'utente dell'applicazione in produzione."""
    with connetti(db) as conn:
        conn.execute(f"DO $$ BEGIN CREATE ROLE {RUOLO_LIMITATO} NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$")
        schema = conn.execute("SELECT current_schema()").fetchone()[0]
        conn.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO {RUOLO_LIMITATO}')
        conn.execute(f"GRANT SELECT, INSERT ON {tabella} TO {RUOLO_LIMITATO}")


async def come_ruolo_limitato(db) -> None:
    await db.execute(text(f"SET LOCAL ROLE {RUOLO_LIMITATO}"))


class BaseDb(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._cartella = tempfile.TemporaryDirectory()
        self.addCleanup(self._cartella.cleanup)
        self.addAsyncCleanup(archivio.chiudi_motori)
        self.db = os.path.join(self._cartella.name, "tenant.db")
        await Database(self.db).init_db()
        self.chiave = genera_chiave_principale()
        self.custode = CustodeDiSistema(self.db, self.chiave)
        self.orologio = Orologio()
        self.coda = CodaLavori(self.db, self.custode, self.orologio)


# ---------------------------------------------------------------------------------------------- tenant


class TenantTest(unittest.TestCase):
    def test_nomi_validi_e_non_validi(self):
        for buono in ("acme", "ACME-srl", "a.b_c", "7up"):
            self.assertEqual(valida_tenant(buono), buono)
        for cattivo in ("", ":x", "a:b", "-a", "a b", "x" * 101, "a'b", None, 3):
            with self.assertRaises(ErroreTenant, msg=repr(cattivo)):
                valida_tenant(cattivo)

    def test_contesto_annidato_e_ripristinato(self):
        self.assertIsNone(tenant_corrente())
        with self.assertRaises(ErroreTenant):
            richiedi_tenant()
        with con_tenant("a"):
            with con_tenant("b"):
                self.assertEqual(tenant_corrente(), "b")
            self.assertEqual(richiedi_tenant(), "a")
        self.assertIsNone(tenant_corrente())

    def test_thread_id(self):
        self.assertEqual(thread_id_di("acme", "42"), "acme:42")
        self.assertEqual(tenant_del_thread("acme:42"), "acme")
        self.assertEqual(tenant_del_thread("acme:a:b"), "acme")
        for senza in ("42", "", ":42", "acme:"):
            self.assertIsNone(tenant_del_thread(senza))

    def test_nodo_set_tenant(self):
        config = {"configurable": {"thread_id": "acme:1"}}
        self.assertEqual(nodo_set_tenant({}, config), {"tenant_id": "acme"})
        with con_tenant("acme"):
            self.assertEqual(nodo_set_tenant({"tenant_id": "acme"}, config), {"tenant_id": "acme"})
        with con_tenant("altra"), self.assertRaises(ErroreTenant):
            nodo_set_tenant({}, config)
        with self.assertRaises(ErroreTenant):
            nodo_set_tenant({"tenant_id": "altra"}, config)   # una ripresa con il thread di un altro tenant
        with self.assertRaises(ErroreTenant):
            nodo_set_tenant({}, {"configurable": {"thread_id": "42"}})


class TenantNelDatabaseTest(BaseDb):
    async def leggi_impostazione(self):
        async with archivio.motore(self.db).connect() as db:
            return (await db.execute(text("SELECT current_setting('app.tenant_id', true)"))).scalar_one()

    async def test_la_connessione_porta_il_tenant_del_contesto(self):
        self.assertIn(await self.leggi_impostazione(), (None, ""))
        with con_tenant("acme"):
            self.assertEqual(await self.leggi_impostazione(), "acme")
            with con_tenant("beta"):
                self.assertEqual(await self.leggi_impostazione(), "beta")
        self.assertIn(await self.leggi_impostazione(), (None, ""))

    async def test_row_level_security_filtra_per_tenant(self):
        with connetti(self.db) as db:
            db.execute("CREATE TABLE documenti (tenant_id TEXT NOT NULL, titolo TEXT)")
            db.execute("ALTER TABLE documenti ENABLE ROW LEVEL SECURITY")
            db.execute("ALTER TABLE documenti FORCE ROW LEVEL SECURITY")   # vale anche per il proprietario della tabella
            db.execute("CREATE POLICY per_tenant ON documenti USING (tenant_id = current_setting('app.tenant_id', true)) "
                       "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))")
        prepara_ruolo_limitato(self.db, "documenti")
        for tenant, titolo in (("acme", "fattura acme"), ("beta", "fattura beta")):
            with con_tenant(tenant):
                async with archivio.motore(self.db).begin() as db:
                    await come_ruolo_limitato(db)
                    await db.execute(text("INSERT INTO documenti VALUES (:t, :x)"), {"t": tenant, "x": titolo})
        for tenant, atteso in (("acme", ["fattura acme"]), ("beta", ["fattura beta"])):
            with con_tenant(tenant):
                async with archivio.motore(self.db).connect() as db:
                    await come_ruolo_limitato(db)
                    self.assertEqual((await db.execute(text("SELECT titolo FROM documenti"))).scalars().all(), atteso)
            with con_tenant(tenant), self.assertRaises(Exception):   # non può scrivere a nome dell'altro
                async with archivio.motore(self.db).begin() as db:
                    await come_ruolo_limitato(db)
                    altro = "beta" if tenant == "acme" else "acme"
                    await db.execute(text("INSERT INTO documenti VALUES (:t, 'intruso')"), {"t": altro})


# ---------------------------------------------------------------------------------------------- chiavi


class CustodeChiaviTest(BaseDb):
    async def test_senza_chiave_principale_si_ferma(self):
        with patch.dict(os.environ, {"LANGBRAIN_CHIAVE_PRINCIPALE": "", "LANGBRAIN_MASTER_KEY": ""}):
            with self.assertRaises(ErroreChiavi):
                await CustodeDiSistema(self.db).cifra("acme", b"x")
        with self.assertRaises(ErroreChiavi):
            await CustodeDiSistema(self.db, "non-una-chiave").cifra("acme", b"x")

    async def test_chiave_da_ambiente(self):
        with patch.dict(os.environ, {"LANGBRAIN_CHIAVE_PRINCIPALE": self.chiave, "LANGBRAIN_MASTER_KEY": ""}):
            custode = CustodeDiSistema(self.db)
            self.assertEqual(await custode.decifra("acme", await custode.cifra("acme", b"ciao")), b"ciao")
        with patch.dict(os.environ, {"LANGBRAIN_CHIAVE_PRINCIPALE": self.chiave, "LANGBRAIN_MASTER_KEY": genera_chiave_principale()}):
            with self.assertRaises(ErroreChiavi):   # due variabili diverse: ambiguo
                await CustodeDiSistema(self.db).cifra("acme", b"x")

    async def test_ogni_tenant_ha_la_sua_chiave(self):
        cifrato = await self.custode.cifra("acme", b"segreto")
        self.assertNotIn(b"segreto", cifrato)
        self.assertEqual(await self.custode.decifra("acme", cifrato), b"segreto")
        await self.custode.cifra("beta", b"altro")
        with self.assertRaises(ErroreChiavi):
            await self.custode.decifra("beta", cifrato)
        with connetti(self.db) as db:
            avvolte = dict(db.execute("SELECT tenant_id, wrapped_key FROM tenant_keys").fetchall())
        self.assertEqual(set(avvolte), {"acme", "beta"})
        for avvolta in avvolte.values():   # nel database la chiave dei dati non è in chiaro
            with self.assertRaises(Exception):
                Fernet(bytes(avvolta))

    async def test_un_altro_processo_ritrova_la_stessa_chiave(self):
        cifrato = await self.custode.cifra("acme", b"x")
        self.assertEqual(await CustodeDiSistema(self.db, self.chiave).decifra("acme", cifrato), b"x")
        with self.assertRaises(ErroreChiavi):   # con un'altra chiave principale la chiave dei dati non si apre
            await CustodeDiSistema(self.db, genera_chiave_principale()).decifra("acme", cifrato)

    async def test_distruggere_la_chiave_rende_illeggibile_tutto(self):
        cifrato = await self.custode.cifra("acme", b"x")
        self.assertTrue(await self.custode.distruggi("acme"))
        self.assertFalse(await self.custode.distruggi("acme"))
        with self.assertRaises(ErroreChiavi):
            await self.custode.decifra("acme", cifrato)
        with self.assertRaises(ErroreChiavi):   # anche per un custode nuovo: la chiave non c'è più
            await CustodeDiSistema(self.db, self.chiave).decifra("acme", cifrato)

    async def test_rotazione_della_chiave_principale(self):
        cifrato = await self.custode.cifra("acme", b"x")
        nuova = genera_chiave_principale()
        durante = CustodeDiSistema(self.db, f"{nuova},{self.chiave}")
        self.assertEqual(await durante.decifra("acme", cifrato), b"x")
        self.assertEqual(await durante.ricifra_chiavi(), 1)
        dopo = CustodeDiSistema(self.db, nuova)   # la vecchia chiave principale non serve più
        self.assertEqual(await dopo.decifra("acme", cifrato), b"x")


# ---------------------------------------------------------------------------------------------- coda


class CodaTest(BaseDb):
    async def test_accoda_prendi_completa(self):
        id_ = await self.coda.accoda("acme", "fattura", {"origine": "upload"}, b"%PDF-1", "f.pdf", chiave="sha1")
        with connetti(self.db) as db:
            grezzo = bytes(db.execute("SELECT content FROM work_queue WHERE id = ?", (id_,)).fetchone()[0])
        self.assertNotIn(b"%PDF", grezzo)   # nel database il file è cifrato
        self.assertIsNone(await self.coda.prendi("beta"))
        lavoro = await self.coda.prendi("acme", lavoratore="w1")
        self.assertEqual((lavoro.id, lavoro.tenant, lavoro.tipo, lavoro.dati, lavoro.nome_file, lavoro.tentativi),
                         (id_, "acme", "fattura", {"origine": "upload"}, "f.pdf", 1))
        self.assertEqual(await self.coda.contenuto(lavoro), b"%PDF-1")
        self.assertIsNone(await self.coda.prendi("acme"))   # già preso
        await self.coda.completa(id_)
        self.assertIsNone(await self.coda.contenuto(lavoro))   # finito: il file non c'è più
        self.assertEqual((await self.coda.conteggi())["acme"][FATTO], 1)

    async def test_stessa_chiave_una_volta_finche_e_aperto(self):
        primo = await self.coda.accoda("acme", "fattura", chiave="sha1")
        self.assertIsNone(await self.coda.accoda("acme", "fattura", chiave="sha1"))
        self.assertIsNotNone(await self.coda.accoda("beta", "fattura", chiave="sha1"))   # altro tenant: altro lavoro
        self.assertIsNotNone(await self.coda.accoda("acme", "altro_tipo", chiave="sha1"))
        await self.coda.prendi("acme", ["fattura"])
        await self.coda.completa(primo)
        self.assertIsNotNone(await self.coda.accoda("acme", "fattura", chiave="sha1"))   # chiuso: si può riaccodare

    async def test_prese_contemporanee_non_si_sovrappongono(self):
        for i in range(10):
            await self.coda.accoda("acme", "fattura", {"n": i})
        presi = await asyncio.gather(*(self.coda.prendi("acme") for _ in range(12)))
        ids = [p.id for p in presi if p is not None]
        self.assertEqual(len(ids), 10)
        self.assertEqual(len(set(ids)), 10)

    async def test_errori_riprova_con_attesa_poi_fallito(self):
        id_ = await self.coda.accoda("acme", "fattura", contenuto=b"x", tentativi=2)
        await self.coda.prendi("acme")
        self.assertEqual(await self.coda.fallisci(id_, "rete"), IN_ATTESA)
        self.assertIsNone(await self.coda.prendi("acme"))   # deve aspettare
        self.assertEqual(await self.coda.tenant_in_attesa(), [])
        self.orologio.ora += timedelta(seconds=coda_lavori.ATTESA_BASE_SECONDI)
        lavoro = await self.coda.prendi("acme")
        self.assertEqual(lavoro.tentativi, 2)
        self.assertEqual(await self.coda.fallisci(id_, "ancora"), FALLITO)
        self.assertEqual(await self.coda.contenuto(lavoro), b"x")   # fallito: il file resta per riprovare
        self.assertTrue(await self.coda.riprova(id_))
        self.assertEqual((await self.coda.prendi("acme")).tentativi, 1)
        await self.coda.fallisci(id_, "basta", riprova=False)
        await self.coda.scarta(id_)
        self.assertIsNone(await self.coda.contenuto(lavoro))

    async def test_orfani_tornano_in_coda(self):
        id_ = await self.coda.accoda("acme", "fattura", tentativi=1)
        secondo = await self.coda.accoda("acme", "fattura", tentativi=2)
        await self.coda.prendi("acme")
        await self.coda.prendi("acme")
        self.assertEqual(await self.coda.recupera_orfani(timedelta(minutes=30)), 0)
        self.orologio.ora += timedelta(minutes=31)
        self.assertEqual(await self.coda.recupera_orfani(timedelta(minutes=30)), 2)
        stati = (await self.coda.conteggi())["acme"]
        self.assertEqual((stati[IN_ATTESA], stati[FALLITO]), (1, 1))   # il primo aveva un tentativo solo
        self.assertEqual((await self.coda.prendi("acme")).id, secondo)
        self.assertNotEqual(id_, secondo)


# ---------------------------------------------------------------------------------------------- smistatore


class SmistatoreTest(BaseDb):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.eseguiti: list[tuple[str, int, str | None]] = []

    def smistatore(self, gestore, paralleli=1):
        return Smistatore(self.coda, {"fattura": gestore}, paralleli=lambda: paralleli)

    async def svuota(self, smistatore):
        """Giri finché non parte più nulla e nulla è in esecuzione (un giro a posti pieni non fa partire niente)."""
        while await smistatore.giro() or smistatore.in_corso:
            await smistatore.attendi()

    async def test_a_turno_tra_i_tenant(self):
        for n in range(6):
            await self.coda.accoda("acme", "fattura", {"n": n})
        for n in range(2):
            await self.coda.accoda("beta", "fattura", {"n": n})

        async def gestore(lavoro, coda):
            self.eseguiti.append((lavoro.tenant, lavoro.dati["n"], tenant_corrente()))

        await self.svuota(self.smistatore(gestore))
        self.assertEqual([t for t, _, _ in self.eseguiti], ["acme", "beta", "acme", "beta", "acme", "acme", "acme", "acme"])
        self.assertTrue(all(t == c for t, _, c in self.eseguiti))   # ogni lavoro gira nel contesto del suo tenant

    async def test_mai_piu_di_paralleli_insieme(self):
        for n in range(6):
            await self.coda.accoda(f"t{n % 3}", "fattura", {"n": n})
        insieme = picco = 0

        async def gestore(lavoro, coda):
            nonlocal insieme, picco
            insieme += 1
            picco = max(picco, insieme)
            await asyncio.sleep(0.5)   # più di una query di `prendi` (i test non hanno pool): i due lavori si sovrappongono
            insieme -= 1

        smistatore = self.smistatore(gestore, paralleli=2)
        self.assertEqual(await smistatore.giro(), 2)
        self.assertEqual(await smistatore.giro(), 0)   # pieno
        await self.svuota(smistatore)
        self.assertEqual(picco, 2)
        self.assertEqual((await self.coda.conteggi())["t0"][FATTO], 2)

    async def test_un_errore_riprova_e_poi_fallisce(self):
        id_ = await self.coda.accoda("acme", "fattura", tentativi=2)

        async def gestore(lavoro, coda):
            raise RuntimeError("OCR non disponibile")

        smistatore = self.smistatore(gestore)
        await self.svuota(smistatore)
        self.orologio.ora += timedelta(minutes=1)
        await self.svuota(smistatore)
        with connetti(self.db) as db:
            stato, tentativi, errore = db.execute("SELECT status, attempts, error FROM work_queue WHERE id = ?", (id_,)).fetchone()
        self.assertEqual((stato, tentativi), (FALLITO, 2))
        self.assertIn("OCR non disponibile", errore)

    async def test_lo_spegnimento_rimette_in_coda_senza_perdere_il_tentativo(self):
        await self.coda.accoda("acme", "fattura", tentativi=1)
        partito = asyncio.Event()

        async def gestore(lavoro, coda):
            partito.set()
            await asyncio.sleep(60)

        smistatore = self.smistatore(gestore)
        await smistatore.giro()
        await partito.wait()
        await smistatore.ferma()
        lavoro = await self.coda.prendi("acme")
        self.assertIsNotNone(lavoro)
        self.assertEqual(lavoro.tentativi, 1)

    async def test_sorveglia_lavora_e_si_ferma(self):
        await self.coda.accoda("acme", "fattura")
        fatto = asyncio.Event()

        async def gestore(lavoro, coda):
            fatto.set()

        compito = asyncio.create_task(Smistatore(self.coda, {"fattura": gestore}, paralleli=lambda: 1, intervallo=0.05).sorveglia())
        await asyncio.wait_for(fatto.wait(), 10)
        compito.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await compito

    async def test_gestori_dalle_estensioni(self):
        async def g(lavoro, coda):
            pass

        self.assertIsNone(crea_smistatore([Estensione(nome="vuota")], self.db))
        self.assertIsNone(modulo_smistatore.attivo())
        creato = crea_smistatore([Estensione(nome="a", lavori={"fattura": g})], self.db)
        self.addCleanup(setattr, modulo_smistatore, "_attivo", None)
        self.assertIs(modulo_smistatore.attivo(), creato)
        self.assertEqual(set(creato.gestori), {"fattura"})
        with self.assertRaises(ValueError):
            gestori_delle_estensioni([Estensione(nome="a", lavori={"fattura": g}), Estensione(nome="b", lavori={"fattura": g})])


# ---------------------------------------------------------------------------------------------- isolamento


class StatoFattura(TypedDict, total=False):
    tenant_id: str
    visti: list[str]


class IsolamentoTest(BaseDb):
    """Due aziende sullo stesso motore: coda -> smistatore -> set_tenant -> stesso grafo per tutti, dati separati."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        with connetti(self.db) as db:
            db.execute("CREATE TABLE registro (tenant_id TEXT NOT NULL DEFAULT current_setting('app.tenant_id', true), testo TEXT)")
            db.execute("ALTER TABLE registro ENABLE ROW LEVEL SECURITY")
            db.execute("ALTER TABLE registro FORCE ROW LEVEL SECURITY")
            db.execute("CREATE POLICY per_tenant ON registro USING (tenant_id = current_setting('app.tenant_id', true))")
        prepara_ruolo_limitato(self.db, "registro")

        async def registra(stato: StatoFattura):
            # Il nodo non riceve il tenant da nessuno: lo vede dal contesto, e l'archivio lo porta a Postgres.
            async with archivio.motore(self.db).begin() as db:
                await come_ruolo_limitato(db)
                await db.execute(text("INSERT INTO registro (testo) VALUES (:t)"), {"t": f"{richiedi_tenant()} letto"})
                visti = (await db.execute(text("SELECT tenant_id FROM registro"))).scalars().all()
            return {"visti": sorted(set(visti))}

        grafo = StateGraph(StatoFattura)
        grafo.add_node("set_tenant", nodo_set_tenant)
        grafo.add_node("registra", registra)
        grafo.add_edge(START, "set_tenant")
        grafo.add_edge("set_tenant", "registra")
        grafo.add_edge("registra", END)
        self.grafo = grafo.compile(checkpointer=InMemorySaver())
        self.ordine: list[str] = []

        async def gestisci(lavoro, coda):
            self.ordine.append(lavoro.tenant)
            config = {"configurable": {"thread_id": thread_id_di(lavoro.tenant, str(lavoro.dati["fattura"]))}}
            await self.grafo.ainvoke({}, config)

        self.smistatore = Smistatore(self.coda, {"fattura": gestisci}, paralleli=lambda: 2)

    async def test_due_aziende_non_si_vedono_e_la_piccola_non_aspetta(self):
        for n in range(20):
            await self.coda.accoda("grande", "fattura", {"fattura": n}, contenuto=f"G{n}".encode(), chiave=f"g{n}")
        for n in range(2):
            await self.coda.accoda("piccola", "fattura", {"fattura": n}, contenuto=f"P{n}".encode(), chiave=f"p{n}")

        while await self.smistatore.giro():
            await self.smistatore.attendi()

        # La piccola ha finito entro i primi 4 lavori, non dopo i 20 della grande.
        self.assertLessEqual(max(i for i, t in enumerate(self.ordine) if t == "piccola"), 3)
        for tenant, fatture in (("grande", 20), ("piccola", 2)):
            for n in range(fatture):
                stato = (await self.grafo.aget_state({"configurable": {"thread_id": thread_id_di(tenant, str(n))}})).values
                self.assertEqual(stato["tenant_id"], tenant)
                self.assertEqual(stato["visti"], [tenant])   # ogni lavoro ha visto solo le righe della sua azienda
            with con_tenant(tenant):
                async with archivio.motore(self.db).connect() as db:
                    await come_ruolo_limitato(db)
                    righe = (await db.execute(text("SELECT tenant_id FROM registro"))).scalars().all()
            self.assertEqual(righe, [tenant] * fatture)
        conteggi = await self.coda.conteggi()
        self.assertEqual((conteggi["grande"][FATTO], conteggi["piccola"][FATTO]), (20, 2))
        self.assertEqual(conteggi["grande"][IN_CORSO], 0)
        with connetti(self.db) as db:   # finiti: nessun file resta in coda
            self.assertEqual(db.execute("SELECT COUNT(*) FROM work_queue WHERE content IS NOT NULL").fetchone()[0], 0)

    async def test_un_thread_di_un_altra_azienda_viene_rifiutato(self):
        with con_tenant("piccola"):
            with self.assertRaises(ErroreTenant):
                await self.grafo.ainvoke({}, {"configurable": {"thread_id": thread_id_di("grande", "1")}})


if __name__ == "__main__":
    unittest.main()
