"""Rotte /api/v1."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from app import repositories as repo
from app.core.db import Connection, get_conn
from app.core.errors import ProblemError
from app.domain.isin import is_valid_isin
from app.domain.tax_engine import classify_capital_income
from app.schemas import (
    CashFlowOut,
    CouponOut,
    CouponTermsOut,
    InstrumentOut,
    IssuerOut,
    RateOut,
    TaxOut,
    TaxRuleOut,
)

router = APIRouter(prefix="/api/v1")

Conn = Annotated[Connection, Depends(get_conn)]
AsOf = Annotated[
    date | None,
    Query(alias="date", description="Data di riferimento AAAA-MM-GG (default: oggi, ora italiana)"),
]
TZ_ROME = ZoneInfo("Europe/Rome")


def _today() -> date:
    return datetime.now(TZ_ROME).date()


def _plain(value: Decimal | None) -> Decimal | None:
    """0.125000 -> 0.125, 100.00 -> 100 (senza passare dalla notazione esponenziale)."""
    if value is None:
        return None
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return Decimal(text)


def _clean(row: dict[str, Any]) -> dict[str, Any]:
    return {k: _plain(v) if isinstance(v, Decimal) else v for k, v in row.items()}


def _check_isin(isin: str) -> str:
    normalized = isin.strip().upper()
    if not is_valid_isin(normalized):
        raise ProblemError(
            422,
            "invalid-isin",
            "ISIN non valido",
            f"{isin!r} non è un ISIN valido (formato o cifra di controllo errati)",
        )
    return normalized


def _load_instrument(conn: Connection, isin: str) -> dict[str, Any]:
    row = repo.get_instrument(conn, isin)
    if row is None:
        raise ProblemError(
            404, "instrument-not-found", "Strumento non trovato", f"{isin} non è nel dataset"
        )
    return _clean(row)


# ---------------------------------------------------------------------------


@router.get(
    "/instruments/{isin}",
    response_model=InstrumentOut,
    summary="Anagrafica e regime fiscale di uno strumento alla data",
    responses={200: {"content": {"text/csv": {}}}},
)
def get_instrument(
    isin: str,
    conn: Conn,
    as_of: AsOf = None,
    format: Annotated[
        Literal["json", "csv"], Query(description="csv per Google Sheets (IMPORTDATA) ed Excel")
    ] = "json",
    header: Annotated[
        bool, Query(description="Solo csv: includere la riga di intestazione")
    ] = True,
) -> InstrumentOut | Response:
    isin = _check_isin(isin)
    on = as_of or _today()
    row = _load_instrument(conn, isin)

    classification = classify_capital_income(
        instrument_class=row["instrument_class"],
        issuer_type=row["issuer_type"],
        issuer_country=row["issuer_country"],
        issuer_whitelisted=repo.list_status(conn, row["issuer_country"], "IT_WHITE_LIST", on),
        on=on,
    )
    rates: dict[str, RateOut] = {}
    note = None
    if classification.regime is not None:
        for r in repo.get_regime_rates(conn, classification.regime, on):
            rates[r["tax_type"]] = RateOut(**_clean(r))
        if not rates:
            note = f"nessuna aliquota registrata per il regime {classification.regime} alla data"

    coupon_row = repo.get_current_coupon(conn, isin, on)
    issue, maturity = row["issue_date"], row["maturity_date"]
    result = InstrumentOut(
        isin=row["isin"],
        name=row["name"],
        instrument_class=row["instrument_class"],
        product_line=row["product_line"],
        currency=row["currency"],
        status=row["status"],
        issuer=IssuerOut(
            code=row["issuer_code"],
            name=row["issuer_name"],
            type=row["issuer_type"],
            country=row["issuer_country"],
        ),
        issue_date=issue,
        maturity_date=maturity,
        coupon=CouponTermsOut(
            type=row["coupon_type"],
            frequency=row["coupon_frequency"],
            day_count=row["day_count"],
            floating_series=row["floating_series"],
            floating_spread=row["floating_spread"],
            inflation_series=row["inflation_series"],
        ),
        as_of=on,
        outstanding=(issue is None or issue <= on) and (maturity is None or on < maturity),
        tax=TaxOut(
            regime=classification.regime,
            reason=classification.reason,
            capital_income=rates.get("CAPITAL_INCOME"),
            capital_gain=rates.get("CAPITAL_GAIN"),
            note=note,
        ),
        current_coupon=CouponOut(**_clean(coupon_row)) if coupon_row else None,
        source_url=row["source_url"],
    )
    if format == "csv":
        return _instrument_csv(result, header)
    return result


def _instrument_csv(i: InstrumentOut, header: bool) -> Response:
    ci, cg, cc = i.tax.capital_income, i.tax.capital_gain, i.current_coupon
    fields: dict[str, object] = {
        "isin": i.isin,
        "name": i.name,
        "as_of": i.as_of,
        "currency": i.currency,
        "issue_date": i.issue_date,
        "maturity_date": i.maturity_date,
        "coupon_type": i.coupon.type,
        "outstanding": str(i.outstanding).lower(),
        "tax_regime": i.tax.regime,
        "capital_income_rate": ci.rate if ci else None,
        "capital_gain_rate": cg.rate if cg else None,
        "current_coupon_annual_rate": cc.annual_rate if cc else None,
        "current_coupon_gross_per_100": cc.gross_amount_per_100 if cc else None,
        "current_coupon_payment_date": cc.payment_date if cc else None,
    }
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    if header:
        writer.writerow(fields.keys())
    writer.writerow("" if v is None else v for v in fields.values())
    return Response(buffer.getvalue(), media_type="text/csv; charset=utf-8")


@router.get(
    "/instruments/{isin}/cash-flows",
    response_model=list[CashFlowOut],
    summary="Calendario completo di cedole e rimborsi",
)
def get_cash_flows(isin: str, conn: Conn) -> list[CashFlowOut]:
    isin = _check_isin(isin)
    _load_instrument(conn, isin)
    return [CashFlowOut(**_clean(r)) for r in repo.get_cash_flows(conn, isin)]


@router.get(
    "/tax-rules",
    response_model=list[TaxRuleOut],
    summary="Regole fiscali in vigore alla data",
)
def get_tax_rules(
    conn: Conn,
    as_of: AsOf = None,
    tax_type: Annotated[
        Literal["CAPITAL_INCOME", "CAPITAL_GAIN", "STAMP_DUTY", "IVAFE"] | None, Query()
    ] = None,
) -> list[TaxRuleOut]:
    on = as_of or _today()
    return [TaxRuleOut(**_clean(r)) for r in repo.get_tax_rules(conn, on, tax_type)]
