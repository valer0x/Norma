"""Scarica i cambi di riferimento BCE e li scrive in data/fx/ECB_REFERENCE/<VALUTA>.csv.

Fonte: il file storico ufficiale della BCE (tutte le valute dal 4/1/1999, un giorno
per riga, "N/A" dove una valuta non era quotata):
    https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip

I valori restano le stringhe pubblicate dalla BCE: non passano mai da un float.
Lo script riscrive per intero i file delle valute configurate ed è idempotente:
rilanciato senza novità non cambia nulla. Per prudenza si ferma se un giorno già
presente sparisce o cambia valore (i cambi BCE pubblicati non si correggono).

Uso:
    python scripts/fetch_ecb_fx.py [--zip FILE] [--force]
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
import urllib.request
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

ECB_HIST_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"
SOURCE_ID = "ECB_EXR"
RATE_TYPE = "ECB_REFERENCE"
START = date(2012, 1, 1)  # inizio del regime fiscale coperto dal dataset

# Valute più frequenti nei portafogli degli investitori italiani. Aggiungerne una qui
# basta: al prossimo lancio nasce il suo file.
CURRENCIES = (
    "USD", "GBP", "CHF", "JPY", "CAD", "AUD", "SEK", "NOK", "DKK", "CNY", "HKD", "SGD",
)  # fmt: skip

HEADER = ("rate_date", "units_per_eur", "source_id")

Series = dict[str, str]  # data ISO -> valore come pubblicato


class FetchError(Exception):
    pass


def download(url: str = ECB_HIST_URL) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "norma-data-fetcher"})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload: bytes = response.read()
    return payload


def parse_history(zip_bytes: bytes) -> dict[str, Series]:
    """Dal file storico BCE: valuta -> {data: valore}, solo valori presenti e dal START."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        names = archive.namelist()
        if len(names) != 1:
            raise FetchError(f"atteso un solo file nell'archivio, trovati {names}")
        text = archive.read(names[0]).decode("utf-8")

    series: dict[str, Series] = {}
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        day = date.fromisoformat(row["Date"].strip())
        if day < START:
            continue
        for currency, raw in row.items():
            if currency in (None, "", "Date"):
                continue
            value = (raw or "").strip()
            if value in ("", "N/A"):
                continue
            try:
                ok = Decimal(value) > 0
            except InvalidOperation:
                ok = False
            if not ok:
                raise FetchError(f"{currency} {day}: valore non valido {value!r}")
            series.setdefault(currency.strip(), {})[day.isoformat()] = value
    return series


def read_existing(path: Path) -> Series:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        return {row["rate_date"]: row["units_per_eur"] for row in csv.DictReader(f)}


def render(points: Series, source_id: str = SOURCE_ID) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(HEADER)
    for day in sorted(points):
        writer.writerow((day, points[day], source_id))
    return buffer.getvalue()


def conflicts(old: Series, new: Series) -> list[str]:
    """Giorni già scritti che sparirebbero o cambierebbero valore."""
    problems = []
    for day, value in sorted(old.items()):
        if day not in new:
            problems.append(f"{day}: scomparso dalla fonte")
        elif Decimal(new[day]) != Decimal(value):
            problems.append(f"{day}: {value} -> {new[day]}")
    return problems


def update(
    data_dir: Path,
    history: dict[str, Series],
    *,
    force: bool = False,
    rate_type: str = RATE_TYPE,
    source_id: str = SOURCE_ID,
    currencies: tuple[str, ...] = CURRENCIES,
    keep_existing: bool = False,
) -> dict[str, int]:
    """Scrive i file delle valute configurate; restituisce i punti aggiunti per valuta.

    keep_existing: la fonte ha mandato solo i punti nuovi; quelli già salvati restano.
    """
    target = data_dir / "fx" / rate_type
    target.mkdir(parents=True, exist_ok=True)
    missing = [c for c in currencies if c not in history]
    if missing:
        raise FetchError(f"valute assenti dalla fonte: {missing}")

    # Prima si controlla tutto, poi si scrive: o tutte le valute o nessuna.
    planned: dict[Path, tuple[str, int]] = {}
    for currency in currencies:
        path = target / f"{currency}.csv"
        old = read_existing(path)
        new = {**old, **history[currency]} if keep_existing else history[currency]
        problems = conflicts(old, new)
        if problems and not force:
            shown = "; ".join(problems[:5])
            raise FetchError(f"{currency}: {len(problems)} differenze con i dati salvati ({shown})")
        planned[path] = (render(new, source_id), len(new.keys() - old.keys()))

    added: dict[str, int] = {}
    for path, (content, new_days) in planned.items():
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            path.write_text(content, encoding="utf-8", newline="")
        added[path.stem] = new_days
    return added


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Aggiorna i cambi di riferimento BCE in data/.")
    parser.add_argument(
        "--data-dir", type=Path, default=Path(__file__).resolve().parent.parent / "data"
    )
    parser.add_argument("--zip", type=Path, help="usa un eurofxref-hist.zip già scaricato")
    parser.add_argument(
        "--force", action="store_true", help="scrive anche se dati già salvati cambierebbero"
    )
    args = parser.parse_args(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        payload = args.zip.read_bytes() if args.zip else download()
        added = update(args.data_dir, parse_history(payload), force=args.force)
    except (FetchError, OSError, zipfile.BadZipFile) as exc:
        print(f"Aggiornamento annullato, nessun file modificato: {exc}")
        return 1
    for currency, days in added.items():
        print(f"{currency}: {days} giorni nuovi")
    return 0


if __name__ == "__main__":
    sys.exit(main())
