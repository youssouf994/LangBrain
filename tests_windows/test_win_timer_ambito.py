"""
Ambito delle scadenze HITL: più grafi sulla stessa tabella `hitl_scadenze` senza pestarsi i piedi.

Prima della colonna `ambito` un `GestoreTimerHitl` leggeva tutte le scadenze, non trovava nel proprio grafo l'interrupt di quelle
di un altro grafo e le cancellava come "già gestite". Qui due gestori (due grafi finti) condividono lo stesso database.
"""

import os
import tempfile
import unittest
from types import SimpleNamespace

from alembic import command
from sqlalchemy import inspect

from app.core import archivio
from app.core.configurazione import costruisci_configurazione, imposta_configurazione
from app.db import migrazioni
from app.graph.timer_hitl import AMBITO_PREDEFINITO, GestoreTimerHitl
from tests.db_diretto import connetti


class Orologio:
    def __init__(self):
        self.ora = 1_000_000.0

    def __call__(self):
        return self.ora


class GrafoFinto:
    """Quanto basta al gestore: `aget_state` con l'interrupt in attesa e `ainvoke` che lo chiude."""

    def __init__(self):
        self.in_attesa: dict[str, str] = {}   # thread -> id dell'interrupt
        self.ripresi: list[str] = []

    async def aget_state(self, config):
        thread = config["configurable"]["thread_id"]
        if thread not in self.in_attesa:
            return SimpleNamespace(tasks=[])
        interruzione = SimpleNamespace(id=self.in_attesa[thread], value={"type": "approvazione"})
        return SimpleNamespace(tasks=[SimpleNamespace(interrupts=[interruzione])])

    async def ainvoke(self, comando, config):
        thread = config["configurable"]["thread_id"]
        self.ripresi.append(thread)
        self.in_attesa.pop(thread, None)


class AmbitoTimerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        imposta_configurazione(costruisci_configurazione(
            {"hitl": {"timer_attivo": 1, "timer_predefinito_secondi": 60, "azione_alla_scadenza": "respingi"}}))
        self.addCleanup(imposta_configurazione, None)
        self._cartella = tempfile.TemporaryDirectory()
        self.addCleanup(self._cartella.cleanup)
        self.addAsyncCleanup(archivio.chiudi_motori)
        self.db = os.path.join(self._cartella.name, "ambito.db")
        self.orologio = Orologio()
        self.grafo_core, self.grafo_nodo = GrafoFinto(), GrafoFinto()
        self.core = GestoreTimerHitl(lambda: self.grafo_core, self.db, self.orologio)
        self.nodo = GestoreTimerHitl(lambda: self.grafo_nodo, self.db, self.orologio, ambito="nodo_fatture")
        await self.core.assicura_tabella()

    async def registra(self, gestore, grafo, thread, interrupt="i-1"):
        grafo.in_attesa[thread] = interrupt
        return await gestore.stato(thread)

    async def test_la_scadenza_di_un_grafo_non_cancella_quelle_dell_altro(self):
        await self.registra(self.core, self.grafo_core, "t-core")
        await self.registra(self.nodo, self.grafo_nodo, "t-nodo")
        self.orologio.ora += 61

        self.assertEqual(await self.core.processa_scadute(), ["t-core"])
        self.assertEqual(self.grafo_nodo.ripresi, [])
        self.assertEqual([v["thread_id"] for v in await self.nodo.elenco()], ["t-nodo"])   # prima veniva cancellata qui

        self.assertEqual(await self.nodo.processa_scadute(), ["t-nodo"])
        self.assertEqual(self.grafo_core.ripresi, ["t-core"])

    async def test_l_elenco_mostra_solo_le_scadenze_del_proprio_grafo(self):
        await self.registra(self.core, self.grafo_core, "t-core")
        await self.registra(self.nodo, self.grafo_nodo, "t-nodo")
        self.assertEqual([v["thread_id"] for v in await self.core.elenco()], ["t-core"])
        self.assertEqual([v["thread_id"] for v in await self.nodo.elenco()], ["t-nodo"])

    async def test_lo_stesso_thread_in_due_grafi_ha_due_scadenze_distinte(self):
        await self.registra(self.core, self.grafo_core, "t-comune", "i-core")
        self.orologio.ora += 30
        stato_nodo = await self.registra(self.nodo, self.grafo_nodo, "t-comune", "i-nodo")
        stato_core = await self.core.stato("t-comune")
        self.assertEqual(stato_core["secondi_rimanenti"], 30)
        self.assertEqual(stato_nodo["secondi_rimanenti"], 60)

        self.grafo_nodo.in_attesa.clear()   # il nodo chiude la sua attesa: quella del core resta
        await self.nodo.stato("t-comune")
        self.assertEqual(len(await self.core.elenco()), 1)
        self.assertEqual(await self.nodo.elenco(), [])

    async def test_ambito_vuoto_rifiutato(self):
        with self.assertRaises(ValueError):
            GestoreTimerHitl(lambda: None, self.db, ambito="")

    async def test_una_tabella_creata_prima_dell_ambito_viene_portata_alla_nuova_chiave(self):
        vecchio = os.path.join(self._cartella.name, "vecchio.db")
        with connetti(vecchio) as db:
            db.execute("""CREATE TABLE hitl_scadenze (thread_id VARCHAR(255) PRIMARY KEY, interrupt_id TEXT NOT NULL, tipo TEXT,
                          creato_il FLOAT NOT NULL, scade_il FLOAT NOT NULL, durata_secondi INTEGER NOT NULL,
                          stato TEXT NOT NULL DEFAULT 'attesa')""")
            db.execute("INSERT INTO hitl_scadenze (thread_id, interrupt_id, creato_il, scade_il, durata_secondi) "
                       "VALUES ('t-vecchio', 'i-1', 1, 2, 1)")
        gestore = GestoreTimerHitl(lambda: None, vecchio, self.orologio)
        await gestore.assicura_tabella()
        await gestore.assicura_tabella()   # idempotente
        with connetti(vecchio) as db:
            self.assertEqual(db.execute("SELECT ambito, thread_id FROM hitl_scadenze").fetchall(), [(AMBITO_PREDEFINITO, "t-vecchio")])
        async with archivio.motore(vecchio).connect() as db:
            chiave = await db.run_sync(lambda c: inspect(c).get_pk_constraint("hitl_scadenze"))
        self.assertEqual(chiave["constrained_columns"], ["ambito", "thread_id"])


class MigrazioneAmbitoTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._cartella = tempfile.TemporaryDirectory()
        self.addCleanup(self._cartella.cleanup)
        self.addAsyncCleanup(archivio.chiudi_motori)
        self.db = os.path.join(self._cartella.name, "migrazione.db")

    async def migra(self, revisione):
        async with archivio.motore(self.db).begin() as db:
            await db.run_sync(lambda c: command.upgrade(migrazioni._configurazione(c), revisione))

    async def test_la_revisione_0003_assegna_le_scadenze_esistenti_al_core(self):
        await self.migra("0002")
        with connetti(self.db) as db:
            db.execute("INSERT INTO hitl_scadenze (thread_id, interrupt_id, creato_il, scade_il, durata_secondi) "
                       "VALUES ('t-1', 'i-1', 1, 2, 1)")
        await self.migra("head")
        with connetti(self.db) as db:
            self.assertEqual(db.execute("SELECT ambito, thread_id FROM hitl_scadenze").fetchall(), [(AMBITO_PREDEFINITO, "t-1")])
        async with archivio.motore(self.db).connect() as db:
            chiave = await db.run_sync(lambda c: inspect(c).get_pk_constraint("hitl_scadenze"))
        self.assertEqual(chiave["constrained_columns"], ["ambito", "thread_id"])

    async def test_downgrade_e_di_nuovo_upgrade(self):
        await self.migra("head")
        with connetti(self.db) as db:
            db.execute("INSERT INTO hitl_scadenze (ambito, thread_id, interrupt_id, creato_il, scade_il, durata_secondi) "
                       "VALUES ('langbrain', 't-1', 'i-1', 1, 2, 1), ('altro', 't-1', 'i-2', 1, 2, 1)")
        async with archivio.motore(self.db).begin() as db:
            await db.run_sync(lambda c: command.downgrade(migrazioni._configurazione(c), "0002"))
        with connetti(self.db) as db:
            self.assertEqual(db.execute("SELECT thread_id, interrupt_id FROM hitl_scadenze").fetchall(), [("t-1", "i-1")])
        await self.migra("head")


if __name__ == "__main__":
    unittest.main()
