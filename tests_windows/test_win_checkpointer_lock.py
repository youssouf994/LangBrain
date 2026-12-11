"""
Il lock unico di `AsyncPostgresSaver` non mette più in fila le scritture quando il saver usa un pool (`app/checkpointer.py`).
"""

import asyncio
import contextlib
import os
import tempfile
import unittest

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app import checkpointer
from app.core import archivio


class GuardiaDelLockTest(unittest.TestCase):
    def test_nella_versione_installata_il_lock_protegge_solo_la_connessione(self):
        """Se fallisce, LangGraph ha cambiato l'uso del lock: rivedere `senza_lock_globale` prima di aggiornare."""
        self.assertTrue(checkpointer.lock_usato_solo_per_la_connessione(AsyncPostgresSaver))

    def test_un_lock_usato_anche_altrove_non_viene_tolto(self):
        class SaverDiverso(AsyncPostgresSaver):
            async def aput_extra(self):
                async with self.lock:
                    pass

        self.assertFalse(checkpointer.lock_usato_solo_per_la_connessione(SaverDiverso))


class LockConPoolTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._cartella = tempfile.TemporaryDirectory()
        self.addCleanup(self._cartella.cleanup)
        self.addAsyncCleanup(archivio.chiudi_motori)
        self.addAsyncCleanup(checkpointer.chiudi_checkpointer)
        self.saver = await checkpointer.apri_checkpointer(os.path.join(self._cartella.name, "cp.db"))

    async def test_il_saver_aperto_non_ha_il_lock_globale(self):
        self.assertIsInstance(self.saver.lock, contextlib.nullcontext)

    async def test_due_operazioni_tengono_due_connessioni_insieme(self):
        """Con il lock la seconda aspetterebbe la prima: qui entrambe sono dentro `_cursor` nello stesso momento."""
        dentro = asyncio.Event()
        rilascia = asyncio.Event()

        async def prima():
            async with self.saver._cursor() as cur:
                await cur.execute("SELECT 1")
                dentro.set()
                await rilascia.wait()

        compito = asyncio.create_task(prima())
        await asyncio.wait_for(dentro.wait(), 10)
        try:
            async def seconda():
                async with self.saver._cursor() as cur:
                    await cur.execute("SELECT 2")
                    return (await cur.fetchone())

            riga = await asyncio.wait_for(seconda(), 5)
            self.assertEqual(list(riga.values()), [2])
        finally:
            rilascia.set()
            await compito

    async def test_scritture_parallele_di_thread_diversi(self):
        from langgraph.checkpoint.base import empty_checkpoint

        async def scrivi(i):
            config = {"configurable": {"thread_id": f"t-{i}", "checkpoint_ns": ""}}
            return await self.saver.aput(config, empty_checkpoint(), {"source": "input", "step": -1}, {})

        risultati = await asyncio.gather(*(scrivi(i) for i in range(8)))
        self.assertEqual(len(risultati), 8)
        for i in range(8):
            self.assertIsNotNone(await self.saver.aget_tuple({"configurable": {"thread_id": f"t-{i}", "checkpoint_ns": ""}}))


if __name__ == "__main__":
    unittest.main()
