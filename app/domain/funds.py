"""Proventi e perdite di un OICR (ETF, fondo) per una persona fisica non imprenditore.

Regole (fino al 31/12/2026: L. 77/1983, art. 10-ter; TUIR artt. 44, 67 e 68; dal 2027:
D.Lgs. 33/2025, art. 59; D.Lgs. 117/2026, artt. 46, 76 e 77; sempre D.M. 13/12/2011):

* OICR armonizzati (UCITS) e non armonizzati UE/SEE con gestore vigilato: proventi
  periodici e guadagni da cessione o rimborso sono redditi di capitale, tassati con
  l'aliquota ordinaria (26% dal 1/7/2014). La parte riferibile a titoli di Stato ed
  equiparati / white list entra nella base solo per il 48,08% (62,5% fino al 30/6/2014):
  in pratica è tassata al 12,5%.
* Perdite: redditi diversi (art. 67, c. 1, lett. c-ter): si compensano con plusvalenze e
  altri redditi diversi entro il quarto anno successivo, mai con i guadagni da OICR. La
  parte riferibile ai titoli pubblici è deducibile nella stessa misura ridotta.
* OICR non armonizzati e non vigilati in UE/SEE (es. ETF statunitensi): i proventi
  concorrono al reddito complessivo (aliquote IRPEF per scaglioni, qui non calcolate).

La quota in titoli di Stato è la media degli ultimi due prospetti (semestrali o annuali)
redatti entro il semestre solare precedente l'evento: la indica il gestore.

Non coperto: il regime transitorio del 2014 (parte maturata al 30/6/2014 tassata al 20%,
Circ. 19/E/2014, par. 5.1) e gli eventi anteriori al 2012.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.domain.legal_refs import law_ref
from app.domain.tax_engine import FUND_REGIMES, NON_UCITS_UNSUPERVISED

CENT = Decimal("0.01")

# Parte dei proventi riferibili a titoli pubblici che entra nella base imponibile:
# [dal, frazione). D.M. 13/12/2011, art. 1, c. 5; D.L. 66/2014, art. 3, c. 12 e Circ.
# 19/E/2014, par. 5.1 (48,08% = 12,5 / 26).
GOVT_TAXABLE_FRACTION: tuple[tuple[date, Decimal], ...] = (
    (date(2012, 1, 1), Decimal("0.625")),
    (date(2014, 7, 1), Decimal("0.4808")),
)
FIRST_COVERED_DAY = GOVT_TAXABLE_FRACTION[0][0]


def loss_note(on: date) -> str:
    return (
        f"Perdita: reddito diverso ({law_ref('OICR_LOSS', on)}). Si compensa solo con "
        "plusvalenze e altri redditi diversi (azioni, obbligazioni, ETC, derivati) dell'anno o "
        f"dei quattro successivi ({law_ref('LOSS_CARRY_FORWARD', on)}), non con i guadagni di "
        "ETF e fondi, che sono redditi di capitale."
    )


LOSS_NOTE = loss_note(date(2026, 12, 31))
IRPEF_NOTE = (
    "Il provento concorre al reddito complessivo: si dichiara nel modello Redditi e si tassa "
    "con le aliquote IRPEF per scaglioni del contribuente, qui non calcolate."
)


class FundInputError(ValueError):
    """Parametri incoerenti: corrisponde a un errore 422 dell'API."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def govt_taxable_fraction(on: date) -> Decimal | None:
    fraction = None
    for start, value in GOVT_TAXABLE_FRACTION:
        if on >= start:
            fraction = value
    return fraction


def _cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class FundResult:
    kind: str  # INCOME (reddito di capitale) o LOSS (reddito diverso)
    amount: Decimal
    govt_bond_share: Decimal | None
    govt_taxable_fraction: Decimal | None
    taxable: Decimal | None = None  # base imponibile del provento
    tax: Decimal | None = None
    net: Decimal | None = None
    deductible_loss: Decimal | None = None  # perdita compensabile con redditi diversi
    notes: list[str] = field(default_factory=list)


def fund_income(
    *,
    amount: Decimal,
    fund_regime: str,
    govt_bond_share: Decimal | None,
    on: date,
    standard_rate: Decimal,
) -> FundResult:
    """amount > 0: provento o guadagno da cessione/rimborso; amount < 0: perdita.

    standard_rate: aliquota CAPITAL_INCOME STANDARD alla data (da tax_rules).
    """
    if fund_regime not in FUND_REGIMES:
        raise FundInputError("invalid-fund-regime", f"regime del fondo non valido: {fund_regime}")
    if on < FIRST_COVERED_DAY:
        raise FundInputError("date-not-covered", "eventi anteriori al 2012 non coperti")

    if fund_regime == NON_UCITS_UNSUPERVISED:
        if amount < 0:
            return FundResult(
                "LOSS", amount, None, None, deductible_loss=-amount, notes=[loss_note(on)]
            )
        return FundResult("INCOME", amount, None, None, taxable=amount, notes=[IRPEF_NOTE])

    if govt_bond_share is None:
        raise FundInputError(
            "govt-share-required",
            "quota in titoli di Stato non registrata per questo fondo: indicarla in govt_share "
            "(0 per un ETF azionario)",
        )
    if not Decimal(0) <= govt_bond_share <= Decimal(1):
        raise FundInputError("invalid-parameter", "govt_share deve stare tra 0 e 1")

    fraction = govt_taxable_fraction(on)
    assert fraction is not None
    base = abs(amount) * (1 - govt_bond_share) + abs(amount) * govt_bond_share * fraction
    if amount < 0:
        return FundResult(
            "LOSS",
            amount,
            govt_bond_share,
            fraction,
            deductible_loss=_cents(base),
            notes=[loss_note(on)],
        )
    tax = _cents(base * standard_rate)
    return FundResult(
        "INCOME",
        amount,
        govt_bond_share,
        fraction,
        taxable=_cents(base),
        tax=tax,
        net=_cents(amount) - tax,
    )
