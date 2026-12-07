"""Classificazione fiscale di uno strumento: a quale regime appartiene a una data.

Questa funzione decide il *regime* (es. REDUCED_GOVT); quanto vale il regime a
quella data lo dice la tabella tax_rules. Così, se un Paese entra o esce dalla
White List, i suoi titoli cambiano regime senza toccare le aliquote.

Sono implementati solo i casi verificati sulle fonti. Per gli altri la funzione
restituisce regime None e lo dice esplicitamente: meglio nessuna risposta che
una risposta sbagliata in una dichiarazione dei redditi.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

REDUCED_GOVT = "REDUCED_GOVT"
STANDARD = "STANDARD"

# Da questa data l'aliquota ridotta si estende ai titoli degli enti territoriali
# degli Stati White List (D.L. 66/2014, art. 3, c. 2, lett. b).
SUB_SOVEREIGN_REDUCED_FROM = date(2014, 7, 1)

WHITE_LIST_UNKNOWN = (
    "White List non ancora ricostruita per questa data: impossibile dire se lo Stato "
    "fosse in lista (12,5%) o no (aliquota ordinaria)"
)


@dataclass(frozen=True)
class Classification:
    regime: str | None
    reason: str


def classify_capital_income(
    *,
    instrument_class: str,
    issuer_type: str,
    issuer_country: str | None,
    issuer_whitelisted: bool | None,
    on: date,
) -> Classification:
    """issuer_whitelisted: None se la White List non è ricostruita alla data."""
    if instrument_class != "BOND":
        return Classification(None, f"regime fiscale per {instrument_class} non ancora supportato")

    if issuer_type == "SOVEREIGN":
        if issuer_country == "IT":
            return Classification(REDUCED_GOVT, "titolo di Stato italiano")
        if issuer_whitelisted is None:
            return Classification(None, WHITE_LIST_UNKNOWN)
        if issuer_whitelisted:
            return Classification(REDUCED_GOVT, "titolo di uno Stato in White List alla data")
        return Classification(STANDARD, "titolo di uno Stato non in White List alla data")

    if issuer_type == "SUB_SOVEREIGN" and issuer_country != "IT":
        if issuer_whitelisted is None:
            return Classification(None, WHITE_LIST_UNKNOWN)
        if not issuer_whitelisted:
            return Classification(STANDARD, "ente territoriale di uno Stato non in White List")
        if on >= SUB_SOVEREIGN_REDUCED_FROM:
            return Classification(
                REDUCED_GOVT, "ente territoriale di uno Stato White List (dal 1/7/2014)"
            )
        return Classification(
            STANDARD, "ente territoriale di uno Stato White List, prima del 1/7/2014"
        )

    if issuer_type in ("CORPORATE", "FINANCIAL"):
        return Classification(STANDARD, "obbligazione societaria")

    return Classification(None, f"regime per emittenti {issuer_type} non ancora verificato")
