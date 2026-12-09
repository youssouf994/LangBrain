import os
import logging

from sqlalchemy import delete, insert

from app.core import archivio
from app.core.configurazione import get_configurazione
from app.db import migrazioni, schema

logger = logging.getLogger(__name__)

# Il database è Postgres (`LANGBRAIN_DB_URL`, letto da `app.core.archivio`): None vuol dire "il database configurato".
# `DB_PATH` resta solo per i test, che lo impostano a un percorso temporaneo trasformato in uno schema Postgres isolato
# (`tests/pg_isolamento.py`); in produzione un percorso di file è rifiutato con un errore chiaro (SQLite non è più supportato).
DB_PATH: str | None = os.getenv("DB_PATH") or None

class Database:
    def __init__(self, db_path: str | None = DB_PATH):
        self.db_path = db_path

    async def init_db(self):
        try:
            async with archivio.motore(self.db_path).begin() as db:
                # 1-5. Schema (tabelle, colonne, indici): lo porta all'ultima revisione Alembic (`migrations/`,
                # `docs/MIGRAZIONI.md`). Un database di prima di Alembic viene preso in carico dalla revisione 0001.
                await db.run_sync(migrazioni.aggiorna_schema)

                # 6. Conflitto dimostrativo: solo se richiesto da configurazione.toml ([demo] conflitto_all_avvio = 1).
                # Di default il database non riceve dati di prova in automatico.
                if get_configurazione().demo_conflitto_all_avvio:
                    # Elimina vecchi eventi di test simili per evitare accumuli a ogni riavvio
                    await db.execute(delete(schema.events).where(
                        schema.events.c.actor == "agent_security", schema.events.c.target == "ac_living_room"))
                    await db.execute(insert(schema.events).values(
                        actor="agent_security", action="FORCE_SHUTDOWN", target="ac_living_room",
                        old_value="22.5°C", new_value="OFF", reasoning="Simulazione: Finestra Aperta!", escalated=0))
                    logger.info("Conflitto dimostrativo inserito su 'events' ([demo] conflitto_all_avvio = 1).")

                logger.info("Database inizializzato: %s", archivio.url_mascherato(self.db_path))

        except Exception as e:
            logger.error(f"Errore durante l'inizializzazione/migrazione del database: {e}")
            raise
