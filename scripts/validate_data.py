"""Validazione del dataset Data-as-Code in data/.

Eseguito in CI su ogni Pull Request che tocca data/**. Fallisce (exit 1) se
trova anche un solo errore. Controlli:

1. struttura: ogni file è riconosciuto e ogni riga rispetta il suo JSON Schema
   (data/_schemas/*.schema.json);
2. identificativi: check digit ISIN (Luhn) e LEI (MOD 97-10), chiavi univoche;
3. integrità referenziale tra file (fonti, paesi, emittenti, serie, ISIN);
4. SCD Type 2: intervalli [valid_from, valid_to) coerenti e non sovrapposti;
5. coerenza dei termini obbligazionari (gli stessi CHECK di supabase/migrations);
6. calendari cedolari: periodi contigui, dentro la vita del titolo, importi
   presenti quando la cedola è fissata.

Nessun valore numerico passa mai per float: le cifre restano stringhe e
vengono convertite in Decimal solo per i confronti.

Uso:
    python scripts/validate_data.py [--data-dir data] [--format text|github]
"""

from __future__ import annotations

import argparse
import csv
import io
import itertools
import json
import os
import re
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

if __package__ in (None, ""):  # esecuzione diretta: python scripts/validate_data.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.domain.isin import is_valid_isin
from app.domain.lei import is_valid_lei

Row = dict[str, Any]

BOND_LIKE = {"BOND", "ETN"}


# ---------------------------------------------------------------------------
# Segnalazioni
# ---------------------------------------------------------------------------
@dataclass(frozen=True, order=True)
class Issue:
    file: str
    line: int
    message: str
    level: str = "error"  # "error" | "warning"

    def as_text(self) -> str:
        return f"{self.level.upper()} {self.file}:{self.line}: {self.message}"

    def as_github(self) -> str:
        # https://docs.github.com/actions/reference/workflow-commands-for-github-actions
        msg = self.message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return f"::{self.level} file={self.file},line={self.line}::{msg}"


@dataclass
class Record:
    """Una riga di dati con la sua posizione nel file sorgente."""

    file: str
    line: int
    data: Row


# ---------------------------------------------------------------------------
# Caricamento
# ---------------------------------------------------------------------------
class _LineLoader(yaml.SafeLoader):
    """SafeLoader che conserva le date come stringhe e annota la riga di ogni mapping."""


# Le date restano stringhe (validate da JSON Schema + date.fromisoformat), come nei CSV.
_LineLoader.yaml_implicit_resolvers = {
    key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def _construct_mapping(loader: _LineLoader, node: yaml.MappingNode) -> Row:
    mapping: Row = {str(k): v for k, v in loader.construct_mapping(node, deep=True).items()}
    mapping["__line__"] = node.start_mark.line + 1
    return mapping


_LineLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _load_yaml_list(path: Path, rel: str, issues: list[Issue]) -> list[Record]:
    try:
        content = yaml.load(path.read_text(encoding="utf-8"), Loader=_LineLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else 1
        issues.append(Issue(rel, line, f"YAML non valido: {exc}"))
        return []
    if content is None:
        return []
    if not isinstance(content, list):
        issues.append(Issue(rel, 1, "il file deve contenere una lista di voci"))
        return []
    records: list[Record] = []
    for item in content:
        if not isinstance(item, dict):
            issues.append(Issue(rel, 1, "ogni voce deve essere un oggetto chiave: valore"))
            continue
        line = int(item.pop("__line__", 1))
        records.append(Record(rel, line, item))
    return records


def _load_csv(path: Path, rel: str, issues: list[Issue]) -> list[Record]:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        issues.append(Issue(rel, 1, "il file deve essere codificato in UTF-8"))
        return []
    if text.startswith("﻿"):
        issues.append(Issue(rel, 1, "rimuovere il BOM UTF-8 (salvare come UTF-8 senza BOM)"))
        text = text[1:]
    reader = csv.reader(text.splitlines())
    try:
        header = next(reader)
    except StopIteration:
        issues.append(Issue(rel, 1, "file CSV vuoto: serve almeno l'intestazione"))
        return []
    if len(set(header)) != len(header):
        issues.append(Issue(rel, 1, f"colonne duplicate nell'intestazione: {header}"))
        return []
    records: list[Record] = []
    for line_no, values in enumerate(reader, start=2):
        if not values or all(v == "" for v in values):
            continue
        if len(values) != len(header):
            issues.append(
                Issue(rel, line_no, f"attese {len(header)} colonne, trovate {len(values)}")
            )
            continue
        # Cella vuota = NULL; spazi ai bordi sono quasi sempre un errore di editing.
        row: Row = {}
        for col, val in zip(header, values, strict=True):
            if val != val.strip():
                issues.append(Issue(rel, line_no, f"{col}: spazi iniziali o finali in {val!r}"))
            row[col] = val.strip() or None
        records.append(Record(rel, line_no, row))
    return records


# ---------------------------------------------------------------------------
# Catalogo dei dataset
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DatasetSpec:
    name: str
    schema: str
    matches: Callable[[str], bool]
    loader: Callable[[Path, str, list[Issue]], list[Record]]


DATASETS: tuple[DatasetSpec, ...] = (
    DatasetSpec("sources", "sources", lambda p: p == "sources.yaml", _load_yaml_list),
    DatasetSpec("countries", "countries", lambda p: p == "reference/countries.csv", _load_csv),
    DatasetSpec(
        "reference_series",
        "reference_series",
        lambda p: p == "reference/reference_series.yaml",
        _load_yaml_list,
    ),
    DatasetSpec("issuers", "issuers", lambda p: p == "issuers/issuers.csv", _load_csv),
    DatasetSpec(
        "instruments",
        "instruments",
        lambda p: p.startswith("instruments/") and p.endswith(".csv"),
        _load_csv,
    ),
    DatasetSpec(
        "list_coverage",
        "list_coverage",
        lambda p: p == "fiscal/list_coverage.yaml",
        _load_yaml_list,
    ),
    DatasetSpec(
        "countries_whitelist",
        "countries_whitelist",
        lambda p: p == "fiscal/countries_whitelist.csv",
        _load_csv,
    ),
    DatasetSpec("tax_rules", "tax_rules", lambda p: p == "fiscal/tax_rules.yaml", _load_yaml_list),
    DatasetSpec(
        "fund_attributes",
        "fund_attributes",
        lambda p: p == "fiscal/fund_attributes.csv",
        _load_csv,
    ),
    DatasetSpec(
        "dividend_withholding",
        "dividend_withholding",
        lambda p: p == "fiscal/dividend_withholding.csv",
        _load_csv,
    ),
    DatasetSpec(
        "coupons",
        "coupons",
        lambda p: p.startswith("coupons/") and p.endswith(".csv"),
        _load_csv,
    ),
    DatasetSpec(
        "fx_rates",
        "fx_rates",
        lambda p: p.startswith("fx/") and p.endswith(".csv"),
        _load_csv,
    ),
)

FX_RATE_TYPES = {"ECB_REFERENCE", "BDI_DAILY", "BDI_MONTHLY_AVG"}

IGNORED_FILES = {"README.md", ".gitkeep"}


@dataclass
class Dataset:
    tables: dict[str, list[Record]]

    def get(self, name: str) -> list[Record]:
        return self.tables.get(name, [])


def load_dataset(data_dir: Path, issues: list[Issue]) -> Dataset:
    schema_dir = data_dir / "_schemas"
    validators: dict[str, Draft202012Validator] = {}
    for spec in DATASETS:
        schema_path = schema_dir / f"{spec.schema}.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validators[spec.name] = Draft202012Validator(schema)

    tables: dict[str, list[Record]] = defaultdict(list)
    for path in sorted(data_dir.rglob("*")):
        if not path.is_file():
            continue
        rel_to_data = path.relative_to(data_dir).as_posix()
        if rel_to_data.startswith("_schemas/") or path.name in IGNORED_FILES:
            continue
        rel = _display_path(path)
        matched = next((s for s in DATASETS if s.matches(rel_to_data)), None)
        if matched is None:
            issues.append(
                Issue(
                    rel,
                    1,
                    "file non riconosciuto: spostarlo in una cartella prevista o "
                    "aggiungerlo al catalogo DATASETS",
                )
            )
            continue
        for record in matched.loader(path, rel, issues):
            for err in sorted(validators[matched.name].iter_errors(record.data), key=str):
                where = ".".join(str(p) for p in err.absolute_path) or "riga"
                message = err.message
                if (
                    err.validator == "type"
                    and isinstance(err.instance, int | float)
                    and not isinstance(err.instance, bool)
                ):
                    # YAML trasforma 0.26 in float: i valori finanziari vanno tra virgolette.
                    message = (
                        f"{err.instance!r} è un numero YAML: scriverlo tra virgolette "
                        f'("{err.instance}") per non passare da un float'
                    )
                issues.append(Issue(rel, record.line, f"{where}: {message}"))
            if matched.name == "coupons":
                # L'ISIN è il nome del file: lo rendiamo esplicito sulla riga.
                record.data["isin"] = path.stem
            elif matched.name == "fx_rates":
                # fx/<TIPO>/<VALUTA>.csv
                record.data["currency"] = path.stem
                record.data["rate_type"] = path.parent.name
            tables[matched.name].append(record)
    return Dataset(dict(tables))


def _display_path(path: Path) -> str:
    """Percorso relativo alla cartella corrente se possibile (utile per le annotazioni CI)."""
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


# ---------------------------------------------------------------------------
# Helper di parsing (tolleranti: i formati sono già segnalati da JSON Schema)
# ---------------------------------------------------------------------------
def _date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _dec(value: Any) -> Decimal | None:
    if not isinstance(value, str):
        return None
    try:
        return Decimal(value)
    except ArithmeticError:
        return None


# ---------------------------------------------------------------------------
# Controlli
# ---------------------------------------------------------------------------
def check_dates_parse(ds: Dataset) -> Iterator[Issue]:
    """Il pattern AAAA-MM-GG non basta: 2023-02-30 deve essere rifiutato."""
    date_fields = (
        "published_on",
        "issue_date",
        "maturity_date",
        "valid_from",
        "valid_to",
        "accrual_start",
        "accrual_end",
        "payment_date",
        "record_date",
        "fixed_on",
        "known_from",
        "rate_date",
    )
    for records in ds.tables.values():
        for r in records:
            for field in date_fields:
                value = r.data.get(field)
                if isinstance(value, str) and _date(value) is None:
                    yield Issue(r.file, r.line, f"{field}: data inesistente {value!r}")


def check_unique(
    records: Iterable[Record], key: Callable[[Row], tuple[Any, ...] | None], label: str
) -> Iterator[Issue]:
    seen: dict[tuple[Any, ...], Record] = {}
    for r in records:
        k = key(r.data)
        if k is None or any(part is None for part in k):
            continue
        if k in seen:
            first = seen[k]
            yield Issue(
                r.file,
                r.line,
                f"{label} duplicato {k!r} (già definito in {first.file}:{first.line})",
            )
        else:
            seen[k] = r


def check_uniqueness(ds: Dataset) -> Iterator[Issue]:
    yield from check_unique(ds.get("sources"), lambda d: (d.get("source_id"),), "source_id")
    yield from check_unique(ds.get("countries"), lambda d: (d.get("country_code"),), "country_code")
    yield from check_unique(
        ds.get("reference_series"), lambda d: (d.get("series_code"),), "series_code"
    )
    yield from check_unique(ds.get("issuers"), lambda d: (d.get("issuer_code"),), "issuer_code")
    yield from check_unique(ds.get("issuers"), lambda d: (d.get("lei"),), "LEI")
    yield from check_unique(ds.get("instruments"), lambda d: (d.get("isin"),), "ISIN")
    yield from check_unique(ds.get("list_coverage"), lambda d: (d.get("list_code"),), "list_code")
    yield from check_unique(
        ds.get("countries_whitelist"),
        lambda d: (d.get("country_code"), d.get("list_code"), d.get("valid_from")),
        "versione (country_code, list_code, valid_from)",
    )
    yield from check_unique(
        ds.get("tax_rules"),
        lambda d: (
            d.get("tax_type"),
            d.get("regime_code"),
            d.get("taxpayer_type"),
            d.get("valid_from"),
        ),
        "versione (tax_type, regime_code, taxpayer_type, valid_from)",
    )
    yield from check_unique(
        ds.get("fund_attributes"),
        lambda d: (d.get("isin"), d.get("valid_from")),
        "versione (isin, valid_from)",
    )
    yield from check_unique(
        ds.get("dividend_withholding"),
        lambda d: (d.get("country_code"), d.get("valid_from")),
        "versione (country_code, valid_from)",
    )
    yield from check_unique(
        ds.get("coupons"),
        lambda d: (d.get("isin"), d.get("flow_type"), d.get("payment_date")),
        "flusso (isin, flow_type, payment_date)",
    )
    yield from check_unique(
        ds.get("fx_rates"),
        lambda d: (d.get("rate_type"), d.get("currency"), d.get("rate_date")),
        "cambio (rate_type, currency, rate_date)",
    )


def check_identifiers(ds: Dataset) -> Iterator[Issue]:
    for r in ds.get("instruments"):
        isin = r.data.get("isin")
        if isinstance(isin, str) and not is_valid_isin(isin):
            yield Issue(r.file, r.line, f"ISIN {isin!r}: formato o check digit non valido")
    for r in ds.get("issuers"):
        lei = r.data.get("lei")
        if isinstance(lei, str) and not is_valid_lei(lei):
            yield Issue(r.file, r.line, f"LEI {lei!r}: formato o check digit non valido")
    seen_files: set[str] = set()
    for r in ds.get("coupons"):
        if r.file in seen_files:
            continue
        seen_files.add(r.file)
        if not is_valid_isin(r.data["isin"]):
            yield Issue(
                r.file, 1, f"il nome del file deve essere un ISIN valido: {r.data['isin']!r}"
            )


def check_references(ds: Dataset) -> Iterator[Issue]:
    def keys(table: str, field: str) -> set[Any]:
        return {r.data.get(field) for r in ds.get(table)}

    sources = keys("sources", "source_id")
    countries = keys("countries", "country_code")
    issuers = keys("issuers", "issuer_code")
    series = keys("reference_series", "series_code")
    isins = keys("instruments", "isin")

    rules: list[tuple[str, str, set[Any], str]] = [
        ("reference_series", "source_id", sources, "fonte"),
        ("issuers", "source_id", sources, "fonte"),
        ("issuers", "country_code", countries, "paese"),
        ("instruments", "source_id", sources, "fonte"),
        ("instruments", "issuer_code", issuers, "emittente"),
        ("instruments", "floating_series", series, "serie"),
        ("instruments", "inflation_series", series, "serie"),
        ("instruments", "fund_domicile", countries, "paese"),
        ("list_coverage", "source_id", sources, "fonte"),
        ("countries_whitelist", "source_id", sources, "fonte"),
        ("countries_whitelist", "country_code", countries, "paese"),
        ("tax_rules", "source_id", sources, "fonte"),
        ("fund_attributes", "source_id", sources, "fonte"),
        ("fund_attributes", "isin", isins, "strumento"),
        ("dividend_withholding", "country_code", countries, "paese"),
        ("dividend_withholding", "statutory_source_id", sources, "fonte"),
        ("dividend_withholding", "treaty_source_id", sources, "fonte"),
        ("coupons", "source_id", sources, "fonte"),
        ("fx_rates", "source_id", sources, "fonte"),
    ]
    for table, field, valid, label in rules:
        for r in ds.get(table):
            value = r.data.get(field)
            if value is not None and value not in valid:
                yield Issue(r.file, r.line, f"{field}: {label} {value!r} non definito")

    reported: set[str] = set()
    for r in ds.get("coupons"):
        if r.data["isin"] not in isins and r.file not in reported:
            reported.add(r.file)
            yield Issue(r.file, 1, f"ISIN {r.data['isin']!r} non presente in data/instruments/")


def check_scd2(ds: Dataset) -> Iterator[Issue]:
    """Intervalli [valid_from, valid_to) validi e senza sovrapposizioni per chiave."""
    tables: dict[str, Callable[[Row], tuple[Any, ...]]] = {
        "countries_whitelist": lambda d: (d.get("country_code"), d.get("list_code")),
        "tax_rules": lambda d: (d.get("tax_type"), d.get("regime_code"), d.get("taxpayer_type")),
        "fund_attributes": lambda d: (d.get("isin"),),
        "dividend_withholding": lambda d: (d.get("country_code"),),
    }
    for table, key in tables.items():
        groups: dict[tuple[Any, ...], list[tuple[date, date | None, Record]]] = defaultdict(list)
        for r in ds.get(table):
            start = _date(r.data.get("valid_from"))
            end = _date(r.data.get("valid_to"))
            if start is None:
                continue
            if end is not None and end <= start:
                yield Issue(
                    r.file,
                    r.line,
                    f"valid_to ({end}) deve essere successivo a valid_from ({start}); "
                    "l'intervallo è [valid_from, valid_to)",
                )
                continue
            groups[key(r.data)].append((start, end, r))
        for k, versions in groups.items():
            versions.sort(key=lambda v: v[0])
            for (_, prev_end, prev), (cur_start, _, cur) in itertools.pairwise(versions):
                if prev_end is None or prev_end > cur_start:
                    shown = "aperta (valid_to vuoto)" if prev_end is None else f"fino a {prev_end}"
                    yield Issue(
                        cur.file,
                        cur.line,
                        f"versione {k!r} dal {cur_start} si sovrappone alla precedente "
                        f"({prev.file}:{prev.line}, {shown}); chiudere la precedente con "
                        f"valid_to = {cur_start}",
                    )


def check_list_coverage(ds: Dataset) -> Iterator[Issue]:
    """Una lista con Stati ma senza copertura non risponde mai: probabilmente una dimenticanza."""
    covered = {r.data.get("list_code") for r in ds.get("list_coverage")}
    reported: set[Any] = set()
    for r in ds.get("countries_whitelist"):
        list_code = r.data.get("list_code")
        if list_code not in covered and list_code not in reported:
            reported.add(list_code)
            yield Issue(
                r.file,
                r.line,
                f"lista {list_code!r} senza voce in fiscal/list_coverage.yaml: finché manca, "
                "l'API risponde 'non lo so' per qualsiasi Stato",
                level="warning",
            )


def check_tax_rules(ds: Dataset) -> Iterator[Issue]:
    for r in ds.get("tax_rules"):
        rate = _dec(r.data.get("rate"))
        if rate is not None and not (Decimal(0) <= rate <= Decimal(1)):
            yield Issue(
                r.file,
                r.line,
                f"rate {rate} fuori da [0, 1]: le aliquote sono frazioni (0.26 = 26%)",
            )
        low = _dec(r.data.get("min_amount"))
        high = _dec(r.data.get("max_amount"))
        for name, amount in (("min_amount", low), ("max_amount", high)):
            if amount is not None and amount < 0:
                yield Issue(r.file, r.line, f"{name} negativo: {amount}")
        if low is not None and high is not None and high < low:
            yield Issue(r.file, r.line, f"max_amount ({high}) minore di min_amount ({low})")


def check_fund_attributes(ds: Dataset) -> Iterator[Issue]:
    """Gli attributi da fondo valgono solo per gli ETF (gli ETC/ETN non sono OICR)."""
    classes = {r.data.get("isin"): r.data.get("instrument_class") for r in ds.get("instruments")}
    for r in ds.get("fund_attributes"):
        cls = classes.get(r.data.get("isin"))
        if cls is not None and cls != "ETF":
            yield Issue(r.file, r.line, f"attributi da fondo per uno strumento {cls}: solo ETF")
        share = _dec(r.data.get("govt_bond_share"))
        if share is not None and r.data.get("fund_regime") == "NON_UCITS_UNSUPERVISED":
            yield Issue(
                r.file,
                r.line,
                "govt_bond_share non si applica ai fondi NON_UCITS_UNSUPERVISED "
                "(il D.M. 13/12/2011 riguarda solo i commi 1 e 2 dell'art. 10-ter L. 77/1983)",
            )


def check_dividend_withholding(ds: Dataset) -> Iterator[Issue]:
    for r in ds.get("dividend_withholding"):
        for field in ("statutory_rate", "treaty_rate"):
            rate = _dec(r.data.get(field))
            if rate is not None and not (Decimal(0) <= rate <= Decimal(1)):
                yield Issue(r.file, r.line, f"{field} {rate} fuori da [0, 1]")
        if r.data.get("country_code") == "IT":
            yield Issue(r.file, r.line, "IT non è uno Stato estero")


def check_issuers(ds: Dataset) -> Iterator[Issue]:
    for r in ds.get("issuers"):
        d = r.data
        if d.get("issuer_type") != "SUPRANATIONAL" and d.get("country_code") is None:
            yield Issue(
                r.file, r.line, "country_code obbligatorio per emittenti non sovranazionali"
            )
        if d.get("is_intl_org_ratified_it") == "true" and d.get("issuer_type") != "SUPRANATIONAL":
            yield Issue(
                r.file, r.line, "is_intl_org_ratified_it ammesso solo per emittenti SUPRANATIONAL"
            )


def check_instruments(ds: Dataset) -> Iterator[Issue]:
    """Gli stessi vincoli CHECK della tabella instruments in supabase/migrations."""
    for r in ds.get("instruments"):
        d = r.data
        cls = d.get("instrument_class")
        issue_d = _date(d.get("issue_date"))
        maturity = _date(d.get("maturity_date"))
        perpetual = d.get("is_perpetual") == "true"
        coupon_type = d.get("coupon_type")

        if cls == "BOND":
            if coupon_type is None:
                yield Issue(r.file, r.line, "coupon_type obbligatorio per BOND")
            if d.get("issue_date") is None:
                yield Issue(r.file, r.line, "issue_date obbligatoria per BOND")
            if d.get("maturity_date") is None and not perpetual:
                yield Issue(r.file, r.line, "maturity_date obbligatoria per BOND non perpetuo")
        if perpetual and d.get("maturity_date") is not None:
            yield Issue(r.file, r.line, "un titolo perpetuo non può avere maturity_date")
        if issue_d and maturity and maturity <= issue_d:
            yield Issue(r.file, r.line, f"maturity_date ({maturity}) non successiva a issue_date")
        if cls in ("ETF", "ETC") and coupon_type is not None:
            yield Issue(r.file, r.line, f"coupon_type non ammesso per {cls}")
        if coupon_type == "FLOATING" and d.get("floating_series") is None:
            yield Issue(r.file, r.line, "floating_series obbligatoria per coupon_type FLOATING")
        if coupon_type == "INFLATION_LINKED" and d.get("inflation_series") is None:
            yield Issue(
                r.file, r.line, "inflation_series obbligatoria per coupon_type INFLATION_LINKED"
            )
        if coupon_type == "ZERO" and d.get("coupon_frequency") not in (None, "0"):
            yield Issue(r.file, r.line, "un titolo ZERO coupon deve avere coupon_frequency 0")
        denom = _dec(d.get("min_denomination"))
        if denom is not None and denom <= 0:
            yield Issue(r.file, r.line, "min_denomination deve essere positivo")


def check_coupons(ds: Dataset) -> Iterator[Issue]:
    instruments = {r.data.get("isin"): r.data for r in ds.get("instruments")}
    by_isin: dict[str, list[Record]] = defaultdict(list)
    for r in ds.get("coupons"):
        by_isin[r.data["isin"]].append(r)

    for isin, records in by_isin.items():
        inst = instruments.get(isin, {})
        issue_d = _date(inst.get("issue_date"))
        maturity = _date(inst.get("maturity_date"))
        if inst and inst.get("instrument_class") not in BOND_LIKE:
            yield Issue(
                records[0].file, 1, "calendario cedolare per uno strumento non obbligazionario"
            )

        coupons: list[tuple[date, date, Record]] = []
        for r in records:
            d = r.data
            start = _date(d.get("accrual_start"))
            end = _date(d.get("accrual_end"))
            pay = _date(d.get("payment_date"))
            status = d.get("status")

            if status in ("FIXED", "PAID") and d.get("gross_amount_per_100") is None:
                yield Issue(
                    r.file, r.line, f"gross_amount_per_100 obbligatorio con status {status}"
                )
            amount = _dec(d.get("gross_amount_per_100"))
            if amount is not None and amount < 0 and d.get("flow_type") != "INFLATION_REVALUATION":
                yield Issue(r.file, r.line, f"importo negativo non ammesso: {amount}")
            ratio = _dec(d.get("index_ratio"))
            if ratio is not None and ratio <= 0:
                yield Issue(r.file, r.line, "index_ratio deve essere positivo")

            if d.get("flow_type") != "COUPON":
                continue
            if start is None or end is None:
                yield Issue(r.file, r.line, "accrual_start e accrual_end obbligatori per COUPON")
                continue
            if end <= start:
                yield Issue(r.file, r.line, f"accrual_end ({end}) non successiva a accrual_start")
                continue
            if pay is not None and pay < end:
                yield Issue(
                    r.file, r.line, f"payment_date ({pay}) precedente alla fine maturazione ({end})"
                )
            if issue_d and start < issue_d:
                yield Issue(r.file, r.line, f"cedola che matura prima dell'emissione ({issue_d})")
            if maturity and end > maturity:
                yield Issue(r.file, r.line, f"cedola che matura oltre la scadenza ({maturity})")
            if status != "CANCELLED":
                coupons.append((start, end, r))

        coupons.sort(key=lambda c: c[0])
        for (_, prev_end, prev), (cur_start, _, cur) in itertools.pairwise(coupons):
            if cur_start < prev_end:
                yield Issue(
                    cur.file,
                    cur.line,
                    f"periodo cedolare sovrapposto al precedente "
                    f"(riga {prev.line}, fino a {prev_end})",
                )
            elif cur_start > prev_end:
                yield Issue(
                    cur.file,
                    cur.line,
                    f"buco nel calendario: il periodo precedente (riga {prev.line}) finisce il "
                    f"{prev_end}, questo inizia il {cur_start}",
                )
        if coupons and maturity and inst.get("coupon_type") not in (None, "ZERO"):
            last_end, last = coupons[-1][1], coupons[-1][2]
            if last_end < maturity:
                yield Issue(
                    last.file,
                    last.line,
                    f"calendario incompleto: l'ultima cedola matura fino al {last_end}, "
                    f"la scadenza è il {maturity}",
                    level="warning",
                )


def check_fx_rates(ds: Dataset) -> Iterator[Issue]:
    """Percorso fx/<TIPO>/<VALUTA>.csv valido e cambi positivi (gli stessi CHECK di fx_rates)."""
    seen_files: set[str] = set()
    for r in ds.get("fx_rates"):
        d = r.data
        if r.file not in seen_files:
            seen_files.add(r.file)
            currency, rate_type = d["currency"], d["rate_type"]
            if rate_type not in FX_RATE_TYPES:
                yield Issue(
                    r.file, 1, f"cartella {rate_type!r}: attesa una di {sorted(FX_RATE_TYPES)}"
                )
            if re.fullmatch("[A-Z]{3}", currency) is None:
                yield Issue(r.file, 1, f"il nome del file non è un codice ISO 4217: {currency!r}")
            elif currency == "EUR":
                yield Issue(r.file, 1, "i cambi sono contro euro: EUR non ammesso")
        value = _dec(d.get("units_per_eur"))
        if value is not None and value <= 0:
            yield Issue(r.file, r.line, f"units_per_eur deve essere positivo: {value}")


CHECKS: tuple[Callable[[Dataset], Iterator[Issue]], ...] = (
    check_dates_parse,
    check_uniqueness,
    check_identifiers,
    check_references,
    check_scd2,
    check_list_coverage,
    check_tax_rules,
    check_fund_attributes,
    check_dividend_withholding,
    check_issuers,
    check_instruments,
    check_coupons,
    check_fx_rates,
)


def load_and_validate(data_dir: Path) -> tuple[Dataset, list[Issue]]:
    """Carica il dataset ed esegue tutti i controlli (usato anche da sync_db.py)."""
    issues: list[Issue] = []
    if not (data_dir / "_schemas").is_dir():
        missing = Issue(_display_path(data_dir), 1, "cartella _schemas mancante")
        return Dataset({}), [missing]
    dataset = load_dataset(data_dir, issues)
    for check in CHECKS:
        issues.extend(check(dataset))
    return dataset, sorted(set(issues))


def validate(data_dir: Path) -> list[Issue]:
    return load_and_validate(data_dir)[1]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Valida il dataset Data-as-Code di Norma.")
    parser.add_argument(
        "--data-dir", type=Path, default=Path(__file__).resolve().parent.parent / "data"
    )
    parser.add_argument(
        "--format",
        choices=("text", "github"),
        default="github" if os.environ.get("GITHUB_ACTIONS") == "true" else "text",
    )
    args = parser.parse_args(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # console Windows: niente "�" al posto di "è"

    issues = validate(args.data_dir)
    errors = [i for i in issues if i.level == "error"]
    warnings = [i for i in issues if i.level == "warning"]
    for issue in issues:
        print(issue.as_github() if args.format == "github" else issue.as_text())
    print(f"\n{len(errors)} errori, {len(warnings)} avvisi")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
