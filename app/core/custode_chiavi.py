"""
Custode delle chiavi: cifra e decifra i contenuti di un tenant (per esempio i file in coda) con una chiave SOLO sua.

Schema a busta (envelope encryption):
  - ogni tenant ha una chiave dei dati, generata al primo uso;
  - la chiave dei dati è salvata nella tabella `tenant_keys` cifrata con la chiave principale, che non è mai nel database:
    sta in `LANGBRAIN_CHIAVE_PRINCIPALE` (o `LANGBRAIN_MASTER_KEY`), una chiave Fernet (`genera_chiave_principale()`);
  - `distruggi(tenant)` cancella la chiave dei dati: tutto ciò che il tenant aveva cifrato diventa illeggibile per sempre,
    anche nei backup (cancellazione crittografica, utile quando un cliente se ne va).

Rotazione della chiave principale: la variabile accetta più chiavi separate da virgola; si cifra con la prima e si decifra
con qualunque. Si aggiunge la nuova in testa, si riavvia, poi `ricifra_chiavi()` e infine si toglie la vecchia.

`CustodeChiavi` è l'interfaccia: oggi c'è `CustodeDiSistema` (chiave principale della piattaforma); una chiave del cliente
(il suo KMS, o una chiave caricata da lui) sarà un'altra implementazione con gli stessi tre metodi.

Con più processi ogni processo tiene le chiavi dei dati in memoria per `DURATA_CACHE_SECONDI`: dopo `distruggi` un altro
processo può ancora usarle per quel tempo.
"""

import os
import time
from typing import Callable

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import delete, select, update

from app.core import archivio
from app.core.tenant import valida_tenant
from app.db import schema
from app.db.database import DB_PATH

VARIABILI_CHIAVE_PRINCIPALE = ("LANGBRAIN_CHIAVE_PRINCIPALE", "LANGBRAIN_MASTER_KEY")
DURATA_CACHE_SECONDI = 60.0

chiavi = schema.tenant_keys


class ErroreChiavi(RuntimeError):
    """Chiave principale mancante o non valida, oppure contenuto che non si può decifrare (chiave distrutta o di un altro tenant)."""


def genera_chiave_principale() -> str:
    """Una nuova chiave principale da mettere in `LANGBRAIN_CHIAVE_PRINCIPALE`."""
    return Fernet.generate_key().decode()


def _chiave_principale_da_ambiente() -> str:
    valori = {nome: os.getenv(nome, "").strip() for nome in VARIABILI_CHIAVE_PRINCIPALE}
    presenti = [nome for nome, valore in valori.items() if valore]
    if len(presenti) > 1 and len({valori[n] for n in presenti}) > 1:
        raise ErroreChiavi(f"{' e '.join(presenti)} hanno valori diversi: usarne una sola.")
    if not presenti:
        raise ErroreChiavi(f"Manca la chiave principale: impostare {VARIABILI_CHIAVE_PRINCIPALE[0]} "
                           "(una chiave Fernet, per esempio da `python -c \"from app.core.custode_chiavi import "
                           "genera_chiave_principale as g; print(g())\"`).")
    return valori[presenti[0]]


class CustodeChiavi:
    """Interfaccia: cifra e decifra per conto di un tenant, e distrugge le sue chiavi."""

    async def cifra(self, tenant: str, dati: bytes) -> bytes:
        raise NotImplementedError

    async def decifra(self, tenant: str, dati: bytes) -> bytes:
        raise NotImplementedError

    async def distruggi(self, tenant: str) -> bool:
        raise NotImplementedError


class CustodeDiSistema(CustodeChiavi):
    """Chiave dei dati per tenant nel database, protetta dalla chiave principale della piattaforma."""

    def __init__(self, db_path: str | None = DB_PATH, chiave_principale: str | None = None,
                 orologio: Callable[[], float] = time.monotonic):
        self.db_path = db_path
        self._chiave_principale = chiave_principale
        self._orologio = orologio
        self._cache: dict[str, tuple[float, Fernet]] = {}

    def _principale(self) -> MultiFernet:
        grezza = self._chiave_principale or _chiave_principale_da_ambiente()
        try:
            return MultiFernet([Fernet(parte.strip().encode()) for parte in grezza.split(",") if parte.strip()])
        except (ValueError, TypeError) as errore:
            raise ErroreChiavi("La chiave principale non è una chiave Fernet valida (32 byte in base64 urlsafe).") from errore

    async def _chiave_dati(self, tenant: str, crea: bool) -> Fernet | None:
        tenant = valida_tenant(tenant)
        in_cache = self._cache.get(tenant)
        if in_cache is not None and self._orologio() - in_cache[0] < DURATA_CACHE_SECONDI:
            return in_cache[1]
        principale = self._principale()
        motore = archivio.motore(self.db_path)
        async with motore.connect() as db:
            avvolta = (await db.execute(select(chiavi.c.wrapped_key).where(chiavi.c.tenant_id == tenant))).scalar_one_or_none()
        if avvolta is None:
            if not crea:
                return None
            nuova = principale.encrypt(Fernet.generate_key())
            async with motore.begin() as db:   # due processi insieme: vince la prima, l'altra rilegge quella
                await db.execute(archivio.inserimento(motore, chiavi)
                                 .values(tenant_id=tenant, wrapped_key=nuova, created_at=schema.adesso_utc())
                                 .on_conflict_do_nothing(index_elements=[chiavi.c.tenant_id]))
                avvolta = (await db.execute(select(chiavi.c.wrapped_key).where(chiavi.c.tenant_id == tenant))).scalar_one()
        try:
            chiave = Fernet(principale.decrypt(bytes(avvolta)))
        except InvalidToken as errore:
            raise ErroreChiavi(f"La chiave dei dati del tenant '{tenant}' non si apre con la chiave principale attuale.") from errore
        self._cache[tenant] = (self._orologio(), chiave)
        return chiave

    async def cifra(self, tenant: str, dati: bytes) -> bytes:
        return (await self._chiave_dati(tenant, crea=True)).encrypt(dati)

    async def decifra(self, tenant: str, dati: bytes) -> bytes:
        chiave = await self._chiave_dati(tenant, crea=False)
        if chiave is None:
            raise ErroreChiavi(f"Il tenant '{tenant}' non ha una chiave dei dati (mai creata o distrutta): contenuto illeggibile.")
        try:
            return chiave.decrypt(dati)
        except InvalidToken as errore:
            raise ErroreChiavi(f"Contenuto non decifrabile con la chiave del tenant '{tenant}'.") from errore

    async def distruggi(self, tenant: str) -> bool:
        """Cancella la chiave dei dati del tenant: i suoi contenuti cifrati non si leggono più. Vero se c'era."""
        tenant = valida_tenant(tenant)
        self._cache.pop(tenant, None)
        async with archivio.motore(self.db_path).begin() as db:
            esito = await db.execute(delete(chiavi).where(chiavi.c.tenant_id == tenant))
        return bool(esito.rowcount)

    async def ricifra_chiavi(self) -> int:
        """Dopo una rotazione: ricifra ogni chiave dei dati con la prima chiave principale. Restituisce quante."""
        principale = self._principale()
        async with archivio.motore(self.db_path).begin() as db:
            righe = (await db.execute(select(chiavi.c.tenant_id, chiavi.c.wrapped_key))).all()
            for tenant, avvolta in righe:
                await db.execute(update(chiavi).where(chiavi.c.tenant_id == tenant)
                                 .values(wrapped_key=principale.rotate(bytes(avvolta))))
        self._cache.clear()
        return len(righe)
