"""
Azzera un database di LangBrain e vi crea uno scenario di dati riproducibile (vedi app/db/scenario.py).

Uso:
    python examples/crea_scenario.py [--schema NOME | --db URL] [--scenario base|vuoto|conflitto_porta|finestra_aperta]
                                     [--modello AGENTE=PROVIDER[:MODELLO]]... [--si]

Senza --db usa il database di LANGBRAIN_DB_URL (dal .env); con --schema lavora in uno schema dedicato di quel database,
senza toccare i dati veri. Non fa copie di sicurezza: su Postgres il backup si fa con `pg_dump` prima di lanciarlo.
Senza --si chiede conferma.

Esempi:
    python examples/crea_scenario.py --scenario base --si
    python examples/crea_scenario.py --scenario conflitto_porta --modello Brain=mistral --modello organ_security=mistral:ministral-8b-latest --si
"""

import argparse
import asyncio
import sys
from pathlib import Path

RADICE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RADICE))

# Il .env va caricato prima di importare i moduli dell'applicazione, che leggono le variabili all'importazione.
from dotenv import load_dotenv

load_dotenv(RADICE / ".env")

from app.core import archivio  # noqa: E402
from app.db.scenario import SCENARI, crea_scenario  # noqa: E402


def leggi_modelli(voci: list[str]) -> dict[str, tuple[str, str | None]]:
    modelli = {}
    for voce in voci:
        agente, _, resto = voce.partition("=")
        provider, _, modello = resto.partition(":")
        if not agente or not provider:
            raise SystemExit(f"--modello '{voce}' non valido: usa AGENTE=PROVIDER[:MODELLO]")
        modelli[agente] = (provider, modello or None)
    return modelli


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=None, help="URL postgresql:// del database da azzerare (default: LANGBRAIN_DB_URL)")
    parser.add_argument("--schema", default=None, help="schema dedicato (es. prova): i dati veri non vengono toccati")
    parser.add_argument("--scenario", default="base", choices=SCENARI)
    parser.add_argument("--modello", action="append", default=[], metavar="AGENTE=PROVIDER[:MODELLO]")
    parser.add_argument("--si", action="store_true", help="non chiedere conferma")
    argomenti = parser.parse_args()

    modelli = leggi_modelli(argomenti.modello)
    try:
        url = archivio.url_con_schema(argomenti.schema, argomenti.db) if argomenti.schema else (argomenti.db or archivio.url_configurato())
        mostrato = archivio.url_mascherato(url)
    except (ValueError, archivio.ErroreConfigurazioneDb) as errore:
        raise SystemExit(str(errore))
    print(f"Database: {mostrato}\nScenario: {argomenti.scenario}  (TUTTI i dati esistenti verranno cancellati; backup: pg_dump)")
    if not argomenti.si and input("Procedere? [s/N] ").strip().lower() not in ("s", "si", "sì", "y", "yes"):
        raise SystemExit("Annullato.")

    riepilogo = asyncio.run(crea_scenario(url, argomenti.scenario, modelli))
    print(f"Fatto: {len(riepilogo['agenti'])} agenti, {riepilogo['eventi']} eventi.")
    if riepilogo["modelli"]:
        print("Modelli per agente:", riepilogo["modelli"])


if __name__ == "__main__":
    main()
