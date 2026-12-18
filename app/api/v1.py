"""Rotte /api/v1."""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import Response

from app import repositories as repo
from app.core.db import Connection, get_conn
from app.core.errors import ProblemError
from app.domain import ivafe
from app.domain.isin import is_valid_isin
from app.domain.tax_engine import classify_capital_income
from app.schemas import (
    CashFlowOut,
    CouponOut,
    CouponTermsOut,
    FxRateOut,
    InstrumentOut,
    IssuerOut,
    IvafeFxOut,
    IvafeOut,
    RateOut,
    TaxOut,
    TaxRuleOut,
)

router = APIRouter(prefix="/api/v1")

Conn = Annotated[Connection, Depends(get_conn)]


def _examples(*items: tuple[str, object, str]) -> dict[str, Any]:
    """Esempi per la documentazione interattiva (/docs): il primo è quello precompilato."""
    return {key: {"summary": summary, "value": value} for key, value, summary in items}


def _scenarios(*items: tuple[str, str]) -> str:
    """Elenco di chiamate pronte da aprire nel browser, mostrato in /docs."""
    return "Esempi pronti:\n\n" + "\n".join(f"- [{label}](/api/v1/{url})" for label, url in items)


ISIN_EXAMPLES = _examples(
    ("btp", "IT0005671273", "BTP 2,85% 2031 (titolo di Stato italiano)"),
    ("bund", "DE000BU2Z031", "Bund 2,60% 2034 (Germania, White List)"),
    ("bono", "ES0000012P33", "Obligaciones 3,20% 2035 (Spagna, White List)"),
    ("ccteu", "IT0005652828", "CCTeu 2034 (tasso variabile)"),
    ("btp_italia", "IT0005648248", "BTP Italia 2032 (indicizzato all'inflazione)"),
    ("bot", "IT0005674335", "BOT 12 mesi (già scaduto)"),
)
DATE_EXAMPLES = _examples(
    ("oggi", "2026-06-15", "Una data recente"),
    ("aliquota_20", "2014-06-30", "Ultimo giorno dell'aliquota ordinaria al 20%"),
    ("sabato", "2026-01-03", "Un sabato (per i cambi: vale il venerdì)"),
    ("prima_white_list", "1996-09-18", "Prima della White List: risposta 'non lo so'"),
)
CURRENCY_EXAMPLES = _examples(
    ("usd", "USD", "Dollaro USA"),
    ("chf", "CHF", "Franco svizzero"),
    ("gbp", "GBP", "Sterlina"),
    ("jpy", "JPY", "Yen"),
)

AsOf = Annotated[
    date | None,
    Query(
        alias="date",
        description="Data di riferimento AAAA-MM-GG (default: oggi, ora italiana)",
        openapi_examples=DATE_EXAMPLES,
    ),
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
    description=_scenarios(
        ("BTP oggi", "instruments/IT0005671273"),
        ("Bund a metà 2026", "instruments/DE000BU2Z031?date=2026-06-15"),
        ("Bund prima della White List", "instruments/DE000BU2Z031?date=1996-09-18"),
        ("BTP in CSV per Google Sheets", "instruments/IT0005671273?format=csv"),
    ),
    responses={200: {"content": {"text/csv": {}}}},
)
def get_instrument(
    isin: Annotated[str, Path(openapi_examples=ISIN_EXAMPLES)],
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
def get_cash_flows(
    isin: Annotated[
        str,
        Path(
            openapi_examples=_examples(
                ("ccteu", "IT0005652828", "CCTeu 2034: cedole variabili già fissate"),
                ("btp", "IT0005671273", "BTP 2,85% 2031: prima cedola corta"),
            )
        ),
    ],
    conn: Conn,
) -> list[CashFlowOut]:
    isin = _check_isin(isin)
    _load_instrument(conn, isin)
    return [CashFlowOut(**_clean(r)) for r in repo.get_cash_flows(conn, isin)]


@router.get(
    "/tax-rules",
    response_model=list[TaxRuleOut],
    summary="Regole fiscali in vigore alla data",
    description=_scenarios(
        ("tutte le regole oggi", "tax-rules"),
        ("redditi di capitale nel 2013 (20%)", "tax-rules?date=2013-06-30&tax_type=CAPITAL_INCOME"),
        ("bollo nel 2013, con i tetti", "tax-rules?date=2013-06-30&tax_type=STAMP_DUTY"),
        ("IVAFE nel 2025", "tax-rules?date=2025-12-31&tax_type=IVAFE"),
    ),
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
    description=_scenarios(
        ("USD di sabato 3/1/2026 (vale il venerdì)", "fx/USD?date=2026-01-03"),
        (
            "USD media di dicembre 2025, quella dell'IVAFE",
            "fx/USD?date=2025-12-31&rate_type=BDI_MONTHLY_AVG",
        ),
        ("CHF in CSV", "fx/CHF?date=2025-12-31&format=csv"),
    ),
    responses={200: {"content": {"text/csv": {}}}},
)
def get_fx_rate(
    currency: Annotated[str, Path(openapi_examples=CURRENCY_EXAMPLES)],
    conn: Conn,
    as_of: AsOf = None,
    rate_type: Annotated[
        Literal["ECB_REFERENCE", "BDI_MONTHLY_AVG"],
        Query(
            description="ECB_REFERENCE: cambio BCE del giorno. BDI_MONTHLY_AVG: media mensile "
            "Banca d'Italia (provvedimenti dell'Agenzia delle Entrate) del mese della data"
        ),
    ] = "ECB_REFERENCE",
    format: Format = "json",
    header: Header = True,
) -> FxRateOut | Response:
    code = _check_currency(currency)
    today = _today()
    on = as_of or today
    if on > today:
        raise ProblemError(
            422, "date-in-future", "Data futura", f"il cambio del {on} non è ancora pubblicato"
        )
    row: dict[str, Any] | None
    if rate_type == "BDI_MONTHLY_AVG":
        row = _monthly_fx(conn, code, on.replace(day=1))
    else:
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


def _check_currency(currency: str, *, allow_eur: bool = False) -> str:
    code = currency.strip().upper()
    if re.fullmatch("[A-Z]{3}", code) is None or (code == "EUR" and not allow_eur):
        raise ProblemError(
            422,
            "invalid-currency",
            "Valuta non valida",
            f"{currency!r}: serve un codice ISO 4217 diverso da EUR (i cambi sono contro euro)",
        )
    return code


def _monthly_fx(conn: Connection, code: str, month: date) -> dict[str, Any]:
    """Media mensile Banca d'Italia di quel mese esatto: mai quella di un altro mese."""
    row = repo.get_fx_rate(conn, code, "BDI_MONTHLY_AVG", month)
    if row is None or row["rate_date"] != month:
        raise ProblemError(
            404,
            "fx-rate-not-found",
            "Cambio non disponibile",
            f"media mensile di {month:%m/%Y} per {code} non disponibile",
        )
    return _clean(row)


# Ex Antille Olandesi: nel D.M. 4/5/1999, ma nessun testo ufficiale dice se l'elenco
# copra gli Stati nati dal loro scioglimento (10/10/2010).
PRIVILEGED_STATUS_UNCERTAIN = {"CW", "SX", "BQ"}


@router.get(
    "/ivafe",
    response_model=IvafeOut,
    summary="IVAFE su un prodotto finanziario detenuto all'estero (persone fisiche)",
    description=_scenarios(
        (
            "11.709 USD negli USA per tutto il 2025 (20 €)",
            "ivafe?value=11709&currency=USD&country=US&year=2025",
        ),
        ("10.000 € a Panama nel 2025: 4 per mille", "ivafe?value=10000&country=PA&year=2025"),
        ("stesso caso nel 2023, prima del 4 per mille", "ivafe?value=10000&country=PA&year=2023"),
        (
            "venduto a fine giugno 2025",
            "ivafe?value=11516&currency=USD&country=US&year=2025&held_to=2025-06-30",
        ),
        ("cointestato al 50%", "ivafe?value=11709&currency=USD&country=US&year=2025&share=0.5"),
    ),
    responses={200: {"content": {"text/csv": {}}}},
)
def get_ivafe(
    conn: Conn,
    value: Annotated[
        Decimal,
        Query(
            ge=0,
            description="Valore di mercato in valuta al 31/12 o alla fine della detenzione",
            openapi_examples=_examples(
                ("usd", "11709", "11.709 (in USD sono 10.000 € con la media di dicembre 2025)"),
                ("tondo", "10000", "10.000"),
            ),
        ),
    ],
    country: Annotated[
        str,
        Query(
            description="Stato in cui il prodotto è detenuto (ISO 3166)",
            openapi_examples=_examples(
                ("us", "US", "Stati Uniti: 2 per mille"),
                ("pa", "PA", "Panama, regime privilegiato: 4 per mille dal 2024"),
                ("ch", "CH", "Svizzera: fuori dall'elenco dal 2024"),
                ("lu", "LU", "Lussemburgo"),
            ),
        ),
    ],
    year: Annotated[
        int,
        Query(
            ge=ivafe.FIRST_YEAR,
            le=2100,
            openapi_examples=_examples(
                ("y2025", 2025, "2025"),
                ("y2024", 2024, "2024 (bisestile)"),
                ("y2023", 2023, "2023"),
            ),
        ),
    ],
    currency: Annotated[
        str,
        Query(
            description="Valuta del valore (ISO 4217)",
            openapi_examples=_examples(
                ("usd", "USD", "Dollaro USA"),
                ("eur", "EUR", "Euro"),
                ("chf", "CHF", "Franco svizzero"),
            ),
        ),
    ] = "EUR",
    held_from: Annotated[
        date | None,
        Query(description="Default: 1 gennaio. Esempio: 2025-03-15 se acquistato a marzo"),
    ] = None,
    held_to: Annotated[
        date | None,
        Query(description="Default: 31 dicembre. Esempio: 2025-06-30 se venduto a giugno"),
    ] = None,
    share: Annotated[
        Decimal, Query(gt=0, le=1, description="Quota di possesso: 1 = 100%, 0.5 se cointestato")
    ] = Decimal(1),
    fx_month: Annotated[
        int | None,
        Query(ge=1, le=12, description="Mese del cambio medio (default: mese di fine detenzione)"),
    ] = None,
    format: Format = "json",
    header: Header = True,
) -> IvafeOut | Response:
    code = _check_currency(currency, allow_eur=True)
    state = country.strip().upper()
    if re.fullmatch("[A-Z]{2}", state) is None:
        raise ProblemError(422, "invalid-country", "Stato non valido", f"{country!r}")
    if state in PRIVILEGED_STATUS_UNCERTAIN:
        raise ProblemError(
            422,
            "privileged-status-unknown",
            "Regime dello Stato incerto",
            f"{state} deriva dalle ex Antille Olandesi, elencate nel D.M. 4/5/1999: nessun testo "
            "ufficiale chiarisce se l'aliquota del 4 per mille si applichi",
        )
    try:
        period = ivafe.holding_period(year, held_from, held_to)
    except ivafe.IvafeInputError as exc:
        raise ProblemError(422, "invalid-holding-period", "Periodo non valido", str(exc)) from exc
    if period.end > _today():
        raise ProblemError(
            422, "date-in-future", "Periodo futuro", "il periodo di detenzione non è concluso"
        )

    fx_out: IvafeFxOut | None = None
    units_per_eur = Decimal(1)
    if code != "EUR":
        month = date(year, fx_month, 1) if fx_month else ivafe.fx_month_for(period)
        fx_row = _monthly_fx(conn, code, month)
        units_per_eur = fx_row["units_per_eur"]
        fx_out = IvafeFxOut(
            currency=code,
            month=month,
            units_per_eur=units_per_eur,
            source_url=fx_row["source_url"],
        )

    privileged = repo.list_status(conn, state, "IT_PRIVILEGED_TAX_DM_1999", period.end)
    if privileged is None:
        raise ProblemError(
            404,
            "list-not-covered",
            "Elenco non disponibile",
            f"elenco degli Stati a regime privilegiato non ricostruito al {period.end}",
        )
    # Il 4 per mille esiste dal 2024: prima anche questi Stati pagavano l'aliquota ordinaria.
    rule = None
    if privileged:
        rule = repo.get_ivafe_rule(conn, "PRIVILEGED_TAX_STATE", period.end)
    if rule is None:
        rule = repo.get_ivafe_rule(conn, "DEFAULT", period.end)
    if rule is None:
        raise ProblemError(
            404,
            "rate-not-found",
            "Aliquota non disponibile",
            f"nessuna aliquota IVAFE al {period.end}",
        )
    rule = _clean(rule)
    result = ivafe.compute(
        value=value,
        units_per_eur=units_per_eur,
        share=share,
        period=period,
        rate=rule["rate"],
    )
    notes = [
        "Il versamento non è dovuto se l'IVAFE complessiva dell'anno (tutti i prodotti, al netto "
        "dei crediti per imposte patrimoniali estere) non supera 12 euro.",
        "Cambio: media mensile del mese in cui si rileva il valore (dicembre se il prodotto è "
        "posseduto al 31/12, altrimenti il mese di vendita), salvo fx_month.",
        "Giorni di detenzione contati includendo il primo e l'ultimo, divisi per i giorni "
        "dell'anno (365 o 366).",
    ]
    out = IvafeOut(
        year=year,
        country=state,
        privileged_tax_state=privileged,
        held_from=period.start,
        held_to=period.end,
        days=period.days,
        year_days=period.year_days,
        share=_plain(share) or share,
        value=_plain(value) or value,
        fx=fx_out,
        value_eur=result.value_eur,
        taxable_eur=result.taxable_eur,
        rate=RateOut(
            rate=rule["rate"],
            valid_from=rule["valid_from"],
            valid_to=rule["valid_to"],
            legal_ref=rule["legal_ref"],
            source_url=rule["source_url"],
        ),
        tax=result.tax,
        tax_rounded=result.tax_rounded,
        notes=notes,
    )
    if format == "csv":
        fields: dict[str, object] = {
            "year": out.year,
            "country": out.country,
            "privileged_tax_state": str(out.privileged_tax_state).lower(),
            "days": out.days,
            "fx_units_per_eur": out.fx.units_per_eur if out.fx else None,
            "value_eur": out.value_eur,
            "rate": out.rate.rate,
            "tax": out.tax,
            "tax_rounded": out.tax_rounded,
        }
        return _csv_response(fields, header)
    return out
