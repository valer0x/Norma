"""fetch_ecb_fx.py su un archivio sintetico nel formato del file storico BCE."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from scripts import fetch_ecb_fx as fx
from scripts.fetch_ecb_fx import FetchError, parse_history, update

# Stesso formato di eurofxref-hist.csv: date decrescenti, virgola finale, "N/A".
HEADER = "Date," + ",".join(fx.CURRENCIES) + ","


def make_zip(rows: list[str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("eurofxref-hist.csv", "\n".join([HEADER, *rows]) + "\n")
    return buffer.getvalue()


def row(day: str, usd: str = "1.1750", others: str = "2") -> str:
    return ",".join([day, usd, *[others] * (len(fx.CURRENCIES) - 1)]) + ","


def test_values_stay_as_published_strings() -> None:
    history = parse_history(make_zip([row("2025-12-31", usd="1.1750")]))
    assert history["USD"] == {"2025-12-31": "1.1750"}  # lo zero finale resta: niente float


def test_skips_not_available_and_days_before_start() -> None:
    history = parse_history(
        make_zip([row("2026-01-02", usd="N/A"), row("2025-12-31"), row("2011-12-30")])
    )
    assert history["USD"] == {"2025-12-31": "1.1750"}
    assert sorted(history["GBP"]) == ["2025-12-31", "2026-01-02"]


def test_rejects_invalid_values() -> None:
    with pytest.raises(FetchError, match="valore non valido"):
        parse_history(make_zip([row("2025-12-31", usd="-1")]))


def test_writes_sorted_files_and_is_idempotent(tmp_path: Path) -> None:
    history = parse_history(make_zip([row("2026-01-02", usd="1.1721"), row("2025-12-31")]))
    added = update(tmp_path, history)
    assert added["USD"] == 2
    usd = tmp_path / "fx" / "ECB_REFERENCE" / "USD.csv"
    assert usd.read_text(encoding="utf-8") == (
        "rate_date,units_per_eur,source_id\n2025-12-31,1.1750,ECB_EXR\n2026-01-02,1.1721,ECB_EXR\n"
    )
    before = usd.stat().st_mtime_ns
    assert update(tmp_path, history)["USD"] == 0
    assert usd.stat().st_mtime_ns == before  # nessuna riscrittura senza novità


def test_refuses_to_change_published_values(tmp_path: Path) -> None:
    update(tmp_path, parse_history(make_zip([row("2025-12-31", usd="1.1750")])))
    changed = parse_history(make_zip([row("2025-12-31", usd="1.2000")]))
    with pytest.raises(FetchError, match=r"1\.1750 -> 1\.2000"):
        update(tmp_path, changed)
    usd = tmp_path / "fx" / "ECB_REFERENCE" / "USD.csv"
    assert "1.1750" in usd.read_text(encoding="utf-8")  # niente scritto
    update(tmp_path, changed, force=True)
    assert "1.2000" in usd.read_text(encoding="utf-8")


def test_trailing_zeros_are_not_a_change(tmp_path: Path) -> None:
    update(tmp_path, parse_history(make_zip([row("2025-04-17", usd="1.1360")])))
    update(tmp_path, parse_history(make_zip([row("2025-04-17", usd="1.136")])))


def test_missing_currency_is_an_error(tmp_path: Path) -> None:
    history = parse_history(make_zip([row("2025-12-31")]))
    del history["USD"]
    with pytest.raises(FetchError, match="assenti"):
        update(tmp_path, history)
