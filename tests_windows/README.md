# tests_windows

Suite di Windows: `conftest.py` proprio (percorsi con `as_posix`, `tests/` nel `sys.path`) e un modulo `test_win_<nome>.py` per ogni
modulo di `tests/`, che lo riesegue con `from tests.<nome> import *`. `tests/` è la suite di Linux e della CI; i test nuovi del nucleo
stanno in `tests/` (con il suo modulo qui), quelli scritti solo per Windows stanno qui.

    TEST_PG_URL=postgresql://postgres:prova@localhost:55433/langbrain_test python -m pytest tests_windows -q -p no:cacheprovider

Come `tests/`, gira su un Postgres di prova (`docker compose -f docker-compose.test.yml up -d`): ogni database temporaneo è uno schema
(`tests/pg_isolamento.py`), e per guardare dentro il database di un test si usa `tests/db_diretto.py`.

## Fallimenti noti: nessuno

La suite di Windows passa per intero. I vecchi fallimenti `PermissionError [WinError 32]` (un file SQLite ancora aperto alla pulizia della
cartella temporanea) e il loro rimedio `tests/sqlite_chiusura.py` non esistono più: dal 2026-12-09 SQLite è stato eliminato e il database
dei test non è più un file. Il nodo premium (`langBrainInvoices`) ha ancora il suo `_ConnessioneChiusaAllUscita` nel proprio
`tests_windows/conftest.py`: diventa inutile quando anche il nodo passa a Postgres.

## Test instabili

- `test_win_errori_llm.py::RicaricaEnvTest` rilevava il `.env` dalla data di modifica: ora il test imposta date crescenti e non dipende
  dalla risoluzione del file system.
