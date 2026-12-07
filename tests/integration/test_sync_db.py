"""Test di sync_db.py contro un PostgreSQL reale (fixture conn in conftest.py)."""

from __future__ import annotations

import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

psycopg = pytest.importorskip("psycopg")

from app.repositories import list_status  # noqa: E402
from scripts.sync_db import TableResult, sync  # noqa: E402
from scripts.validate_data import Dataset, load_and_validate, load_dataset  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "minimal_valid"
SCHEMAS = ROOT / "data" / "_schemas"
TAX_RULES = "fiscal/tax_rules.yaml"
COUPONS = "coupons/IT/IT000TEST015.csv"


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    target = tmp_path / "data"
    shutil.copytree(FIXTURE, target)
    shutil.copytree(SCHEMAS, target / "_schemas")
    return target


def load(data_dir: Path) -> Dataset:
    dataset, issues = load_and_validate(data_dir)
    errors = [i for i in issues if i.level == "error"]
    assert errors == [], "\n".join(i.as_text() for i in errors)
    return dataset


def by_table(results: list[TableResult]) -> dict[str, TableResult]:
    return {r.table: r for r in results}


def edit(data_dir: Path, rel: str, old: str, new: str) -> None:
    path = data_dir / rel
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def rate_at(conn: Any, day: str) -> Decimal:
    row = conn.execute(
        "SELECT rate FROM tax_rules WHERE tax_type = 'CAPITAL_INCOME' "
        "AND regime_code = 'STANDARD' AND validity @> %s::date",
        (day,),
    ).fetchone()
    assert row is not None, f"nessuna aliquota valida il {day}"
    return Decimal(row["rate"])


# ---------------------------------------------------------------------------


def test_first_sync_inserts_everything_and_second_is_a_no_op(conn: Any, data_dir: Path) -> None:
    dataset = load(data_dir)
    first = by_table(sync(conn, dataset))
    assert first["instruments"].inserted == 2
    assert first["tax_rules"].inserted == 2
    assert first["coupon_schedules"].inserted == 5
    second = sync(conn, dataset)
    assert sum(r.changes for r in second) == 0
    assert by_table(second)["coupon_schedules"].unchanged == 5


def test_instrument_is_linked_to_issuer(conn: Any, data_dir: Path) -> None:
    sync(conn, load(data_dir))
    row = conn.execute(
        "SELECT i.issuer_code FROM instruments s JOIN issuers i USING (issuer_id) "
        "WHERE s.isin = 'IT000TEST015'"
    ).fetchone()
    assert row == {"issuer_code": "TEST_SOVEREIGN"}


def test_changed_value_is_updated(conn: Any, data_dir: Path) -> None:
    sync(conn, load(data_dir))
    edit(data_dir, TAX_RULES, 'rate: "0.26"', 'rate: "0.27"')
    result = by_table(sync(conn, load(data_dir)))
    assert result["tax_rules"].updated == 1
    assert result["tax_rules"].unchanged == 1
    assert rate_at(conn, "2015-01-01") == Decimal("0.27")


def test_removed_row_is_deleted(conn: Any, data_dir: Path) -> None:
    sync(conn, load(data_dir))
    path = data_dir / COUPONS
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")  # via il rimborso
    result = by_table(sync(conn, load(data_dir)))
    assert result["coupon_schedules"].deleted == 1
    assert result["coupon_schedules"].unchanged == 4


def test_new_scd2_version_and_time_travel(conn: Any, data_dir: Path) -> None:
    sync(conn, load(data_dir))
    # Nuova aliquota dal 2030: si chiude la versione aperta e se ne aggiunge una
    edit(data_dir, TAX_RULES, "valid_to: null", "valid_to: 2030-01-01")
    with (data_dir / TAX_RULES).open("a", encoding="utf-8") as f:
        f.write(
            "- tax_type: CAPITAL_INCOME\n  regime_code: STANDARD\n  taxpayer_type: ANY\n"
            '  rate: "0.30"\n  valid_from: 2030-01-01\n  valid_to: null\n'
            "  description: Aliquota di test\n  legal_ref: Norma di test\n"
            "  source_id: TEST_SOURCE\n"
        )
    result = by_table(sync(conn, load(data_dir)))
    assert (result["tax_rules"].inserted, result["tax_rules"].updated) == (1, 1)
    assert rate_at(conn, "2013-06-30") == Decimal("0.20")
    assert rate_at(conn, "2029-12-31") == Decimal("0.26")
    assert rate_at(conn, "2030-01-01") == Decimal("0.30")


def test_database_rejects_overlap_even_without_validator(conn: Any, data_dir: Path) -> None:
    """Difesa in profondità: se un dato sovrapposto sfuggisse al validatore, il DB lo blocca."""
    edit(data_dir, TAX_RULES, "valid_to: 2014-07-01", "valid_to: null")
    unvalidated = load_dataset(data_dir, [])
    with pytest.raises(psycopg.errors.ExclusionViolation):
        sync(conn, unvalidated)


@pytest.mark.parametrize(
    ("country", "day", "expected"),
    [
        ("DE", "2020-01-01", True),  # in lista
        ("FR", "2020-01-01", False),  # lista coperta, Stato assente: fuori lista
        ("DE", "1996-09-03", None),  # prima della copertura: non lo sappiamo
    ],
)
def test_list_status_distinguishes_unknown_from_excluded(
    conn: Any, data_dir: Path, country: str, day: str, expected: bool | None
) -> None:
    sync(conn, load(data_dir))
    assert list_status(conn, country, "IT_WHITE_LIST", date.fromisoformat(day)) is expected


def test_list_without_coverage_is_unknown(conn: Any, data_dir: Path) -> None:
    (data_dir / "fiscal/list_coverage.yaml").write_text("[]\n", encoding="utf-8")
    sync(conn, load(data_dir))
    assert list_status(conn, "DE", "IT_WHITE_LIST", date(2020, 1, 1)) is True
    assert list_status(conn, "FR", "IT_WHITE_LIST", date(2020, 1, 1)) is None


FX_USD = "fx/ECB_REFERENCE/USD.csv"


def test_fx_rates_bulk_sync_counts_and_idempotency(conn: Any, data_dir: Path) -> None:
    first = by_table(sync(conn, load(data_dir)))["fx_rates"]
    assert (first.inserted, first.updated, first.deleted) == (3, 0, 0)
    assert by_table(sync(conn, load(data_dir)))["fx_rates"].unchanged == 3

    edit(data_dir, FX_USD, "1.1721", "1.1722")
    path = data_dir / FX_USD
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")  # via l'ultimo giorno
    result = by_table(sync(conn, load(data_dir)))["fx_rates"]
    assert (result.inserted, result.updated, result.deleted, result.unchanged) == (0, 1, 1, 1)
    row = conn.execute(
        "SELECT units_per_eur FROM fx_rates WHERE currency = 'USD' AND rate_date = '2026-01-02'"
    ).fetchone()
    assert row["units_per_eur"] == Decimal("1.1722")


def test_fx_rate_needs_a_known_source_in_the_database(conn: Any, data_dir: Path) -> None:
    edit(data_dir, FX_USD, "1.1721,TEST_SOURCE", "1.1721,NOWHERE")
    unvalidated = load_dataset(data_dir, [])
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        sync(conn, unvalidated)
