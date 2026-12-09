"""Archivio: solo Postgres (SQLite rifiutato con un messaggio chiaro), traduzione di sslmode, schema dedicato, un motore per database, nessuna password nei log."""

import os
import unittest
from unittest import mock

from sqlalchemy import text

from app.core import archivio

# La funzione vera: nei test `archivio.url_database` è avvolta da `tests/pg_isolamento.py`, che trasforma i percorsi di file in schemi.
url_database = getattr(archivio.url_database, "originale", archivio.url_database)

URL = "postgresql://u:p@h/d"


def ambiente(**variabili):
    """Ambiente pulito per la scelta del database: solo le variabili indicate (le altre del database vengono tolte)."""
    pulito = {k: v for k, v in os.environ.items() if k not in ("LANGBRAIN_DB_URL", "LANGBRAIN_DB_BACKEND", "DATABASE_URL", "DB_PATH")}
    return mock.patch.dict(os.environ, {**pulito, **variabili}, clear=True)


class UrlTest(unittest.TestCase):
    def test_url_postgres_usa_asyncpg(self):
        self.assertEqual(url_database("postgres://u:p@h:5432/d"), "postgresql+asyncpg://u:p@h:5432/d")
        self.assertEqual(url_database("postgresql://u:p@h/d"), "postgresql+asyncpg://u:p@h/d")

    def test_senza_percorso_si_usa_langbrain_db_url(self):
        with ambiente(LANGBRAIN_DB_URL=URL):
            self.assertEqual(url_database(), "postgresql+asyncpg://u:p@h/d")

    def test_un_percorso_di_file_sqlite_e_rifiutato_con_un_messaggio_chiaro(self):
        with self.assertRaisesRegex(archivio.ErroreConfigurazioneDb, "SQLite"):
            url_database("dati/x.db")
        with self.assertRaisesRegex(archivio.ErroreConfigurazioneDb, "SQLite"):
            url_database("sqlite:///x.db")

    def test_database_non_supportato(self):
        with self.assertRaises(archivio.ErroreConfigurazioneDb):
            url_database("mysql://u:p@h/d")

    def test_sslmode_diventa_ssl(self):
        url = url_database("postgresql://u:p@h/d?sslmode=require")
        self.assertIn("ssl=require", url)
        self.assertNotIn("sslmode", url)
        self.assertIn("sslmode=require", archivio.url_per_psycopg("postgresql://u:p@h/d?sslmode=require"))

    def test_schema_dell_url_si_applica_al_driver_e_a_psycopg(self):
        url = "postgresql://u:p@h/d?lb_schema=s1"
        self.assertEqual(archivio.schema_dell_url(url_database(url)), "s1")
        self.assertIn("search_path%3Ds1", archivio.url_per_psycopg(url))

    def test_url_con_schema(self):
        self.assertEqual(archivio.url_con_schema("demo", URL), URL + "?lb_schema=demo")
        self.assertEqual(archivio.url_con_schema("demo", URL + "?sslmode=require"), URL + "?sslmode=require&lb_schema=demo")
        with ambiente(LANGBRAIN_DB_URL=URL):
            self.assertEqual(archivio.url_con_schema("demo"), URL + "?lb_schema=demo")
        for nome in ("Demo", "demo; DROP", "1demo", "x" * 64, ""):
            with self.assertRaises(ValueError):
                archivio.url_con_schema(nome, URL)

    def test_password_mascherata(self):
        self.assertNotIn("segreta", archivio.url_mascherato("postgresql://u:segreta@h/d"))


class VerificaConfigurazioneTest(unittest.TestCase):
    def setUp(self):
        # La verifica usa `archivio.url_database`: qui deve essere quella vera, non quella dei test.
        patcher = mock.patch.object(archivio, "url_database", url_database)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_un_url_postgres_e_accettato(self):
        with ambiente(LANGBRAIN_DB_URL=URL):
            archivio.verifica_configurazione()

    def test_senza_url_l_avvio_si_ferma_con_un_messaggio_chiaro(self):
        with ambiente():
            with self.assertRaisesRegex(archivio.ErroreConfigurazioneDb, "LANGBRAIN_DB_URL"):
                archivio.verifica_configurazione()

    def test_un_url_che_non_e_postgres_e_rifiutato(self):
        with ambiente(LANGBRAIN_DB_URL="sqlite:///x.db"):
            with self.assertRaisesRegex(archivio.ErroreConfigurazioneDb, "SQLite"):
                archivio.verifica_configurazione()

    def test_backend_sqlite_rimasto_nel_env_e_rifiutato(self):
        with ambiente(LANGBRAIN_DB_URL=URL, LANGBRAIN_DB_BACKEND="sqlite"):
            with self.assertRaisesRegex(archivio.ErroreConfigurazioneDb, "SQLite non è più supportato"):
                archivio.verifica_configurazione()

    def test_backend_postgres_rimasto_nel_env_avvisa_soltanto(self):
        with ambiente(LANGBRAIN_DB_URL=URL, LANGBRAIN_DB_BACKEND="postgres"):
            with self.assertLogs("app.core.archivio", level="WARNING") as log:
                archivio.verifica_configurazione()
        self.assertIn("LANGBRAIN_DB_BACKEND", " ".join(log.output))

    def test_db_path_a_file_rimasto_nel_env_e_rifiutato_e_nomina_la_variabile(self):
        with ambiente(LANGBRAIN_DB_URL=URL, DB_PATH="langbrain.db"):
            with self.assertRaisesRegex(archivio.ErroreConfigurazioneDb, "DB_PATH='langbrain.db'"):
                archivio.verifica_configurazione()

    def test_database_url_non_letta_avvisa_senza_mostrare_l_url(self):
        with ambiente(DATABASE_URL="postgresql://u:segretissima@h/d"):
            with self.assertLogs("app.core.archivio", level="WARNING") as log:
                with self.assertRaises(archivio.ErroreConfigurazioneDb):  # e senza LANGBRAIN_DB_URL l'avvio si ferma
                    archivio.verifica_configurazione()
        testo = " ".join(log.output)
        self.assertIn("LANGBRAIN_DB_URL", testo)
        self.assertNotIn("segretissima", testo)

    def test_nessun_avviso_con_la_configurazione_giusta(self):
        with ambiente(LANGBRAIN_DB_URL=URL, DATABASE_URL=URL):
            with self.assertNoLogs("app.core.archivio", level="WARNING"):
                archivio.verifica_configurazione()


class MotoreTest(unittest.IsolatedAsyncioTestCase):
    async def test_un_motore_per_database_riusato(self):
        percorso = os.environ["DB_PATH"]
        self.assertIs(archivio.motore(percorso), archivio.motore(percorso))
        async with archivio.motore(percorso).begin() as conn:
            await conn.execute(text("CREATE TABLE IF NOT EXISTS prova_motore (a INTEGER)"))
            await conn.execute(text("DELETE FROM prova_motore"))
            await conn.execute(text("INSERT INTO prova_motore (a) VALUES (:a)"), {"a": 7})
        async with archivio.motore(percorso).connect() as conn:
            self.assertEqual((await conn.execute(text("SELECT a FROM prova_motore"))).scalar_one(), 7)
        await archivio.chiudi_motori()


if __name__ == "__main__":
    unittest.main()
