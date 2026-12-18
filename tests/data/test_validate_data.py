"""Test del validatore: un dataset minimo valido, poi una rottura alla volta."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from scripts.validate_data import Issue, main, validate

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "minimal_valid"
SCHEMAS = ROOT / "data" / "_schemas"
COUPONS = "coupons/IT/IT000TEST015.csv"
INSTRUMENTS = "instruments/govt_it/test.csv"


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    target = tmp_path / "data"
    shutil.copytree(FIXTURE, target)
    shutil.copytree(SCHEMAS, target / "_schemas")
    return target


def errors(data_dir: Path) -> list[Issue]:
    return [i for i in validate(data_dir) if i.level == "error"]


def replace(data_dir: Path, rel: str, old: str, new: str) -> None:
    path = data_dir / rel
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} non trovato in {rel}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def append(data_dir: Path, rel: str, text: str) -> None:
    with (data_dir / rel).open("a", encoding="utf-8") as f:
        f.write(text)


def assert_single_error(data_dir: Path, *fragments: str) -> Issue:
    found = errors(data_dir)
    assert len(found) == 1, "\n".join(i.as_text() for i in found)
    for fragment in fragments:
        assert fragment in found[0].message, found[0].as_text()
    return found[0]


# ---------------------------------------------------------------------------


def test_minimal_dataset_is_valid(data_dir: Path) -> None:
    assert validate(data_dir) == []


def test_repository_dataset_is_valid() -> None:
    found = errors(ROOT / "data")
    assert found == [], "\n".join(i.as_text() for i in found)


def test_cli_exit_codes(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--data-dir", str(data_dir)]) == 0
    replace(data_dir, INSTRUMENTS, "IT000TEST015", "IT000TEST016")
    assert main(["--data-dir", str(data_dir), "--format", "github"]) == 1
    assert "::error file=" in capsys.readouterr().out


# --- identificativi --------------------------------------------------------


def test_invalid_isin_check_digit(data_dir: Path) -> None:
    replace(data_dir, INSTRUMENTS, "IT000TEST023", "IT000TEST024")
    issue = assert_single_error(data_dir, "IT000TEST024", "check digit")
    assert issue.line == 3


def test_invalid_lei(data_dir: Path) -> None:
    replace(
        data_dir, "issuers/issuers.csv", "TEST_SOVEREIGN,,", "TEST_SOVEREIGN,5493001KJTIIGC8Y1R13,"
    )
    assert_single_error(data_dir, "LEI", "check digit")


def test_coupon_file_must_match_an_instrument(data_dir: Path) -> None:
    (data_dir / COUPONS).rename(data_dir / "coupons/IT/IT000TEST023.csv")
    found = errors(data_dir)
    # IT000TEST023 è un CCTeu con altre date: emergono anche le incoerenze di calendario
    assert any("coupons/IT/IT000TEST023.csv" in i.file for i in found)
    (data_dir / "coupons/IT/IT000TEST023.csv").rename(data_dir / "coupons/IT/IT000TEST031.csv")
    assert any("non presente in data/instruments/" in i.message for i in errors(data_dir))


def test_duplicate_isin_across_files(data_dir: Path) -> None:
    lines = (data_dir / INSTRUMENTS).read_text(encoding="utf-8").splitlines()
    (data_dir / "instruments/govt_it/other.csv").write_text(
        "\n".join([lines[0], lines[1]]) + "\n", encoding="utf-8"
    )
    assert_single_error(data_dir, "ISIN duplicato")


# --- struttura e formati ---------------------------------------------------


def test_unknown_file_is_rejected(data_dir: Path) -> None:
    (data_dir / "fiscal/notes.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    assert_single_error(data_dir, "file non riconosciuto")


def test_float_rate_in_yaml_is_rejected(data_dir: Path) -> None:
    replace(data_dir, "fiscal/tax_rules.yaml", 'rate: "0.26"', "rate: 0.26")
    assert_single_error(data_dir, "rate", "tra virgolette")


def test_impossible_date(data_dir: Path) -> None:
    replace(data_dir, "fiscal/countries_whitelist.csv", "1996-09-04", "1996-02-30")
    assert_single_error(data_dir, "data inesistente")


def test_unknown_enum_value(data_dir: Path) -> None:
    replace(data_dir, INSTRUMENTS, ",FIXED,", ",FISSO,")
    found = errors(data_dir)
    assert any("coupon_type" in i.message for i in found)


def test_wrong_column_count(data_dir: Path) -> None:
    append(data_dir, "reference/countries.csv", "FR,Francia\n")
    assert_single_error(data_dir, "attese 3 colonne")


def test_utf8_bom_is_rejected(data_dir: Path) -> None:
    path = data_dir / "reference/countries.csv"
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    assert_single_error(data_dir, "BOM")


# --- integrità referenziale ------------------------------------------------


def test_missing_source(data_dir: Path) -> None:
    replace(data_dir, "fiscal/countries_whitelist.csv", "TEST_SOURCE", "MISSING_SOURCE")
    assert_single_error(data_dir, "MISSING_SOURCE", "non definito")


def test_missing_country(data_dir: Path) -> None:
    replace(data_dir, "fiscal/countries_whitelist.csv", "DE,", "FR,")
    assert_single_error(data_dir, "'FR'", "non definito")


def test_missing_issuer(data_dir: Path) -> None:
    replace(data_dir, INSTRUMENTS, "BTP,TEST_SOVEREIGN", "BTP,NOBODY")
    assert_single_error(data_dir, "emittente 'NOBODY'")


# --- SCD Type 2 ------------------------------------------------------------


def test_scd2_overlap_with_open_version(data_dir: Path) -> None:
    replace(data_dir, "fiscal/tax_rules.yaml", "valid_to: 2014-07-01", "valid_to: null")
    issue = assert_single_error(data_dir, "si sovrappone", "valid_to = 2014-07-01")
    assert issue.file.endswith("tax_rules.yaml")


def test_scd2_partial_overlap(data_dir: Path) -> None:
    replace(data_dir, "fiscal/tax_rules.yaml", "valid_to: 2014-07-01", "valid_to: 2014-08-01")
    assert_single_error(data_dir, "si sovrappone")


def test_scd2_adjacent_versions_do_not_overlap(data_dir: Path) -> None:
    # [2012-01-01, 2014-07-01) e [2014-07-01, ∞) si toccano ma non si sovrappongono
    assert errors(data_dir) == []


def test_scd2_inverted_range(data_dir: Path) -> None:
    replace(data_dir, "fiscal/tax_rules.yaml", "valid_to: 2014-07-01", "valid_to: 2011-01-01")
    assert_single_error(data_dir, "deve essere successivo a valid_from")


def test_scd2_duplicate_version(data_dir: Path) -> None:
    append(
        data_dir, "fiscal/countries_whitelist.csv", "DE,IT_WHITE_LIST,1996-09-04,,TEST_SOURCE,\n"
    )
    found = errors(data_dir)
    assert any("duplicato" in i.message for i in found)


# --- copertura delle liste -------------------------------------------------

LIST_COVERAGE = "fiscal/list_coverage.yaml"


def test_list_without_coverage_is_a_warning(data_dir: Path) -> None:
    (data_dir / LIST_COVERAGE).write_text("[]\n", encoding="utf-8")
    issues = validate(data_dir)
    assert [i.level for i in issues] == ["warning"]
    assert "senza voce in fiscal/list_coverage.yaml" in issues[0].message


def test_list_coverage_needs_a_known_source(data_dir: Path) -> None:
    replace(data_dir, LIST_COVERAGE, "TEST_SOURCE", "MISSING_SOURCE")
    assert_single_error(data_dir, "MISSING_SOURCE", "non definito")


def test_list_coverage_duplicate_list(data_dir: Path) -> None:
    append(data_dir, LIST_COVERAGE, '- list_code: IT_WHITE_LIST\n  known_from: "2017-01-01"\n'
           "  source_id: TEST_SOURCE\n")  # fmt: skip
    assert_single_error(data_dir, "list_code duplicato")


def test_list_coverage_impossible_date(data_dir: Path) -> None:
    replace(data_dir, LIST_COVERAGE, "1996-09-04", "1996-09-31")
    assert_single_error(data_dir, "known_from", "data inesistente")


def test_rate_must_be_a_fraction(data_dir: Path) -> None:
    replace(data_dir, "fiscal/tax_rules.yaml", 'rate: "0.26"', 'rate: "26"')
    assert_single_error(data_dir, "fuori da [0, 1]")


# --- termini obbligazionari ------------------------------------------------


def test_maturity_before_issue(data_dir: Path) -> None:
    replace(data_dir, INSTRUMENTS, "2024-04-15,2030-04-15", "2024-04-15,2020-04-15")
    assert_single_error(data_dir, "maturity_date")


def test_floating_without_series(data_dir: Path) -> None:
    replace(data_dir, INSTRUMENTS, "EURIBOR_6M,0.0080", ",0.0080")
    assert_single_error(data_dir, "floating_series obbligatoria")


# --- calendari cedolari ----------------------------------------------------


def test_coupon_gap(data_dir: Path) -> None:
    replace(data_dir, COUPONS, "COUPON,2025-03-01,2025-09-01", "COUPON,2025-04-01,2025-09-01")
    assert_single_error(data_dir, "buco nel calendario")


def test_coupon_overlap(data_dir: Path) -> None:
    replace(data_dir, COUPONS, "COUPON,2025-03-01,2025-09-01", "COUPON,2025-02-01,2025-09-01")
    assert_single_error(data_dir, "sovrapposto")


def test_paid_coupon_needs_amount(data_dir: Path) -> None:
    replace(data_dir, COUPONS, "0.03,1.5,,PAID", "0.03,,,PAID")
    assert_single_error(data_dir, "gross_amount_per_100 obbligatorio")


def test_coupon_after_maturity(data_dir: Path) -> None:
    append(
        data_dir,
        COUPONS,
        "COUPON,2026-03-01,2026-09-01,2026-09-01,,0.03,1.5,,PROJECTED,,TEST_SOURCE\n",
    )
    assert_single_error(data_dir, "oltre la scadenza")


def test_incomplete_schedule_is_a_warning(data_dir: Path) -> None:
    path = data_dir / COUPONS
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(
        "\n".join(lines[:-2]) + "\n", encoding="utf-8"
    )  # via l'ultima cedola e il rimborso
    issues = validate(data_dir)
    assert [i.level for i in issues] == ["warning"]
    assert "calendario incompleto" in issues[0].message


# --- cambi -----------------------------------------------------------------

FX_USD = "fx/ECB_REFERENCE/USD.csv"


def test_fx_zero_rate(data_dir: Path) -> None:
    replace(data_dir, FX_USD, "1.1721", "0")
    assert_single_error(data_dir, "units_per_eur deve essere positivo")


def test_fx_rate_must_be_a_plain_decimal(data_dir: Path) -> None:
    replace(data_dir, FX_USD, "1.1721", "1.1721e0")
    assert any("units_per_eur" in i.message for i in errors(data_dir))


def test_fx_duplicate_day(data_dir: Path) -> None:
    append(data_dir, FX_USD, "2026-01-02,1.1721,TEST_SOURCE\n")
    assert_single_error(data_dir, "cambio", "duplicato")


def test_fx_euro_file_is_rejected(data_dir: Path) -> None:
    (data_dir / FX_USD).rename(data_dir / "fx/ECB_REFERENCE/EUR.csv")
    assert_single_error(data_dir, "EUR non ammesso")


def test_fx_unknown_rate_type_folder(data_dir: Path) -> None:
    (data_dir / "fx/ECB_REFERENCE").rename(data_dir / "fx/ECB_DAILY")
    assert_single_error(data_dir, "cartella 'ECB_DAILY'")


def test_fx_file_name_must_be_a_currency_code(data_dir: Path) -> None:
    (data_dir / FX_USD).rename(data_dir / "fx/ECB_REFERENCE/usd.csv")
    assert_single_error(data_dir, "ISO 4217")


# --- fondi e dividendi esteri -------------------------------------------------------


def test_repository_fund_attributes_reference_etfs_only() -> None:
    found = [i for i in errors(ROOT / "data") if "fund_attributes" in i.file]
    assert found == []


def test_fund_attributes_for_a_bond_are_rejected(data_dir: Path) -> None:
    (data_dir / "fiscal" / "fund_attributes.csv").write_text(
        "isin,fund_regime,govt_bond_share,valid_from,valid_to,source_id\n"
        "IT000TEST015,UCITS,0.5,2020-01-01,,TEST_SOURCE\n",
        encoding="utf-8",
    )
    found = errors(data_dir)
    assert any("solo ETF" in i.message for i in found), found


def test_dividend_withholding_rate_out_of_range(data_dir: Path) -> None:
    (data_dir / "fiscal" / "dividend_withholding.csv").write_text(
        "country_code,valid_from,valid_to,statutory_rate,treaty_rate,statutory_source_id,"
        "treaty_source_id,notes\n"
        "IT,2018-01-01,,30,0.15,TEST_SOURCE,TEST_SOURCE,\n",
        encoding="utf-8",
    )
    messages = [i.message for i in errors(data_dir)]
    assert any("fuori da [0, 1]" in m for m in messages), messages
    assert any("non è uno Stato estero" in m for m in messages), messages
