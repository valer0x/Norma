from datetime import date
from decimal import Decimal

import pytest

from app.domain.ivafe import IvafeInputError, compute, fx_month_for, holding_period

D = Decimal


def tax(value: str, rate: str = "0.002", fx: str = "1", share: str = "1", **period: date) -> D:
    p = holding_period(2025, period.get("held_from"), period.get("held_to"))
    return compute(value=D(value), units_per_eur=D(fx), share=D(share), period=p, rate=D(rate)).tax


def test_full_year_in_euro() -> None:
    assert tax("10000") == D("20.00")


def test_conversion_with_monthly_average() -> None:
    # 11.709 USD con media di dicembre 2025 = 1,1709 -> 10.000 euro
    assert tax("11709", fx="1.1709") == D("20.00")


def test_leap_year_full_holding_is_100_percent() -> None:
    p = holding_period(2024, None, None)
    assert (p.days, p.year_days) == (366, 366)
    r = compute(value=D("10000"), units_per_eur=D(1), share=D(1), period=p, rate=D("0.004"))
    assert r.tax == D("40.00")


def test_days_and_share_pro_rata() -> None:
    # 1/1 - 1/7/2025: 182 giorni su 365, quota 50%
    assert tax("10000", share="0.5", held_to=date(2025, 7, 1)) == D("4.99")


def test_rounding_to_euro_half_up() -> None:
    p = holding_period(2025, None, None)
    r = compute(value=D("1250"), units_per_eur=D(1), share=D(1), period=p, rate=D("0.002"))
    assert (r.tax, r.tax_rounded) == (D("2.50"), D("3"))


def test_fx_month_is_the_month_of_valuation() -> None:
    assert fx_month_for(holding_period(2025, None, None)) == date(2025, 12, 1)
    assert fx_month_for(holding_period(2025, None, date(2025, 6, 18))) == date(2025, 6, 1)


@pytest.mark.parametrize(
    ("year", "held_from", "held_to"),
    [
        (2025, date(2024, 12, 1), None),  # fuori dall'anno
        (2025, date(2025, 6, 1), date(2025, 5, 1)),  # fine prima dell'inizio
        (2012, None, None),  # cambio medio annuale: non coperto
    ],
)
def test_invalid_periods(year: int, held_from: date | None, held_to: date | None) -> None:
    with pytest.raises(IvafeInputError):
        holding_period(year, held_from, held_to)


def test_invalid_share() -> None:
    p = holding_period(2025, None, None)
    with pytest.raises(IvafeInputError):
        compute(value=D(1), units_per_eur=D(1), share=D("1.5"), period=p, rate=D("0.002"))
