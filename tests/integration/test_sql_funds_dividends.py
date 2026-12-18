"""rpc/fund_income, rpc/foreign_dividend e ETF in rpc/instrument, chiamati in SQL.

Stesso schema di test_sql_api.py: dataset reale caricato in una transazione annullata,
mai contro Supabase. I risultati devono coincidere con app/domain (funds.py,
dividends.py, tax_engine.py).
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

from app.domain.dividends import foreign_dividend
from app.domain.funds import fund_income
from app.domain.tax_engine import classify_capital_income
from scripts.sync_db import sync
from scripts.validate_data import load_and_validate

psycopg = pytest.importorskip("psycopg")

DSN = os.environ.get("NORMA_TEST_DSN")
DATA = Path(__file__).resolve().parents[2] / "data"
SWDA = "IE00B4L5Y983"  # iShares Core MSCI World, UCITS irlandese
VWCE = "IE00BK5BQT80"  # Vanguard FTSE All-World: quota non registrata
IEGA = "IE00B4WXJJ64"  # iShares Core € Govt Bond: quote per semestre
SPY = "US78462F1030"  # SPDR S&P 500 ETF Trust, statunitense
BTP = "IT0005671273"
ON = "2026-06-15"
D = Decimal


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
    row = db.execute(f"SELECT {sql}::text AS body", params).fetchone()
    return json.loads(row["body"], parse_float=Decimal)


def problem(db: Any, sql: str, *params: object) -> tuple[int, dict[str, Any]]:
    with pytest.raises(psycopg.Error) as info, db.transaction():
        db.execute(f"SELECT {sql}", params)
    diag = info.value.diag
    assert diag.sqlstate == "PGRST"
    return json.loads(diag.message_detail)["status"], json.loads(diag.message_primary)


# --- rpc/instrument con un ETF ----------------------------------------------------


def test_ucits_etf_instrument(db: Any) -> None:
    body = call(db, "public.instrument(%s, %s::date)", SWDA, ON)
    assert body["instrument_class"] == "ETF"
    assert body["fund"]["fund_regime"] == "UCITS"
    assert body["fund"]["domicile"] == "IE"
    assert body["fund"]["govt_bond_share"] == D("0")  # Report White List BlackRock
    assert body["tax"]["regime"] == "STANDARD"
    assert body["tax"]["capital_income"]["rate"] == D("0.26")
    assert body["tax"]["capital_gain"] is None
    assert "redditi di capitale" in body["tax"]["note"]


def test_us_etf_instrument_goes_to_irpef(db: Any) -> None:
    body = call(db, "public.instrument(%s, %s::date)", SPY, ON)
    assert body["fund"]["fund_regime"] == "NON_UCITS_UNSUPERVISED"
    assert body["tax"]["regime"] == "IRPEF_ORDINARY"
    assert body["tax"]["capital_income"] is None
    assert "IRPEF" in body["tax"]["note"]


def test_bond_instrument_has_no_fund_block(db: Any) -> None:
    body = call(db, "public.instrument(%s, %s::date)", BTP, ON)
    assert body["fund"] is None
    assert body["tax"]["capital_gain"]["rate"] == D("0.125")


@pytest.mark.parametrize(
    "fund_regime", ["UCITS", "NON_UCITS_SUPERVISED", "NON_UCITS_UNSUPERVISED", None]
)
def test_fund_classification_matches_python(db: Any, fund_regime: str | None) -> None:
    sql = db.execute(
        "SELECT * FROM norma_private.classify_capital_income("
        "'ETF', 'FUND_MANAGER', 'IE', true, %s::date, false, %s)",
        (ON, fund_regime),
    ).fetchone()
    py = classify_capital_income(
        instrument_class="ETF",
        issuer_type="FUND_MANAGER",
        issuer_country="IE",
        issuer_whitelisted=True,
        on=date.fromisoformat(ON),
        fund_regime=fund_regime,
    )
    assert (sql["regime"], sql["reason"]) == (py.regime, py.reason)


# --- rpc/fund_income --------------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "share", "on"),
    [
        ("1000", "0", ON),
        ("1000", "0.4", ON),
        ("1000", "1", ON),
        ("1234.57", "0.33", ON),
        ("-500", "0.4", ON),
        ("1000", "1", "2013-05-01"),
        ("777.77", "0.5", "2014-07-01"),
    ],
)
def test_fund_income_matches_python(db: Any, amount: str, share: str, on: str) -> None:
    body = call(
        db,
        "public.fund_income(%s::numeric, fund_regime => 'UCITS', govt_share => %s::numeric, "
        "as_of => %s::date)",
        amount,
        share,
        on,
    )
    rate = D("0.20") if on < "2014-07-01" else D("0.26")
    py = fund_income(
        amount=D(amount),
        fund_regime="UCITS",
        govt_bond_share=D(share),
        on=date.fromisoformat(on),
        standard_rate=rate,
    )
    assert body["kind"] == py.kind
    assert body["tax"] == py.tax
    assert body["taxable"] == py.taxable
    assert body["net"] == py.net
    assert body["deductible_loss"] == py.deductible_loss
    assert body["govt_taxable_fraction"] == py.govt_taxable_fraction


def test_fund_income_by_isin_needs_govt_share(db: Any) -> None:
    status, err = problem(db, "public.fund_income(1000, %s, as_of => %s::date)", VWCE, ON)
    assert (status, err["code"]) == (422, "govt-share-required")
    body = call(db, "public.fund_income(1000, %s, 0, as_of => %s::date)", VWCE, ON)
    assert body["fund_regime"] == "UCITS"
    assert body["govt_bond_share_source"] == "indicata"
    assert (body["tax"], body["net"]) == (D("260.00"), D("740.00"))
    assert body["rate"]["legal_ref"].startswith("D.L. 66/2014")


def test_fund_income_registered_govt_share_by_semester(db: Any) -> None:
    # iShares Core € Govt Bond: media 97,49% nel I semestre 2026, 97,47% nel II (BlackRock)
    h1 = call(db, "public.fund_income(1000, %s, as_of => '2026-03-15'::date)", IEGA)
    h2 = call(db, "public.fund_income(1000, %s, as_of => '2026-09-15'::date)", IEGA)
    assert (h1["govt_bond_share"], h1["govt_bond_share_source"]) == (D("0.9749"), "registrata")
    assert (h2["govt_bond_share"], h2["tax"]) == (D("0.9747"), D("128.42"))
    # oltre l'ultimo semestre pubblicato la quota va indicata
    status, err = problem(db, "public.fund_income(1000, %s, as_of => '2027-02-01'::date)", IEGA)
    assert (status, err["code"]) == (422, "govt-share-required")


def test_fund_income_us_etf(db: Any) -> None:
    body = call(db, "public.fund_income(1000, %s, as_of => %s::date)", SPY, ON)
    assert body["fund_regime"] == "NON_UCITS_UNSUPERVISED"
    assert (body["tax"], body["taxable"], body["rate"]) == (None, D("1000.00"), None)
    assert "IRPEF" in body["notes"][0]


def test_fund_income_loss_note(db: Any) -> None:
    body = call(db, "public.fund_income(-100, %s, 0, as_of => %s::date)", SWDA, ON)
    assert (body["kind"], body["deductible_loss"], body["tax"]) == ("LOSS", D("100.00"), None)
    assert "non con i guadagni di ETF" in body["notes"][0]


@pytest.mark.parametrize(
    ("args", "status", "code"),
    [
        ("NULL::numeric, %s", 422, "invalid-parameter"),
        ("1000, %s, 1.5", 422, "invalid-parameter"),
        ("1000, 'IT0005671273', 0", 422, "not-a-fund"),
        ("1000, 'IE00B4L5Y991', 0", 404, "instrument-not-found"),
        ("1000, 'XX', 0", 422, "invalid-isin"),
        ("1000, NULL, 0", 422, "invalid-fund-regime"),
        ("1000, NULL, 0, 'MAGIC'", 422, "invalid-fund-regime"),
        ("1000, %s, 0, 'NON_UCITS_UNSUPERVISED'", 422, "invalid-parameter"),
        ("1000, NULL, 0, 'UCITS', '2011-12-31'::date", 422, "date-not-covered"),
        ("1000, %s, 0, NULL, '2000-01-01'::date", 422, "date-not-covered"),
    ],
)
def test_fund_income_errors(db: Any, args: str, status: int, code: str) -> None:
    params = (SWDA,) if "%s" in args else ()
    got_status, err = problem(db, f"public.fund_income({args})", *params)
    assert (got_status, err["code"]) == (status, code)


def test_fund_regime_unknown_before_inception(db: Any) -> None:
    status, err = problem(db, "public.fund_income(1000, %s, 0, as_of => '2009-01-01'::date)", SWDA)
    # prima del 2012 la data non è coperta comunque; dopo l'avvio il regime c'è
    assert (status, err["code"]) == (422, "date-not-covered")
    status, err = problem(
        db, "public.fund_income(1000, 'IE00BK5BQT80', 0, as_of => '2019-01-01'::date)"
    )
    assert (status, err["code"]) == (404, "fund-regime-unknown")


# --- rpc/foreign_dividend ---------------------------------------------------------


@pytest.mark.parametrize("country", ["US", "DE", "FR", "CH", "NL", "ES", "GB"])
@pytest.mark.parametrize(
    ("at_source", "intermediary"), [(False, True), (True, True), (True, False)]
)
def test_foreign_dividend_matches_python(
    db: Any, country: str, at_source: bool, intermediary: bool
) -> None:
    body = call(
        db,
        "public.foreign_dividend(1234.56, %s, %s::date, %s, %s)",
        country,
        ON,
        at_source,
        intermediary,
    )
    row = db.execute(
        "SELECT statutory_rate, treaty_rate FROM dividend_withholding WHERE country_code = %s",
        (country,),
    ).fetchone()
    py = foreign_dividend(
        gross=D("1234.56"),
        statutory_rate=row["statutory_rate"],
        treaty_rate=row["treaty_rate"],
        italian_rate=D("0.26"),
        treaty_at_source=at_source,
        intermediary=intermediary,
    )
    assert body["foreign"]["tax"] == py.foreign_tax
    assert body["foreign"]["refundable"] == py.refundable_abroad
    assert body["italy"]["base"] == py.italian_base
    assert body["italy"]["tax"] == py.italian_tax
    assert body["net"] == py.net
    assert body["total_tax_rate"] == py.total_tax_rate


def test_us_dividend_example(db: Any) -> None:
    body = call(db, "public.foreign_dividend(100, 'us', %s::date, true)", ON)
    assert body["country"] == "US"
    assert body["foreign"]["applied_rate"] == D("0.15")
    assert body["foreign"]["treaty_ref"].startswith("L. 3 marzo 2009, n. 20")
    assert (body["foreign"]["tax"], body["italy"]["tax"], body["net"]) == (
        D("15.00"),
        D("22.10"),
        D("62.90"),
    )
    assert body["italy"]["rate"]["rate"] == D("0.26")
    assert "netto della ritenuta estera" in body["notes"][0]


def test_swiss_dividend_mentions_refund(db: Any) -> None:
    body = call(db, "public.foreign_dividend(100, 'CH', %s::date)", ON)
    assert body["foreign"]["refundable"] == D("20.00")
    assert any("rimborso allo Stato estero" in n for n in body["notes"])


def test_no_intermediary_note(db: Any) -> None:
    body = call(db, "public.foreign_dividend(100, 'DE', %s::date, false, false)", ON)
    assert body["italy"]["base"] == D("100.00")
    assert "interpello 111/2020" in body["notes"][0]


@pytest.mark.parametrize(
    ("args", "status", "code"),
    [
        ("-1, 'US'", 422, "invalid-parameter"),
        ("NULL, 'US'", 422, "invalid-parameter"),
        ("100, 'USA'", 422, "invalid-country"),
        ("100, 'IT'", 422, "invalid-country"),
        ("100, 'JP'", 404, "country-not-covered"),
        ("100, 'US', '2017-12-31'::date", 404, "country-not-covered"),
    ],
)
def test_foreign_dividend_errors(db: Any, args: str, status: int, code: str) -> None:
    got_status, err = problem(db, f"public.foreign_dividend({args})")
    assert (got_status, err["code"]) == (status, code)


# --- Riferimenti normativi dal 2027 ---------------------------------------------


def test_law_ref_matches_python(db: Any) -> None:
    from app.domain.legal_refs import LAW_REFS, law_ref

    for key in LAW_REFS:
        for on in (date(2026, 12, 31), date(2027, 1, 1)):
            sql = call(db, "to_jsonb(norma_private.law_ref(%s, %s::date))", key, on)
            assert sql == law_ref(key, on), (key, on)


def test_notes_cite_new_codes_from_2027(db: Any) -> None:
    loss = call(db, "public.fund_income(-100, %s, 0, as_of => '2027-03-01'::date)", VWCE)
    assert "D.Lgs. 117/2026, art. 76, c. 1, lett. f" in loss["notes"][0]
    div = call(db, "public.foreign_dividend(100, 'US', '2027-03-01'::date)")
    assert "D.Lgs. 33/2025, art. 55, c. 6 e 7" in div["notes"][0]
    assert any("art. 185" in n for n in div["notes"])
    spy = call(db, "public.instrument(%s, '2027-03-01'::date)", SPY)
    assert "D.Lgs. 33/2025, art. 59" in spy["tax"]["reason"]
    old = call(db, "public.foreign_dividend(100, 'US', '2026-12-31'::date)")
    assert "D.P.R. 600/1973, art. 27, c. 4" in old["notes"][0]


def test_rates_unchanged_in_2027_with_new_legal_ref(db: Any) -> None:
    body = call(db, "public.fund_income(1000, %s, 0, as_of => '2027-03-01'::date)", VWCE)
    assert body["tax"] == D("260.00")
    assert body["rate"]["valid_from"] == "2027-01-01"
    assert "D.Lgs. 33/2025" in body["rate"]["legal_ref"]
    btp = call(db, "public.instrument(%s, '2027-03-01'::date)", BTP)
    assert btp["tax"]["capital_income"]["rate"] == D("0.125")
    assert "D.Lgs. 33/2025, art. 63" in btp["tax"]["capital_income"]["legal_ref"]
