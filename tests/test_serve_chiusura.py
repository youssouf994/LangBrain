"""Chiusura di `python -m app.serve`: il supervisore non aspetta per sempre un worker che non si ferma (issue #17)."""

import multiprocessing
import time
import unittest
from unittest import mock

from app import serve


def _resta_vivo() -> None:   # un worker che ignora lo stop: non esce da solo
    time.sleep(600)


def _esce_subito() -> None:
    pass


class _Worker:
    """Quanto basta di `uvicorn.supervisors.multiprocess.Process` per `join_all`: il processo vero e il suo pid."""

    def __init__(self, bersaglio):
        self.process = multiprocessing.get_context("spawn").Process(target=bersaglio, daemon=True)
        self.process.start()

    @property
    def pid(self):
        return self.process.pid


def _supervisore(*worker) -> serve._Supervisore:
    supervisore = serve._Supervisore.__new__(serve._Supervisore)   # senza config né socket: serve solo join_all
    supervisore.processes = list(worker)
    return supervisore


class ChiusuraSupervisoreTest(unittest.TestCase):
    def test_un_worker_che_non_si_ferma_viene_chiuso_a_forza_entro_l_attesa(self):
        appeso, ordinato = _Worker(_resta_vivo), _Worker(_esce_subito)
        with mock.patch.object(serve, "ATTESA_WORKER_SECONDI", 2):
            inizio = time.monotonic()
            _supervisore(appeso, ordinato).join_all()
            durata = time.monotonic() - inizio
        self.assertFalse(appeso.process.is_alive())
        self.assertFalse(ordinato.process.is_alive())
        self.assertLess(durata, 15)

    def test_i_worker_che_escono_da_soli_non_vengono_toccati(self):
        worker = _Worker(_esce_subito)
        with mock.patch.object(serve, "ATTESA_WORKER_SECONDI", 30):
            inizio = time.monotonic()
            _supervisore(worker).join_all()
            durata = time.monotonic() - inizio
        self.assertEqual(worker.process.exitcode, 0)   # uscito da solo, non terminato (kill darebbe un codice diverso)
        self.assertLess(durata, 15)


if __name__ == "__main__":
    unittest.main()
