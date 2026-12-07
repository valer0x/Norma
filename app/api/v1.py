"""Rotte /api/v1."""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta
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
    FxRateOut,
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
Format = Annotated[
    Literal["json", "csv"], Query(description="csv per Google Sheets (IMPORTDATA) ed Excel")
]
Header = Annotated[bool, Query(description="Solo csv: includere la riga di intestazione")]
TZ_ROME = ZoneInfo("Europe/Rome")
# Oltre questa distanza tra la data richiesta e l'ultimo cambio disponibile il dato
# manca (serie non aggiornata o data fuori copertura): meglio un errore che un cambio
# vecchio. Le chiusure più lunghe del calendario TARGET (Pasqua) sono di 4 giorni.
FX_MAX_GAP = timedelta(days=7)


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
    format: Format = "json",
    header: Header = True,
) -> InstrumentOut | Response:
    isin = _check_isin(isin)
    on = as_of or _today()
    row = _load_instrument(conn, isin)

    classification = classify_capital_income(
        instrument_class=row["instrument_class"],
        issuer_type=row["issuer_type"],
        issuer_country=row["issuer_country"],
        issuer_whitelisted=repo.list_status(conn, row["issuer_country"], "IT_WHITE_LIST", on),
        issuer_intl_org_ratified_it=row["is_intl_org_ratified_it"],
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
    return _csv_response(fields, header)


def _csv_response(fields: dict[str, object], header: bool) -> Response:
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


@router.get(
    "/fx/{currency}",
    response_model=FxRateOut,
    summary="Cambio ufficiale contro euro alla data",
    responses={200: {"content": {"text/csv": {}}}},
)
def get_fx_rate(
    currency: str,
    conn: Conn,
    as_of: AsOf = None,
    rate_type: Annotated[Literal["ECB_REFERENCE"], Query()] = "ECB_REFERENCE",
    format: Format = "json",
    header: Header = True,
) -> FxRateOut | Response:
    code = currency.strip().upper()
    if re.fullmatch("[A-Z]{3}", code) is None or code == "EUR":
        raise ProblemError(
            422,
            "invalid-currency",
            "Valuta non valida",
            f"{currency!r}: serve un codice ISO 4217 diverso da EUR (i cambi sono contro euro)",
        )
    today = _today()
    on = as_of or today
    if on > today:
        raise ProblemError(
            422, "date-in-future", "Data futura", f"il cambio del {on} non è ancora pubblicato"
        )
    row = repo.get_fx_rate(conn, code, rate_type, on)
    if row is None or on - row["rate_date"] > FX_MAX_GAP:
        raise ProblemError(
            404,
            "fx-rate-not-found",
            "Cambio non disponibile",
            f"nessun cambio {rate_type} per {code} nei {FX_MAX_GAP.days} giorni fino al {on}",
        )
    result = FxRateOut(currency=code, rate_type=rate_type, as_of=on, **_clean(row))
    if format == "csv":
        fields: dict[str, object] = {
            "currency": result.currency,
            "as_of": result.as_of,
            "rate_date": result.rate_date,
            "units_per_eur": result.units_per_eur,
        }
        return _csv_response(fields, header)
    return result
