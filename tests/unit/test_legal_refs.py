"""Riferimenti normativi prima e dopo il 1° gennaio 2027 (nuovi testi unici)."""

from __future__ import annotations

from datetime import date

import pytest

from app.domain.funds import loss_note
from app.domain.legal_refs import LAW_REFS, law_ref
from app.domain.tax_engine import UCITS, classify_capital_income, classify_fund

LAST_OLD = date(2026, 12, 31)
FIRST_NEW = date(2027, 1, 1)


def test_switch_on_first_of_january_2027() -> None:
    assert law_ref("OICR_INCOME", LAST_OLD) == "TUIR art. 44, c. 1, lett. g"
    assert law_ref("OICR_INCOME", FIRST_NEW) == "D.Lgs. 117/2026, art. 46, c. 1, lett. h"
    assert law_ref("FOREIGN_DIVIDEND_WITHHOLDING", FIRST_NEW) == "D.Lgs. 33/2025, art. 55, c. 6 e 7"


def test_every_key_changes() -> None:
    for key, (old, new) in LAW_REFS.items():
        assert old != new, key
        assert "2026" in new or "2025" in new, key


def test_unknown_key() -> None:
    with pytest.raises(KeyError):
        law_ref("NON_ESISTE", FIRST_NEW)


def test_fund_reason_cites_new_codes_from_2027() -> None:
    assert "TUIR art. 44" in classify_fund(UCITS).reason  # senza data: fino al 2026
    assert "art. 46, c. 1, lett. h" in classify_fund(UCITS, FIRST_NEW).reason
    us = classify_fund("NON_UCITS_UNSUPERVISED", FIRST_NEW)
    assert "D.Lgs. 33/2025, art. 59, c. 9 e 10" in us.reason


def test_supranational_reason_by_date() -> None:
    kwargs = dict(
        instrument_class="BOND",
        issuer_type="SUPRANATIONAL",
        issuer_country=None,
        issuer_whitelisted=None,
        issuer_intl_org_ratified_it=True,
    )
    assert "13-bis" in classify_capital_income(on=LAST_OLD, **kwargs).reason  # type: ignore[arg-type]
    new = classify_capital_income(on=FIRST_NEW, **kwargs).reason  # type: ignore[arg-type]
    assert "D.Lgs. 117/2026, art. 46, c. 4" in new and "13-bis" not in new


def test_loss_note_by_date() -> None:
    assert "c-ter" in loss_note(LAST_OLD)
    new = loss_note(FIRST_NEW)
    assert "art. 76, c. 1, lett. f" in new and "art. 77, c. 6" in new
