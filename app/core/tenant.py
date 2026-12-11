"""
Il tenant (l'azienda, il cliente) per conto del quale gira il lavoro in corso.

Un solo motore serve più tenant: il tenant è un DATO che accompagna il lavoro, non una parte della forma del grafo. Lo porta
un `ContextVar`, come il correlation id di `app/core/contesto.py`, quindi arriva da solo a ogni funzione e a ogni task creato
dentro il lavoro, senza passarlo di mano in mano:

  - `con_tenant("acme")` apre il contesto (lo fa lo smistatore della coda prima di ogni lavoro, e chi riprende un thread);
  - `tenant_corrente()` / `richiedi_tenant()` lo leggono;
  - l'archivio (`app/core/archivio.py`) lo scrive in `app.tenant_id` di Postgres su ogni connessione che prende dentro il
    contesto: le tabelle con Row Level Security (`current_setting('app.tenant_id', true)`) filtrano da sole;
  - `thread_id_di(tenant, id)` = `"<tenant>:<id>"`: i checkpoint di due tenant non si scontrano anche con lo stesso id;
  - `nodo_set_tenant` è il primo nodo di un grafo multi-tenant: scrive il tenant nello stato (resta nel checkpoint) e
    rifiuta un thread di un altro tenant.

Il nome di un tenant è breve e semplice (lettere, cifre, `_`, `.`, `-`; niente `:` perché separa il tenant nel thread).
"""

import contextlib
import re
from contextvars import ContextVar
from typing import Any, Iterator

from langchain_core.runnables import RunnableConfig

CHIAVE_STATO = "tenant_id"
SEPARATORE_THREAD = ":"

_tenant: ContextVar[str | None] = ContextVar("langbrain_tenant", default=None)
_NOME_VALIDO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")


class ErroreTenant(ValueError):
    """Tenant mancante, non valido o diverso da quello del thread."""


def valida_tenant(tenant: Any) -> str:
    """Il nome del tenant se è valido, altrimenti `ErroreTenant`."""
    if not isinstance(tenant, str) or not _NOME_VALIDO.match(tenant):
        raise ErroreTenant(f"Tenant non valido: {tenant!r} (1-100 caratteri tra lettere, cifre, '_', '.', '-'; inizia con lettera o cifra).")
    return tenant


def tenant_corrente() -> str | None:
    return _tenant.get()


def richiedi_tenant() -> str:
    """Il tenant del contesto; `ErroreTenant` se il lavoro non ne ha uno (meglio fermarsi che scrivere dati senza padrone)."""
    tenant = _tenant.get()
    if tenant is None:
        raise ErroreTenant("Nessun tenant nel contesto: il lavoro va eseguito dentro `con_tenant(...)`.")
    return tenant


@contextlib.contextmanager
def con_tenant(tenant: str) -> Iterator[str]:
    """Esegue il blocco per conto di `tenant`; alla fine torna il tenant di prima."""
    gettone = _tenant.set(valida_tenant(tenant))
    try:
        yield tenant
    finally:
        _tenant.reset(gettone)


def thread_id_di(tenant: str, identificativo: str) -> str:
    """L'id del thread LangGraph di un lavoro del tenant: `"<tenant>:<identificativo>"`."""
    return f"{valida_tenant(tenant)}{SEPARATORE_THREAD}{identificativo}"


def tenant_del_thread(thread_id: str) -> str | None:
    """Il tenant scritto nell'id del thread, oppure None se l'id non ne porta uno."""
    tenant, separatore, resto = (thread_id or "").partition(SEPARATORE_THREAD)
    if not separatore or not resto or not _NOME_VALIDO.match(tenant):
        return None
    return tenant


def nodo_set_tenant(stato: dict[str, Any], config: RunnableConfig) -> dict[str, Any]:
    """
    Primo nodo di un grafo multi-tenant (una funzione, niente LLM). Il tenant viene dall'id del thread; se nel contesto ce n'è
    già uno deve coincidere, e così quello già nello stato (una ripresa). Restituisce `{"tenant_id": tenant}` per lo stato.
    """
    thread_id = ((config or {}).get("configurable") or {}).get("thread_id", "")
    tenant = tenant_del_thread(str(thread_id))
    if tenant is None:
        raise ErroreTenant(f"Il thread {thread_id!r} non porta un tenant: usare `thread_id_di(tenant, id)`.")
    for altro in (tenant_corrente(), (stato or {}).get(CHIAVE_STATO)):
        if altro is not None and altro != tenant:
            raise ErroreTenant(f"Il thread {thread_id!r} è del tenant '{tenant}', non di '{altro}'.")
    return {CHIAVE_STATO: tenant}
