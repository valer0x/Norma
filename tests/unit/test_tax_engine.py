from datetime import date

import pytest

from app.domain.tax_engine import REDUCED_GOVT, STANDARD, classify_capital_income


def classify(
    issuer_type: str,
    country: str | None,
    whitelisted: bool | None = False,
    on: date = date(2025, 1, 1),
    instrument_class: str = "BOND",
) -> str | None:
    return classify_capital_income(
        instrument_class=instrument_class,
        issuer_type=issuer_type,
        issuer_country=country,
        issuer_whitelisted=whitelisted,
        on=on,
    ).regime


def test_italian_government_bond_is_reduced() -> None:
    assert classify("SOVEREIGN", "IT") == REDUCED_GOVT


def test_italian_government_bond_is_reduced_even_if_italy_not_in_white_list_table() -> None:
    assert classify("SOVEREIGN", "IT", whitelisted=False) == REDUCED_GOVT


def test_foreign_government_bond_depends_on_white_list() -> None:
    assert classify("SOVEREIGN", "DE", whitelisted=True) == REDUCED_GOVT
    assert classify("SOVEREIGN", "XX", whitelisted=False) == STANDARD


@pytest.mark.parametrize(
    ("on", "expected"),
    [
        (date(2014, 6, 30), STANDARD),  # l'ultimo giorno prima dell'estensione
        (date(2014, 7, 1), REDUCED_GOVT),  # dal 1/7/2014
    ],
)
def test_white_list_sub_sovereign_reduced_only_from_july_2014(on: date, expected: str) -> None:
    assert classify("SUB_SOVEREIGN", "DE", whitelisted=True, on=on) == expected


@pytest.mark.parametrize("issuer_type", ["SOVEREIGN", "SUB_SOVEREIGN"])
def test_unknown_white_list_status_gives_no_regime(issuer_type: str) -> None:
    """Lista non ricostruita alla data: niente 26% per default, si dice che non si sa."""
    result = classify_capital_income(
        instrument_class="BOND",
        issuer_type=issuer_type,
        issuer_country="DE",
        issuer_whitelisted=None,
        on=date(2020, 1, 1),
    )
    assert result.regime is None
    assert "non ancora ricostruita" in result.reason


def test_italian_bonds_do_not_need_the_white_list() -> None:
    assert classify("SOVEREIGN", "IT", whitelisted=None) == REDUCED_GOVT


def test_non_white_list_sub_sovereign_is_standard() -> None:
    assert classify("SUB_SOVEREIGN", "XX", whitelisted=False, on=date(2020, 1, 1)) == STANDARD


@pytest.mark.parametrize("issuer_type", ["CORPORATE", "FINANCIAL"])
def test_corporate_bonds_are_standard(issuer_type: str) -> None:
    assert classify(issuer_type, "IT") == STANDARD


@pytest.mark.parametrize(
    ("issuer_type", "country", "instrument_class"),
    [
        # sovranazionali: dipende dall'accordo internazionale, non ancora verificato
        ("SUPRANATIONAL", None, "BOND"),
        ("AGENCY", "IT", "BOND"),
        ("SUB_SOVEREIGN", "IT", "BOND"),  # enti territoriali italiani: non ancora verificato
        ("FUND_MANAGER", "IE", "ETF"),
        ("ETP_VEHICLE", "IE", "ETC"),
    ],
)
def test_unverified_cases_return_no_regime(
    issuer_type: str, country: str | None, instrument_class: str
) -> None:
    result = classify_capital_income(
        instrument_class=instrument_class,
        issuer_type=issuer_type,
        issuer_country=country,
        issuer_whitelisted=True,
        on=date(2025, 1, 1),
    )
    assert result.regime is None
    assert "non ancora" in result.reason


@pytest.mark.parametrize("on", [date(2012, 1, 1), date(2026, 12, 31), date(2027, 1, 1)])
def test_ratified_international_organisation_is_reduced(on: date) -> None:
    """Equiparati ai titoli di Stato: D.Lgs. 461/1997 art. 12 c. 13-bis, dal 2027 TUIR art. 46."""
    result = classify_capital_income(
        instrument_class="BOND",
        issuer_type="SUPRANATIONAL",
        issuer_country=None,
        issuer_whitelisted=None,  # la White List non conta per gli organismi internazionali
        on=on,
        issuer_intl_org_ratified_it=True,
    )
    assert result.regime == REDUCED_GOVT
    expected = "13-bis" if on < date(2027, 1, 1) else "D.Lgs. 117/2026, art. 46, c. 4"
    assert expected in result.reason
