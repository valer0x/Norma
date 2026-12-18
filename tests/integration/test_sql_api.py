"""L'API dentro il database (supabase/migrations/*_public_api.sql), chiamata in SQL.

Sono le stesse funzioni che Supabase pubblica come GET /rest/v1/rpc/<funzione>.
Il dataset reale di data/ si carica una volta per modulo, in una transazione annullata
alla fine: come gli altri test di integrazione, mai contro Supabase.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from scripts.sync_db import sync
from scripts.validate_data import load_and_validate

psycopg = pytest.importorskip("psycopg")

DSN = os.environ.get("NORMA_TEST_DSN")
BTP = "IT0005671273"  # BTP 2,85% 01/02/2031
CCTEU = "IT0005652828"
BUND = "DE000BU2Z031"
D = Decimal


DATA = Path(__file__).resolve().parents[2] / "data"


@pytest.fixture(scope="module")
def db() -> Iterator[Any]:
    if not DSN:
        pytest.skip("NORMA_TEST_DSN non impostata")
    from psycopg.rows import dict_row

    connection = psycopg.connect(DSN, row_factory=dict_row)
    try:
        connection.execute(
            "TRUNCATE sources, countries, reference_series, issuers, instruments, "
            "list_coverage, countries_whitelist, tax_rules, instrument_fiscal_attributes, "
            "dividend_withholding, coupon_schedules, fx_rates CASCADE"
        )
        dataset, issues = load_and_validate(DATA)
        assert not [i for i in issues if i.level == "error"]
        sync(connection, dataset)
        yield connection
    finally:
        connection.rollback()
        connection.close()


def call(db: Any, sql: str, *params: object) -> Any:
    """Una funzione che restituisce jsonb: il risultato come lo vede un client HTTP."""
    row = db.execute(f"SELECT {sql}::text AS body", params).fetchone()
    return json.loads(row["body"], parse_float=Decimal)


def problem(db: Any, sql: str, *params: object) -> tuple[int, dict[str, Any]]:
    """Errore applicativo: lo stato HTTP e il corpo che PostgREST restituirebbe."""
    with pytest.raises(psycopg.Error) as info, db.transaction():  # savepoint
        db.execute(f"SELECT {sql}", params)
    diag = info.value.diag
    assert diag.sqlstate == "PGRST"
    status = json.loads(diag.message_detail)["status"]
    return status, json.loads(diag.message_primary)


def rows(db: Any, sql: str, *params: object) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = db.execute(f"SELECT * FROM {sql}", params).fetchall()
    return result


# --- rpc/instrument -------------------------------------------------------------


def test_italian_btp_at_a_date(db: Any) -> None:
    body = call(db, "instrument(%s, %s)", BTP, date(2026, 6, 15))
    assert body["issuer"]["code"] == "IT_REPUBBLICA"
    assert body["outstanding"] is True
    assert body["tax"]["regime"] == "REDUCED_GOVT"
    assert body["tax"]["capital_income"]["rate"] == D("0.125")
    assert body["tax"]["capital_gain"]["rate"] == D("0.125")
    assert body["current_coupon"] == {
        "accrual_start": "2026-02-01",
        "accrual_end": "2026-08-01",
        "payment_date": "2026-08-01",
        "annual_rate": D("0.0285"),
        "gross_amount_per_100": D("1.425"),
        "status": "PAID",
    }


def test_short_first_coupon(db: Any) -> None:
    body = call(db, "instrument(%s, %s)", BTP, date(2025, 12, 1))
    assert body["current_coupon"]["gross_amount_per_100"] == D("0.952582")


def test_before_issue_the_bond_is_not_outstanding(db: Any) -> None:
    body = call(db, "instrument(%s, %s)", BTP, date(2013, 6, 30))
    assert body["outstanding"] is False
    assert body["current_coupon"] is None
    assert body["tax"]["capital_income"]["rate"] == D("0.125")


def test_before_2012_rates_are_not_covered(db: Any) -> None:
    body = call(db, "instrument(%s, %s)", BTP, date(2011, 6, 30))
    assert body["tax"]["regime"] == "REDUCED_GOVT"
    assert body["tax"]["capital_income"] is None
    assert "nessuna aliquota registrata" in body["tax"]["note"]


def test_lowercase_isin_and_default_date(db: Any) -> None:
    body = call(db, "instrument(%s)", f" {BTP.lower()} ")
    assert body["isin"] == BTP
    assert (
        body["as_of"]
        == db.execute("SELECT (now() AT TIME ZONE 'Europe/Rome')::date::text AS d").fetchone()["d"]
    )


def test_white_list_government_bond_is_reduced(db: Any) -> None:
    body = call(db, "instrument(%s, %s)", BUND, date(2026, 6, 15))
    assert body["issuer"] == {
        "code": "DE_BUND",
        "name": "Bundesrepublik Deutschland (Finanzagentur)",
        "type": "SOVEREIGN",
        "country": "DE",
    }
    assert body["tax"]["regime"] == "REDUCED_GOVT"
    assert "White List" in body["tax"]["reason"]
    assert body["tax"]["capital_income"]["rate"] == D("0.125")


def test_spanish_bond_is_reduced(db: Any) -> None:
    assert (
        call(db, "instrument(%s, %s)", "ES0000012P33", date(2026, 1, 15))["tax"]["regime"]
        == "REDUCED_GOVT"
    )


def test_before_the_white_list_existed_the_answer_is_unknown(db: Any) -> None:
    body = call(db, "instrument(%s, %s)", BUND, date(1996, 9, 18))
    assert body["tax"]["regime"] is None
    assert "non ancora ricostruita" in body["tax"]["reason"]


def test_invalid_isin_is_422(db: Any) -> None:
    status, body = problem(db, "instrument(%s)", "IT0005671274")  # cifra di controllo errata
    assert status == 422
    assert body["code"] == "invalid-isin"


def test_unknown_isin_is_404(db: Any) -> None:
    status, body = problem(db, "instrument(%s)", "US0378331005")
    assert status == 404
    assert body == {
        "code": "instrument-not-found",
        "message": "Strumento non trovato",
        "details": "US0378331005 non è nel dataset",
        "hint": None,
    }


# --- rpc/cash_flows e rpc/tax_rules_at ------------------------------------------


def test_cash_flows(db: Any) -> None:
    flows = rows(db, "cash_flows(%s)", CCTEU)
    assert [f["gross_amount_per_100"] for f in flows] == [D("1.674"), D("1.594"), D("1.773")]


def test_cash_flows_of_unknown_isin_is_404(db: Any) -> None:
    assert problem(db, "cash_flows(%s)", "US0378331005")[0] == 404


@pytest.mark.parametrize(
    ("day", "rate"),
    [
        (date(2013, 6, 30), "0.2"),
        (date(2014, 6, 30), "0.2"),
        (date(2014, 7, 1), "0.26"),
        (date(2026, 1, 1), "0.26"),
    ],
)
def test_tax_rules_time_travel(db: Any, day: date, rate: str) -> None:
    rules = rows(db, "tax_rules_at(%s) WHERE tax_type = 'CAPITAL_INCOME'", day)
    assert [r["rate"] for r in rules if r["regime_code"] == "STANDARD"] == [D(rate)]


def test_stamp_duty_cap_by_taxpayer_type(db: Any) -> None:
    rules = rows(db, "tax_rules_at(%s) WHERE tax_type = 'STAMP_DUTY'", date(2013, 6, 30))
    assert {r["taxpayer_type"]: r["max_amount"] for r in rules} == {
        "NATURAL_PERSON": None,
        "LEGAL_ENTITY": D("4500"),
    }


# --- rpc/fx_rate ----------------------------------------------------------------


def test_fx_rate_on_a_business_day(db: Any) -> None:
    body = call(db, "fx_rate(%s, %s)", "USD", date(2025, 12, 31))
    assert body["rate_date"] == "2025-12-31"
    assert body["units_per_eur"] == D("1.175")
    assert body["source_url"].startswith("https://www.ecb.europa.eu/")


@pytest.mark.parametrize(
    ("day", "rate_date"),
    [
        (date(2026, 1, 3), "2026-01-02"),  # sabato: vale il venerdì
        (date(2025, 4, 21), "2025-04-17"),  # Lunedì dell'Angelo: vale il giovedì prima di Pasqua
    ],
)
def test_fx_rate_on_closing_days_uses_last_publication(db: Any, day: date, rate_date: str) -> None:
    assert call(db, "fx_rate(%s, %s)", "usd", day)["rate_date"] == rate_date


def test_monthly_average(db: Any) -> None:
    body = call(db, "fx_rate(%s, %s, %s)", "USD", date(2025, 12, 31), "BDI_MONTHLY_AVG")
    assert (body["rate_date"], body["units_per_eur"]) == ("2025-12-01", D("1.1709"))


@pytest.mark.parametrize(
    ("args", "status", "code"),
    [
        (("USD", date(2011, 12, 31)), 404, "fx-rate-not-found"),  # prima della copertura
        (("XAU", date(2025, 12, 31)), 404, "fx-rate-not-found"),  # valuta non coperta
        (("EUR", date(2025, 12, 31)), 422, "invalid-currency"),
        (("USD", date(2100, 1, 1)), 422, "date-in-future"),
    ],
)
def test_fx_rate_errors(db: Any, args: tuple[object, ...], status: int, code: str) -> None:
    got_status, body = problem(db, "fx_rate(%s, %s)", *args)
    assert (got_status, body["code"]) == (status, code)


# --- rpc/ivafe ------------------------------------------------------------------


def ivafe(db: Any, **params: object) -> dict[str, Any]:
    named = ", ".join(f"{k} => %({k})s" for k in params)
    row = db.execute(f"SELECT ivafe({named})::text AS body", params).fetchone()
    body: dict[str, Any] = json.loads(row["body"], parse_float=Decimal)
    return body


def test_ivafe_full_year_in_dollars(db: Any) -> None:
    # 11.709 USD al 31/12/2025, media di dicembre 2025 = 1,1709 -> 10.000 euro al 2 per mille
    body = ivafe(db, value=D("11709"), currency="USD", country="US", year=2025)
    assert body["fx"]["month"] == "2025-12-01"
    assert body["fx"]["units_per_eur"] == D("1.1709")
    assert body["value_eur"] == D("10000.00")
    assert body["privileged_tax_state"] is False
    assert body["rate"]["rate"] == D("0.002")
    assert (body["tax"], body["tax_rounded"]) == (D("20.00"), 20)


def test_ivafe_privileged_state_from_2024(db: Any) -> None:
    body = ivafe(db, value=D("10000"), country="PA", year=2025)
    assert body["privileged_tax_state"] is True
    assert body["rate"]["rate"] == D("0.004")
    assert body["tax"] == D("40.00")
    # Prima del 2024 il 4 per mille non esisteva: aliquota ordinaria
    assert ivafe(db, value=D("10000"), country="PA", year=2023)["tax"] == D("20.00")


def test_ivafe_switzerland_left_the_list_in_2024(db: Any) -> None:
    body = ivafe(db, value=D("10000"), currency="CHF", country="CH", year=2024)
    assert body["privileged_tax_state"] is False
    assert body["rate"]["rate"] == D("0.002")


def test_ivafe_sale_during_the_year_uses_the_sale_month(db: Any) -> None:
    body = ivafe(
        db, value=D("11516"), currency="USD", country="US", year=2025, held_to=date(2025, 6, 30)
    )
    assert body["fx"]["month"] == "2025-06-01"
    assert body["value_eur"] == D("10000.00")
    assert body["days"] == 181
    assert body["tax"] == D("9.92")  # 10.000 x 181/365 x 2 per mille


def test_ivafe_leap_year_full_holding_is_100_percent(db: Any) -> None:
    body = ivafe(db, value=D("10000"), country="PA", year=2024)
    assert (body["days"], body["year_days"]) == (366, 366)
    assert body["tax"] == D("40.00")


def test_ivafe_days_and_share_pro_rata(db: Any) -> None:
    body = ivafe(
        db, value=D("10000"), country="US", year=2025, share=D("0.5"), held_to=date(2025, 7, 1)
    )
    assert body["tax"] == D("4.99")


def test_ivafe_rounding_to_euro_half_up(db: Any) -> None:
    body = ivafe(db, value=D("1250"), country="US", year=2025)
    assert (body["tax"], body["tax_rounded"]) == (D("2.50"), 3)


def test_ivafe_explicit_fx_month(db: Any) -> None:
    body = ivafe(db, value=D("11709"), currency="USD", country="US", year=2025, fx_month=6)
    assert body["fx"]["month"] == "2025-06-01"


@pytest.mark.parametrize(
    ("params", "status", "code"),
    [
        ({"value": D(1), "country": "US", "year": 2012}, 422, "invalid-holding-period"),
        (
            {"value": D(1), "country": "US", "year": 2025, "held_from": date(2024, 12, 1)},
            422,
            "invalid-holding-period",
        ),
        (
            {
                "value": D(1),
                "country": "US",
                "year": 2025,
                "held_from": date(2025, 7, 1),
                "held_to": date(2025, 6, 1),
            },
            422,
            "invalid-holding-period",
        ),
        (
            {"value": D(1), "country": "US", "year": 2025, "share": D("1.5")},
            422,
            "invalid-parameter",
        ),
        ({"value": D(-1), "country": "US", "year": 2025}, 422, "invalid-parameter"),
        ({"value": D(1), "country": "USA", "year": 2025}, 422, "invalid-country"),
        ({"value": D(1), "country": "CW", "year": 2025}, 422, "privileged-status-unknown"),
        ({"value": D(1), "country": "US", "year": 2100}, 422, "date-in-future"),
        (
            {"value": D(1), "country": "US", "year": 2025, "currency": "XAU"},
            404,
            "fx-rate-not-found",
        ),
    ],
)
def test_ivafe_errors(db: Any, params: dict[str, object], status: int, code: str) -> None:
    named = ", ".join(f"{k} => %({k})s" for k in params)
    with pytest.raises(psycopg.Error) as info, db.transaction():
        db.execute(f"SELECT ivafe({named})", params)
    diag = info.value.diag
    assert diag.sqlstate == "PGRST"
    assert json.loads(diag.message_detail)["status"] == status
    assert json.loads(diag.message_primary)["code"] == code


# --- regime fiscale (stessa tabella di tests/unit/test_tax_engine.py) -----------


@pytest.mark.parametrize(
    ("instrument_class", "issuer_type", "country", "whitelisted", "on", "intl_org", "regime"),
    [
        ("BOND", "SOVEREIGN", "IT", False, date(2025, 1, 1), False, "REDUCED_GOVT"),
        ("BOND", "SOVEREIGN", "IT", None, date(2025, 1, 1), False, "REDUCED_GOVT"),
        ("BOND", "SOVEREIGN", "DE", True, date(2025, 1, 1), False, "REDUCED_GOVT"),
        ("BOND", "SOVEREIGN", "XX", False, date(2025, 1, 1), False, "STANDARD"),
        ("BOND", "SOVEREIGN", "DE", None, date(2020, 1, 1), False, None),
        ("BOND", "SUB_SOVEREIGN", "DE", True, date(2014, 6, 30), False, "STANDARD"),
        ("BOND", "SUB_SOVEREIGN", "DE", True, date(2014, 7, 1), False, "REDUCED_GOVT"),
        ("BOND", "SUB_SOVEREIGN", "DE", None, date(2020, 1, 1), False, None),
        ("BOND", "SUB_SOVEREIGN", "XX", False, date(2020, 1, 1), False, "STANDARD"),
        ("BOND", "SUB_SOVEREIGN", "IT", True, date(2025, 1, 1), False, None),
        ("BOND", "CORPORATE", "IT", False, date(2025, 1, 1), False, "STANDARD"),
        ("BOND", "FINANCIAL", "IT", False, date(2025, 1, 1), False, "STANDARD"),
        ("BOND", "SUPRANATIONAL", None, True, date(2025, 1, 1), False, None),
        ("BOND", "SUPRANATIONAL", None, None, date(2027, 1, 1), True, "REDUCED_GOVT"),
        ("BOND", "AGENCY", "IT", True, date(2025, 1, 1), False, None),
        ("ETF", "FUND_MANAGER", "IE", True, date(2025, 1, 1), False, None),
        ("ETC", "ETP_VEHICLE", "IE", True, date(2025, 1, 1), False, None),
    ],
)
def test_classification_matches_python(
    db: Any,
    instrument_class: str,
    issuer_type: str,
    country: str | None,
    whitelisted: bool | None,
    on: date,
    intl_org: bool,
    regime: str | None,
) -> None:
    from app.domain.tax_engine import classify_capital_income

    sql = db.execute(
        "SELECT * FROM norma_private.classify_capital_income(%s, %s, %s, %s, %s, %s)",
        (instrument_class, issuer_type, country, whitelisted, on, intl_org),
    ).fetchone()
    py = classify_capital_income(
        instrument_class=instrument_class,
        issuer_type=issuer_type,
        issuer_country=country,
        issuer_whitelisted=whitelisted,
        on=on,
        issuer_intl_org_ratified_it=intl_org,
    )
    assert (sql["regime"], sql["reason"]) == (regime, py.reason)
    assert py.regime == regime
