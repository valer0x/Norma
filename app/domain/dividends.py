"""Dividendi di azioni estere per una persona fisica residente, partecipazione non qualificata.

* Lo Stato della società trattiene la sua ritenuta (statutory_rate), salvo che si chieda
  subito il limite della convenzione (es. W-8BEN per gli Stati Uniti). L'eccedenza sul
  limite della convenzione si recupera solo chiedendo il rimborso a quello Stato.
* In Italia: con un intermediario italiano, ritenuta del 26% sul dividendo al netto della
  ritenuta estera (D.P.R. 600/1973, art. 27, c. 4; dal 2027 D.Lgs. 33/2025, art. 55,
  c. 6-7). Senza intermediario (quadro RM), per l'Agenzia l'imposta sostitutiva si applica
  al lordo (interpello 111/2020).
* Il credito per le imposte estere (art. 165 TUIR; dal 2027 art. 185 D.Lgs. 117/2026) non
  spetta per l'Agenzia sui redditi tassati a titolo d'imposta; Cass. 25698/2022 lo ha
  riconosciuto in base alla convenzione con gli Stati Uniti. Norma non lo calcola.
* Non coperto: società residenti in Stati a regime fiscale privilegiato (TUIR art. 47-bis;
  dal 2027 art. 162 D.Lgs. 117/2026), partecipazioni qualificate ante 2018, dividendi di
  REIT/RIC.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def _cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class DividendResult:
    gross: Decimal
    foreign_rate: Decimal  # ritenuta estera applicata
    treaty_max_rate: Decimal  # limite della convenzione (o ritenuta interna, se più bassa)
    foreign_tax: Decimal
    refundable_abroad: Decimal  # eccedenza da chiedere a rimborso allo Stato estero
    italian_base: Decimal
    italian_rate: Decimal
    italian_tax: Decimal
    net: Decimal
    total_tax_rate: Decimal  # (estero + Italia) / lordo, prima di eventuali rimborsi


def foreign_dividend(
    *,
    gross: Decimal,
    statutory_rate: Decimal,
    treaty_rate: Decimal | None,
    italian_rate: Decimal,
    treaty_at_source: bool = False,
    intermediary: bool = True,
) -> DividendResult:
    treaty_max = statutory_rate if treaty_rate is None else min(statutory_rate, treaty_rate)
    applied = treaty_max if treaty_at_source else statutory_rate
    foreign_tax = _cents(gross * applied)
    refundable = _cents(gross * (applied - treaty_max))
    base = gross - foreign_tax if intermediary else gross
    italian_tax = _cents(base * italian_rate)
    net = _cents(gross) - foreign_tax - italian_tax
    total = Decimal(0) if gross == 0 else ((foreign_tax + italian_tax) / gross)
    return DividendResult(
        gross=gross,
        foreign_rate=applied,
        treaty_max_rate=treaty_max,
        foreign_tax=foreign_tax,
        refundable_abroad=refundable,
        italian_base=_cents(base),
        italian_rate=italian_rate,
        italian_tax=italian_tax,
        net=net,
        total_tax_rate=total.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
    )
