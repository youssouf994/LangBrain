"""
Configurazione condivisa dei test.

- I test usano una configurazione permissiva (dispositivi non elencati consentiti) così i dispositivi finti dei test
  non devono comparire in configurazione.toml. I test che verificano l'elenco esplicito dei dispositivi usano
  `imposta_configurazione` con un oggetto proprio.
- Il database è SEMPRE temporaneo: uno schema del Postgres di prova (`TEST_PG_URL`, vedi `tests/pg_isolamento.py`). Un
  test che per errore raggiungesse un gestore reale (es. `DELETE /system/reset`) non deve poter toccare il database
  indicato nel `.env`. Le variabili vanno impostate prima che i moduli dell'applicazione vengano importati, perciò stanno
  qui, a livello di modulo.
- Le chiavi API sono svuotate: i test non devono dipendere da quelle che uno sviluppatore ha nel proprio `.env`
  (`load_dotenv` non sovrascrive le variabili già presenti, nemmeno se vuote). Ogni test imposta le chiavi che gli servono.
"""

import os
from pathlib import Path

os.environ["LANGBRAIN_CONFIG"] = str(Path(__file__).with_name("configurazione_test.toml"))

# Postgres di prova obbligatorio: ogni database dei test è uno schema di quel database.
try:
    from tests import pg_isolamento
except ImportError:  # `tests/` non è un pacchetto importabile in questa modalità di lancio
    import pg_isolamento

pg_isolamento.richiedi()
# Anche LANGBRAIN_DB_URL punta allo schema di prova: `load_dotenv` non sovrascrive una variabile già presente, quindi il
# database del .env non si raggiunge nemmeno da un percorso che non passa per DB_PATH.
os.environ["DB_PATH"] = os.environ["LANGBRAIN_DB_URL"] = pg_isolamento.url_predefinito()
for _variabile in ("LANGBRAIN_DB_BACKEND", "DATABASE_URL"):
    os.environ.pop(_variabile, None)

for _variabile in ("API_KEY", "API_KEY_TIROCINANTE", "API_KEY_MEDICO_DI_GUARDIA", "API_KEY_PRIMARIO",
                   "API_KEY_VIEWER", "API_KEY_OPERATOR", "API_KEY_ADMIN"):
    os.environ[_variabile] = ""

pg_isolamento.installa()


def pytest_runtest_setup(item):
    pg_isolamento.prima_di_ogni_test()


def pytest_sessionfinish(session, exitstatus):
    pg_isolamento.pulisci()


def pytest_runtest_teardown(item):
    """Lo stato globale di protezione LLM e metriche non deve passare da un test all'altro."""
    from app.core import metriche
    from app.core.protezione_llm import protezione
    protezione.azzera()
    metriche.azzera()
