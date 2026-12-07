"""IVAFE sui prodotti finanziari detenuti all'estero da persone fisiche.

Regole (D.L. 201/2011, art. 19, c. 18-20-bis; dal 2027 art. 168 del testo unico
allegato al D.Lgs. 123/2025; Circ. AdE 28/E/2012; istruzioni del quadro RW):
* base: valore di mercato al 31 dicembre o al termine del periodo di detenzione,
  in proporzione alla quota di possesso e ai giorni di detenzione;
* conversione in euro con il cambio medio mensile del provvedimento dell'Agenzia
  delle Entrate (dal periodo d'imposta 2013);
* aliquota 2 per mille; 4 per mille dal 2024 per i prodotti detenuti negli Stati a
  regime fiscale privilegiato del D.M. 4/5/1999;
* in dichiarazione gli importi si arrotondano all'euro; il versamento non è dovuto se
  l'IVAFE complessiva non supera 12 euro (soglia sul totale, non sul singolo prodotto).

Scelte dove le fonti tacciono (decise per il progetto, dichiarate nella risposta):
* cambio del mese in cui si rileva il valore: dicembre per chi possiede il prodotto
  al 31/12, il mese di vendita altrimenti;
* giorni di detenzione contati includendo il primo e l'ultimo, divisi per i giorni
  dell'anno (365 o 366): chi possiede il prodotto tutto l'anno paga il 100%.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

FIRST_YEAR = 2013  # dal 2013 cambio medio mensile; prima media annuale (non coperta)
CENT = Decimal("0.01")
ONE = Decimal(1)
PAYMENT_THRESHOLD = Decimal(12)


class IvafeInputError(ValueError):
    """Dati di ingresso incoerenti (periodo, quota, valore)."""


@dataclass(frozen=True)
class HoldingPeriod:
    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def year_days(self) -> int:
        return 366 if calendar.isleap(self.end.year) else 365


def holding_period(year: int, held_from: date | None, held_to: date | None) -> HoldingPeriod:
    start = held_from or date(year, 1, 1)
    end = held_to or date(year, 12, 31)
    if start.year != year or end.year != year:
        raise IvafeInputError(f"il periodo di detenzione deve stare nell'anno {year}")
    if end < start:
        raise IvafeInputError("la fine della detenzione precede l'inizio")
    if year < FIRST_YEAR:
        raise IvafeInputError(
            f"anni prima del {FIRST_YEAR} non coperti: si usava il cambio medio annuale"
        )
    return HoldingPeriod(start, end)


def fx_month_for(period: HoldingPeriod) -> date:
    """Mese del cambio: quello in cui si rileva il valore (fine del periodo)."""
    return period.end.replace(day=1)


@dataclass(frozen=True)
class IvafeResult:
    value_eur: Decimal  # controvalore in euro dell'intero prodotto, al centesimo
    taxable_eur: Decimal  # dopo quota e giorni, al centesimo
    tax: Decimal  # al centesimo
    tax_rounded: Decimal  # all'euro, come in dichiarazione


def compute(
    *,
    value: Decimal,
    units_per_eur: Decimal,
    share: Decimal,
    period: HoldingPeriod,
    rate: Decimal,
) -> IvafeResult:
    if value < 0:
        raise IvafeInputError("il valore non può essere negativo")
    if not (0 < share <= ONE):
        raise IvafeInputError("la quota di possesso deve essere in (0, 1]")
    if units_per_eur <= 0:
        raise IvafeInputError("cambio non valido")

    value_eur = value / units_per_eur
    time_share = Decimal(period.days) / Decimal(period.year_days)
    taxable = value_eur * share * time_share
    tax = taxable * rate
    return IvafeResult(
        value_eur=value_eur.quantize(CENT, ROUND_HALF_UP),
        taxable_eur=taxable.quantize(CENT, ROUND_HALF_UP),
        tax=tax.quantize(CENT, ROUND_HALF_UP),
        tax_rounded=tax.quantize(ONE, ROUND_HALF_UP),
    )
