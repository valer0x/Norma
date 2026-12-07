from datetime import date

import pytest

from scripts.fetch_bdi_fx import last_complete_month, months, parse_month
from scripts.fetch_ecb_fx import FetchError

DEC_2025 = date(2025, 12, 1)


def rate(code: str, value: str, convention: str = "C", month: int = 12) -> dict[str, object]:
    return {
        "isoCode": code,
        "avgRate": value,
        "exchangeConventionCode": convention,
        "year": 2025,
        "month": month,
    }


def test_months_across_year_end() -> None:
    assert months(date(2025, 11, 1), date(2026, 2, 1)) == [
        date(2025, 11, 1),
        date(2025, 12, 1),
        date(2026, 1, 1),
        date(2026, 2, 1),
    ]


@pytest.mark.parametrize(
    ("today", "expected"),
    [(date(2026, 12, 7), date(2026, 11, 1)), (date(2026, 1, 15), date(2025, 12, 1))],
)
def test_last_complete_month(today: date, expected: date) -> None:
    assert last_complete_month(today) == expected


def test_parse_keeps_published_strings_and_ignores_other_currencies() -> None:
    payload = {"rates": [rate("USD", "1.1709"), rate("GBP", "0.87500"), rate("AFN", "77.1")]}
    assert parse_month(DEC_2025, payload) == {"USD": "1.1709", "GBP": "0.87500"}


def test_rejects_rates_not_quoted_per_euro() -> None:
    with pytest.raises(FetchError, match="1 euro"):
        parse_month(DEC_2025, {"rates": [rate("USD", "1.17", convention="I")]})


def test_rejects_answers_for_another_month() -> None:
    with pytest.raises(FetchError, match="altro mese"):
        parse_month(DEC_2025, {"rates": [rate("USD", "1.17", month=11)]})


def test_empty_answer_means_not_yet_published() -> None:
    assert parse_month(DEC_2025, {"rates": []}) == {}
