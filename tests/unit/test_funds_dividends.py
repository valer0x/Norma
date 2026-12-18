"""ETF e fondi (app/domain/funds.py) e dividendi esteri (app/domain/dividends.py)."""

from datetime import date
from decimal import Decimal

import pytest

from app.domain.dividends import foreign_dividend
from app.domain.funds import FundInputError, fund_income, govt_taxable_fraction
from app.domain.tax_engine import (
    IRPEF_ORDINARY,
    NON_UCITS_SUPERVISED,
    NON_UCITS_UNSUPERVISED,
    STANDARD,
    UCITS,
    classify_capital_income,
)

D = Decimal
ON = date(2026, 6, 15)
RATE = D("0.26")


# --- classificazione --------------------------------------------------------------


@pytest.mark.parametrize(
    ("fund_regime", "regime"),
    [
        (UCITS, STANDARD),
        (NON_UCITS_SUPERVISED, STANDARD),
        (NON_UCITS_UNSUPERVISED, IRPEF_ORDINARY),
        (None, None),
    ],
)
def test_etf_regime_follows_fund_regime(fund_regime: str | None, regime: str | None) -> None:
    result = classify_capital_income(
        instrument_class="ETF",
        issuer_type="FUND_MANAGER",
        issuer_country="IE",
        issuer_whitelisted=True,
        on=ON,
        fund_regime=fund_regime,
    )
    assert result.regime == regime


def test_etc_is_still_not_supported() -> None:
    result = classify_capital_income(
        instrument_class="ETC",
        issuer_type="ETP_VEHICLE",
        issuer_country="IE",
        issuer_whitelisted=True,
        on=ON,
        fund_regime=UCITS,
    )
    assert result.regime is None


# --- proventi di fondi ------------------------------------------------------------


def test_equity_etf_gain_is_taxed_at_26_percent() -> None:
    r = fund_income(
        amount=D("1000"), fund_regime=UCITS, govt_bond_share=D(0), on=ON, standard_rate=RATE
    )
    assert (r.kind, r.taxable, r.tax, r.net) == ("INCOME", D("1000.00"), D("260.00"), D("740.00"))


def test_govt_bond_share_is_taxable_at_48_08_percent() -> None:
    # 40% in titoli di Stato: base = 600 + 400 * 0,4808 = 792,32; imposta 206,00
    r = fund_income(
        amount=D("1000"), fund_regime=UCITS, govt_bond_share=D("0.4"), on=ON, standard_rate=RATE
    )
    assert r.taxable == D("792.32")
    assert r.tax == D("206.00")
    assert r.govt_taxable_fraction == D("0.4808")


def test_all_govt_bond_fund_is_effectively_12_5_percent() -> None:
    r = fund_income(
        amount=D("1000"), fund_regime=UCITS, govt_bond_share=D(1), on=ON, standard_rate=RATE
    )
    assert r.tax == D("125.01")  # 1000 * 0,4808 * 26% = 125,008


def test_before_july_2014_the_fraction_was_62_5_percent() -> None:
    assert govt_taxable_fraction(date(2014, 6, 30)) == D("0.625")
    assert govt_taxable_fraction(date(2014, 7, 1)) == D("0.4808")
    assert govt_taxable_fraction(date(2011, 12, 31)) is None
    r = fund_income(
        amount=D("1000"),
        fund_regime=UCITS,
        govt_bond_share=D(1),
        on=date(2013, 5, 1),
        standard_rate=D("0.20"),
    )
    assert r.tax == D("125.00")


def test_loss_is_a_different_income_category() -> None:
    r = fund_income(
        amount=D("-500"), fund_regime=UCITS, govt_bond_share=D("0.4"), on=ON, standard_rate=RATE
    )
    assert r.kind == "LOSS"
    assert r.tax is None
    assert r.deductible_loss == D("396.16")  # 300 + 200 * 0,4808
    assert "non con i guadagni di ETF" in r.notes[0]


def test_unsupervised_fund_goes_to_irpef() -> None:
    r = fund_income(
        amount=D("1000"),
        fund_regime=NON_UCITS_UNSUPERVISED,
        govt_bond_share=D("0.5"),
        on=ON,
        standard_rate=RATE,
    )
    assert (r.kind, r.taxable, r.tax, r.govt_bond_share) == ("INCOME", D("1000"), None, None)
    assert "IRPEF" in r.notes[0]


def test_missing_govt_share_is_an_error_not_a_guess() -> None:
    with pytest.raises(FundInputError) as info:
        fund_income(
            amount=D("1000"), fund_regime=UCITS, govt_bond_share=None, on=ON, standard_rate=RATE
        )
    assert info.value.code == "govt-share-required"


def test_events_before_2012_are_not_covered() -> None:
    with pytest.raises(FundInputError) as info:
        fund_income(
            amount=D("1"),
            fund_regime=UCITS,
            govt_bond_share=D(0),
            on=date(2011, 12, 31),
            standard_rate=D("0.20"),
        )
    assert info.value.code == "date-not-covered"


# --- dividendi esteri -------------------------------------------------------------


def test_us_dividend_with_w8ben_through_italian_broker() -> None:
    r = foreign_dividend(
        gross=D("100"),
        statutory_rate=D("0.30"),
        treaty_rate=D("0.15"),
        italian_rate=RATE,
        treaty_at_source=True,
    )
    assert (r.foreign_tax, r.italian_base, r.italian_tax, r.net) == (
        D("15.00"),
        D("85.00"),
        D("22.10"),
        D("62.90"),
    )
    assert r.refundable_abroad == D("0.00")
    assert r.total_tax_rate == D("0.3710")


def test_swiss_dividend_statutory_withholding_and_refund() -> None:
    r = foreign_dividend(
        gross=D("100"), statutory_rate=D("0.35"), treaty_rate=D("0.15"), italian_rate=RATE
    )
    assert (r.foreign_tax, r.italian_tax, r.net, r.refundable_abroad) == (
        D("35.00"),
        D("16.90"),
        D("48.10"),
        D("20.00"),
    )


def test_without_italian_intermediary_base_is_gross() -> None:
    r = foreign_dividend(
        gross=D("100"),
        statutory_rate=D("0.30"),
        treaty_rate=D("0.15"),
        italian_rate=RATE,
        treaty_at_source=True,
        intermediary=False,
    )
    assert (r.italian_base, r.italian_tax, r.net) == (D("100.00"), D("26.00"), D("59.00"))


def test_lower_domestic_rate_wins_over_treaty() -> None:
    # Francia: 12,8% interno, convenzione 15%: si applica il 12,8%, nulla da recuperare
    r = foreign_dividend(
        gross=D("100"), statutory_rate=D("0.128"), treaty_rate=D("0.15"), italian_rate=RATE
    )
    assert (r.treaty_max_rate, r.foreign_tax, r.refundable_abroad) == (
        D("0.128"),
        D("12.80"),
        D("0.00"),
    )


def test_no_withholding_country() -> None:
    r = foreign_dividend(gross=D("100"), statutory_rate=D(0), treaty_rate=None, italian_rate=RATE)
    assert (r.foreign_tax, r.italian_tax, r.net) == (D("0.00"), D("26.00"), D("74.00"))
