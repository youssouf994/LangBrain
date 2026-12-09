"""
Configurazione dei test su Windows (python -m pytest tests_windows).

Stesse scelte di tests/conftest.py (configurazione permissiva, database SEMPRE temporaneo in uno schema del Postgres di
prova `TEST_PG_URL`, chiavi API svuotate), con i
percorsi scritti in avanti (`as_posix`): nel TOML le barre rovesciate di Windows (`C:\\Users`) sono sequenze di escape
non valide. tests/ resta la suite di Linux e della CI; qui stanno i test scritti su Windows e i moduli che rieseguono
quelli di tests/ con questa configurazione.
"""

import os
import sys
from pathlib import Path

# Some modules of tests/ import their neighbours as top-level modules (`from test_something import SOMETHING`).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

os.environ["LANGBRAIN_CONFIG"] = str(Path(__file__).resolve().parent.parent / "tests" / "configurazione_test.toml")

# Postgres di prova obbligatorio: ogni database dei test è uno schema di quel database (vedi tests/pg_isolamento.py).
try:
    from tests import pg_isolamento
except ImportError:  # `tests/` non è un pacchetto importabile in questa modalità di lancio
    import pg_isolamento

pg_isolamento.richiedi()
os.environ["DB_PATH"] = os.environ["LANGBRAIN_DB_URL"] = pg_isolamento.url_predefinito()
for _variabile in ("LANGBRAIN_DB_BACKEND", "DATABASE_URL"):
    os.environ.pop(_variabile, None)


def _toml(percorso: Path) -> str:
    return percorso.as_posix()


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
