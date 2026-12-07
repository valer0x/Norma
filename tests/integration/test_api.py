"""L'API completa contro PostgreSQL, caricato con il dataset reale di data/."""

from __future__ import annotations

from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_conn
from app.main import create_app
from scripts.sync_db import sync
from scripts.validate_data import Dataset, load_and_validate

DATA = Path(__file__).resolve().parents[2] / "data"
BTP = "IT0005671273"  # BTP 2,85% 01/02/2031
CCTEU = "IT0005652828"


@cache
def real_dataset() -> Dataset:
    """Il dataset reale si valida una volta sola: con i cambi sono decine di migliaia di righe."""
    dataset, issues = load_and_validate(DATA)
    assert not [i for i in issues if i.level == "error"]
    return dataset


@pytest.fixture
def client(conn: Any) -> Iterator[TestClient]:
    sync(conn, real_dataset())

    def same_transaction() -> Iterator[Any]:
        yield conn  # l'API vede i dati appena sincronizzati, non ancora committati

    app = create_app()
    app.dependency_overrides[get_conn] = same_transaction
    with TestClient(app) as c:
        yield c


def test_italian_btp_at_a_date(client: TestClient) -> None:
    body = client.get(f"/api/v1/instruments/{BTP}", params={"date": "2026-06-15"}).json()
    assert body["issuer"]["code"] == "IT_REPUBBLICA"
    assert body["outstanding"] is True
    assert body["tax"]["regime"] == "REDUCED_GOVT"
    assert body["tax"]["capital_income"]["rate"] == "0.125"  # stringa, mai float
    assert body["tax"]["capital_gain"]["rate"] == "0.125"
    assert body["current_coupon"] == {
        "accrual_start": "2026-02-01",
        "accrual_end": "2026-08-01",
        "payment_date": "2026-08-01",
        "annual_rate": "0.0285",
        "gross_amount_per_100": "1.425",
        "status": "PAID",
    }


def test_short_first_coupon(client: TestClient) -> None:
    body = client.get(f"/api/v1/instruments/{BTP}", params={"date": "2025-12-01"}).json()
    assert body["current_coupon"]["gross_amount_per_100"] == "0.952582"


def test_before_issue_the_bond_is_not_outstanding(client: TestClient) -> None:
    body = client.get(f"/api/v1/instruments/{BTP}", params={"date": "2013-06-30"}).json()
    assert body["outstanding"] is False
    assert body["current_coupon"] is None
    # Il regime dei titoli di Stato valeva già: 12,5% dal 2012
    assert body["tax"]["capital_income"]["rate"] == "0.125"


def test_before_2012_rates_are_not_covered(client: TestClient) -> None:
    body = client.get(f"/api/v1/instruments/{BTP}", params={"date": "2011-06-30"}).json()
    assert body["tax"]["regime"] == "REDUCED_GOVT"
    assert body["tax"]["capital_income"] is None
    assert "nessuna aliquota registrata" in body["tax"]["note"]


def test_lowercase_isin_is_accepted(client: TestClient) -> None:
    assert client.get(f"/api/v1/instruments/{BTP.lower()}").status_code == 200


def test_unknown_isin_is_404_problem(client: TestClient) -> None:
    response = client.get("/api/v1/instruments/US0378331005")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"] == "urn:norma:problem:instrument-not-found"


def test_csv_for_google_sheets(client: TestClient) -> None:
    response = client.get(
        f"/api/v1/instruments/{BTP}", params={"date": "2026-06-15", "format": "csv"}
    )
    assert response.headers["content-type"].startswith("text/csv")
    header, row = response.text.strip().split("\n")
    record = dict(zip(header.split(","), row.split(","), strict=True))
    assert record["isin"] == BTP
    assert record["capital_income_rate"] == "0.125"
    assert record["current_coupon_payment_date"] == "2026-08-01"

    no_header = client.get(
        f"/api/v1/instruments/{BTP}",
        params={"date": "2026-06-15", "format": "csv", "header": "false"},
    )
    assert no_header.text.strip() == row


def test_cash_flows(client: TestClient) -> None:
    flows = client.get(f"/api/v1/instruments/{CCTEU}/cash-flows").json()
    assert [f["gross_amount_per_100"] for f in flows] == ["1.674", "1.594", "1.773"]


@pytest.mark.parametrize(
    ("day", "rate"),
    [("2013-06-30", "0.2"), ("2014-06-30", "0.2"), ("2014-07-01", "0.26"), ("2026-01-01", "0.26")],
)
def test_tax_rules_time_travel(client: TestClient, day: str, rate: str) -> None:
    rules = client.get(
        "/api/v1/tax-rules", params={"date": day, "tax_type": "CAPITAL_INCOME"}
    ).json()
    standard = [r for r in rules if r["regime_code"] == "STANDARD"]
    assert [r["rate"] for r in standard] == [rate]


def test_stamp_duty_cap_by_taxpayer_type(client: TestClient) -> None:
    rules = client.get(
        "/api/v1/tax-rules", params={"date": "2013-06-30", "tax_type": "STAMP_DUTY"}
    ).json()
    caps = {r["taxpayer_type"]: r["max_amount"] for r in rules}
    assert caps == {"NATURAL_PERSON": None, "LEGAL_ENTITY": "4500"}


# --- cambi BCE (valori pubblicati dalla BCE, data/fx/ECB_REFERENCE) ----------


def test_fx_rate_on_a_business_day(client: TestClient) -> None:
    body = client.get("/api/v1/fx/USD", params={"date": "2025-12-31"}).json()
    assert body["rate_date"] == "2025-12-31"
    assert body["units_per_eur"] == "1.175"  # stringa, mai float
    assert body["source_url"].startswith("https://www.ecb.europa.eu/")


@pytest.mark.parametrize(
    ("day", "rate_date"),
    [
        ("2026-01-03", "2026-01-02"),  # sabato: vale il venerdì
        ("2025-04-21", "2025-04-17"),  # Lunedì dell'Angelo: vale il giovedì prima di Pasqua
    ],
)
def test_fx_rate_on_closing_days_uses_last_publication(
    client: TestClient, day: str, rate_date: str
) -> None:
    body = client.get("/api/v1/fx/usd", params={"date": day}).json()
    assert body["rate_date"] == rate_date


def test_fx_rate_before_coverage_is_404(client: TestClient) -> None:
    response = client.get("/api/v1/fx/USD", params={"date": "2011-12-31"})
    assert response.status_code == 404
    assert response.json()["type"] == "urn:norma:problem:fx-rate-not-found"


def test_fx_rate_for_uncovered_currency_is_404(client: TestClient) -> None:
    assert client.get("/api/v1/fx/XAU", params={"date": "2025-12-31"}).status_code == 404


def test_fx_rate_csv(client: TestClient) -> None:
    response = client.get(
        "/api/v1/fx/USD", params={"date": "2026-01-03", "format": "csv", "header": "false"}
    )
    assert response.text.strip() == "USD,2026-01-03,2026-01-02,1.1721"


# --- titoli esteri ------------------------------------------------------------


def test_white_list_government_bond_is_reduced(client: TestClient) -> None:
    body = client.get("/api/v1/instruments/DE000BU2Z031", params={"date": "2026-06-15"}).json()
    assert body["issuer"] == {
        "code": "DE_BUND",
        "name": "Bundesrepublik Deutschland (Finanzagentur)",
        "type": "SOVEREIGN",
        "country": "DE",
    }
    assert body["tax"]["regime"] == "REDUCED_GOVT"
    assert "White List" in body["tax"]["reason"]
    assert body["tax"]["capital_income"]["rate"] == "0.125"


def test_spanish_bond_is_reduced(client: TestClient) -> None:
    body = client.get("/api/v1/instruments/ES0000012P33", params={"date": "2026-01-15"}).json()
    assert body["tax"]["regime"] == "REDUCED_GOVT"


def test_before_the_white_list_existed_the_answer_is_unknown(client: TestClient) -> None:
    """Prima del D.M. 4/9/1996 (G.U. 19/9/1996) la lista non è ricostruita: niente risposta."""
    body = client.get("/api/v1/instruments/DE000BU2Z031", params={"date": "1996-09-18"}).json()
    assert body["tax"]["regime"] is None
    assert "non ancora ricostruita" in body["tax"]["reason"]


# --- IVAFE (cambi medi mensili Banca d'Italia, elenco D.M. 4/5/1999) ----------


def ivafe(client: TestClient, **params: object) -> dict[str, Any]:
    response = client.get("/api/v1/ivafe", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_ivafe_full_year_in_dollars(client: TestClient) -> None:
    # 11.709 USD al 31/12/2025, media di dicembre 2025 = 1,1709 -> 10.000 euro al 2 per mille
    body = ivafe(client, value="11709", currency="USD", country="US", year=2025)
    assert body["fx"]["month"] == "2025-12-01"
    assert body["fx"]["units_per_eur"] == "1.1709"
    assert body["value_eur"] == "10000.00"
    assert body["privileged_tax_state"] is False
    assert body["rate"]["rate"] == "0.002"
    assert (body["tax"], body["tax_rounded"]) == ("20.00", "20")


def test_ivafe_privileged_state_from_2024(client: TestClient) -> None:
    body = ivafe(client, value="10000", country="PA", year=2025)
    assert body["privileged_tax_state"] is True
    assert body["rate"]["rate"] == "0.004"
    assert body["tax"] == "40.00"
    # Prima del 2024 il 4 per mille non esisteva: aliquota ordinaria
    assert ivafe(client, value="10000", country="PA", year=2023)["tax"] == "20.00"


def test_ivafe_switzerland_left_the_list_in_2024(client: TestClient) -> None:
    body = ivafe(client, value="10000", currency="CHF", country="CH", year=2024)
    assert body["privileged_tax_state"] is False
    assert body["rate"]["rate"] == "0.002"


def test_ivafe_sale_during_the_year_uses_the_sale_month(client: TestClient) -> None:
    body = ivafe(client, value="11516", currency="USD", country="US", year=2025,
                 held_to="2025-06-30")  # fmt: skip
    assert body["fx"]["month"] == "2025-06-01"
    assert body["value_eur"] == "10000.00"
    assert body["days"] == 181
    assert body["tax"] == "9.92"  # 10.000 x 181/365 x 2 per mille


def test_monthly_average_via_fx_endpoint(client: TestClient) -> None:
    body = client.get(
        "/api/v1/fx/USD", params={"date": "2025-12-31", "rate_type": "BDI_MONTHLY_AVG"}
    ).json()
    assert (body["rate_date"], body["units_per_eur"]) == ("2025-12-01", "1.1709")
