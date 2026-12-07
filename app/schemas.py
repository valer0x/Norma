"""Modelli delle risposte. I Decimal vengono serializzati come stringhe: mai float."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field


class IssuerOut(BaseModel):
    code: str
    name: str
    type: str
    country: str | None


class CouponTermsOut(BaseModel):
    type: str | None
    frequency: int | None = Field(description="Cedole per anno (0 = zero coupon)")
    day_count: str | None
    floating_series: str | None
    floating_spread: Decimal | None
    inflation_series: str | None


class RateOut(BaseModel):
    rate: Decimal = Field(description='Frazione decimale: "0.125" = 12,5%')
    valid_from: date
    valid_to: date | None = Field(description="Esclusa; null = in vigore")
    legal_ref: str
    source_url: str | None


class TaxOut(BaseModel):
    regime: str | None
    reason: str
    capital_income: RateOut | None = Field(description="Interessi, cedole, scarto di emissione")
    capital_gain: RateOut | None = Field(description="Plusvalenze")
    note: str | None = None


class CouponOut(BaseModel):
    accrual_start: date
    accrual_end: date
    payment_date: date
    annual_rate: Decimal | None
    gross_amount_per_100: Decimal | None
    status: str


class InstrumentOut(BaseModel):
    isin: str
    name: str
    instrument_class: str
    product_line: str | None
    currency: str
    status: str
    issuer: IssuerOut
    issue_date: date | None
    maturity_date: date | None
    coupon: CouponTermsOut
    as_of: date = Field(description="Data a cui si riferiscono regime fiscale e cedola corrente")
    outstanding: bool = Field(description="Il titolo era in circolazione alla data as_of")
    tax: TaxOut
    current_coupon: CouponOut | None = Field(description="Cedola in maturazione alla data as_of")
    source_url: str | None


class CashFlowOut(BaseModel):
    flow_type: str
    accrual_start: date | None
    accrual_end: date | None
    payment_date: date
    annual_rate: Decimal | None
    gross_amount_per_100: Decimal | None
    index_ratio: Decimal | None
    status: str


class TaxRuleOut(BaseModel):
    tax_type: str
    regime_code: str
    taxpayer_type: str
    rate: Decimal
    min_amount: Decimal | None
    max_amount: Decimal | None
    valid_from: date
    valid_to: date | None
    description: str
    legal_ref: str
    source_url: str | None


class FxRateOut(BaseModel):
    currency: str
    rate_type: str = Field(description="ECB_REFERENCE = tassi di riferimento BCE")
    as_of: date = Field(description="Data richiesta")
    rate_date: date = Field(
        description="Data del cambio usato: l'ultima quotazione disponibile alla data richiesta "
        "(festivi e fine settimana usano il giorno lavorativo precedente)"
    )
    units_per_eur: Decimal = Field(
        description='Unità di valuta per 1 euro, come pubblicato: "1.0801" USD = 1 EUR. '
        "Controvalore in euro = importo in valuta / units_per_eur"
    )
    source_url: str | None


class IvafeFxOut(BaseModel):
    currency: str
    month: date = Field(description="Primo giorno del mese della media usata")
    units_per_eur: Decimal = Field(description="Media mensile Banca d'Italia, unità per 1 euro")
    source_url: str | None


class IvafeOut(BaseModel):
    year: int
    country: str = Field(description="Stato in cui il prodotto è detenuto")
    privileged_tax_state: bool = Field(
        description="Stato nell'elenco del D.M. 4/5/1999 alla fine della detenzione"
    )
    held_from: date
    held_to: date
    days: int = Field(description="Giorni di detenzione, primo e ultimo compresi")
    year_days: int
    share: Decimal = Field(description="Quota di possesso (1 = 100%)")
    value: Decimal = Field(description="Valore di mercato in valuta, come indicato")
    fx: IvafeFxOut | None = Field(description="null per valori già in euro")
    value_eur: Decimal
    taxable_eur: Decimal = Field(description="Controvalore per quota e giorni")
    rate: RateOut
    tax: Decimal = Field(description="IVAFE al centesimo")
    tax_rounded: Decimal = Field(description="IVAFE arrotondata all'euro, come in dichiarazione")
    notes: list[str]
