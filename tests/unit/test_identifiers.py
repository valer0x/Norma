import pytest

from app.domain.isin import is_valid_isin, isin_check_digit
from app.domain.lei import is_valid_lei


@pytest.mark.parametrize(
    "isin",
    [
        "US0378331005",  # Apple
        "AU0000XVGZA3",  # esempio classico con lettere nel payload
        "DE0005140008",  # Deutsche Bank
        "GB0002634946",  # BAE Systems
    ],
)
def test_valid_isins(isin: str) -> None:
    assert is_valid_isin(isin)


@pytest.mark.parametrize(
    "isin",
    [
        "US0378331006",  # check digit errato
        "us0378331005",  # minuscolo
        "US037833100",  # troppo corto
        "US03783310055",  # troppo lungo
        "1S0378331005",  # prefisso paese non alfabetico
        "US037833100A",  # check digit non numerico
        "",
    ],
)
def test_invalid_isins(isin: str) -> None:
    assert not is_valid_isin(isin)


def test_every_wrong_check_digit_is_rejected() -> None:
    payload = "US037833100"
    good = isin_check_digit(payload)
    for digit in range(10):
        assert is_valid_isin(f"{payload}{digit}") == (digit == good)


def test_check_digit_rejects_bad_payload() -> None:
    with pytest.raises(ValueError):
        isin_check_digit("us037833100")


@pytest.mark.parametrize("lei", ["5493001KJTIIGC8Y1R12", "7LTWFZYICNSX8D621K86"])
def test_valid_leis(lei: str) -> None:
    assert is_valid_lei(lei)


@pytest.mark.parametrize(
    "lei",
    [
        "5493001KJTIIGC8Y1R13",  # check digit errato
        "5493001kjtiigc8y1r12",  # minuscolo
        "5493001KJTIIGC8Y1R1",  # troppo corto
        "5493001KJTIIGC8Y1RAB",  # check digit non numerici
        "",
    ],
)
def test_invalid_leis(lei: str) -> None:
    assert not is_valid_lei(lei)
