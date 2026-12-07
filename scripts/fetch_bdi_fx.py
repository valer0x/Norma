"""Scarica le medie mensili dei cambi della Banca d'Italia in data/fx/BDI_MONTHLY_AVG/.

Sono i cambi che l'Agenzia delle Entrate riprende ogni mese nel provvedimento
"Accertamento delle medie dei cambi delle valute estere" e che le istruzioni del
quadro RW prescrivono per convertire in euro i valori ai fini IVAFE (dal periodo
d'imposta 2013; prima si usava la media annuale).

Fonte: API pubblica del portale tassi di cambio della Banca d'Italia, una richiesta
per mese. Ogni riga ha rate_date = primo giorno del mese. Si scaricano solo i mesi
che mancano; un valore già salvato che cambiasse ferma tutto (salvo --force).

Uso:
    python scripts/fetch_bdi_fx.py [--force]
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # esecuzione diretta: python scripts/fetch_bdi_fx.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.fetch_ecb_fx import CURRENCIES, FetchError, Series, read_existing, update

API = "https://tassidicambio.bancaditalia.it/terzevalute-wf-web/rest/v1.0/monthlyAverageRates"
SOURCE_ID = "BDI_CAMBI_MEDI_MENSILI"
RATE_TYPE = "BDI_MONTHLY_AVG"
FIRST_MONTH = date(2013, 1, 1)  # cambio medio mensile per il quadro RW dal periodo d'imposta 2013


def months(start: date, end: date) -> list[date]:
    """Primi giorni dei mesi da start a end compresi."""
    out, current = [], start.replace(day=1)
    while current <= end:
        out.append(current)
        current = date(current.year + current.month // 12, current.month % 12 + 1, 1)
    return out


def last_complete_month(today: date) -> date:
    first_of_this_month = today.replace(day=1)
    return months(date(first_of_this_month.year - 1, 1, 1), first_of_this_month)[-2]


def fetch_month(month: date) -> dict[str, Any]:
    query = urllib.parse.urlencode(
        {"month": month.month, "year": month.year, "currencyIsoCode": "EUR", "lang": "en"}
    )
    request = urllib.request.Request(
        f"{API}?{query}",
        headers={"User-Agent": "norma-data-fetcher", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        payload: dict[str, Any] = json.load(response)
    return payload


def parse_month(month: date, payload: dict[str, Any]) -> dict[str, str]:
    """Dalla risposta dell'API: valuta -> media mensile (unità per 1 euro), come pubblicata."""
    out: dict[str, str] = {}
    for rate in payload.get("rates") or []:
        code = rate.get("isoCode")
        if code not in CURRENCIES:
            continue
        if (rate.get("year"), rate.get("month")) != (month.year, month.month):
            raise FetchError(f"{code}: la fonte ha risposto per un altro mese ({rate})")
        if rate.get("exchangeConventionCode") != "C":
            raise FetchError(f"{code} {month:%Y-%m}: quotazione non 'unità per 1 euro' ({rate})")
        value = str(rate.get("avgRate", "")).strip()
        try:
            ok = Decimal(value) > 0
        except InvalidOperation:
            ok = False
        if not ok:
            raise FetchError(f"{code} {month:%Y-%m}: valore non valido {value!r}")
        out[code] = value
    return out


def collect(data_dir: Path, today: date, pause: float = 0.2) -> dict[str, Series]:
    """Scarica i mesi completi che mancano in almeno una valuta."""
    target = data_dir / "fx" / RATE_TYPE
    saved = {c: read_existing(target / f"{c}.csv") for c in CURRENCIES}
    history: dict[str, Series] = {c: {} for c in CURRENCIES}
    for month in months(FIRST_MONTH, last_complete_month(today)):
        key = month.isoformat()
        if all(key in saved[c] for c in CURRENCIES):
            continue
        values = parse_month(month, fetch_month(month))
        if not values:
            print(f"{month:%Y-%m}: non ancora pubblicato, mi fermo qui")
            break
        missing = [c for c in CURRENCIES if c not in values]
        if missing:
            raise FetchError(f"{month:%Y-%m}: valute assenti dalla fonte: {missing}")
        for code, value in values.items():
            history[code][key] = value
        time.sleep(pause)
    return history


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Aggiorna le medie mensili dei cambi BdI.")
    parser.add_argument(
        "--data-dir", type=Path, default=Path(__file__).resolve().parent.parent / "data"
    )
    parser.add_argument(
        "--force", action="store_true", help="scrive anche se dati già salvati cambierebbero"
    )
    args = parser.parse_args(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        history = collect(args.data_dir, date.today())
        added = update(
            args.data_dir,
            history,
            force=args.force,
            rate_type=RATE_TYPE,
            source_id=SOURCE_ID,
            keep_existing=True,
        )
    except (FetchError, OSError, ValueError) as exc:
        print(f"Aggiornamento annullato, nessun file modificato: {exc}")
        return 1
    for currency, count in added.items():
        print(f"{currency}: {count} mesi nuovi")
    return 0


if __name__ == "__main__":
    sys.exit(main())
