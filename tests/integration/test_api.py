"""L'API completa contro PostgreSQL, caricato con il dataset reale di data/."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.db import get_conn
from app.main import create_app
from scripts.sync_db import sync
from scripts.validate_data import load_and_validate

DATA = Path(__file__).resolve().parents[2] / "data"
BTP = "IT0005671273"  # BTP 2,85% 01/02/2031
CCTEU = "IT0005652828"


@pytest.fixture
def client(conn: Any) -> Iterator[TestClient]:
    dataset, issues = load_and_validate(DATA)
    assert not [i for i in issues if i.level == "error"]
    sync(conn, dataset)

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
