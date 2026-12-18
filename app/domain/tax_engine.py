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

from app.domain.legal_refs import law_ref

REDUCED_GOVT = "REDUCED_GOVT"
STANDARD = "STANDARD"
# Proventi che concorrono al reddito complessivo: aliquote IRPEF per scaglioni,
# che dipendono dal contribuente e non stanno in tax_rules.
IRPEF_ORDINARY = "IRPEF_ORDINARY"

# Regimi dei fondi (art. 10-ter L. 77/1983 fino al 31/12/2026; dal 2027 art. 59 D.Lgs. 33/2025)
UCITS = "UCITS"  # comma 1: armonizzati, direttiva 2009/65/CE
NON_UCITS_SUPERVISED = "NON_UCITS_SUPERVISED"  # comma 2: UE/SEE, gestore vigilato (2011/61/UE)
NON_UCITS_UNSUPERVISED = "NON_UCITS_UNSUPERVISED"  # comma 6: tutti gli altri
FUND_REGIMES = (UCITS, NON_UCITS_SUPERVISED, NON_UCITS_UNSUPERVISED)


def fund_taxed_at_source(on: date | None = None) -> str:
    """Testo comune ai fondi tassati alla fonte; senza data, riferimenti fino al 2026."""
    ref = law_ref("OICR_INCOME", on or date(2026, 12, 31))
    return (
        f"proventi e guadagni da cessione o rimborso sono redditi di capitale ({ref}) tassati "
        "con l'aliquota ordinaria, salvo la quota riferibile a titoli di Stato ed equiparati "
        "(12,5%); le perdite sono redditi diversi e non si compensano con questi guadagni"
    )


FUND_TAXED_AT_SOURCE = fund_taxed_at_source()

# Da questa data l'aliquota ridotta si estende ai titoli degli enti territoriali
# degli Stati White List (D.L. 66/2014, art. 3, c. 2, lett. b).
SUB_SOVEREIGN_REDUCED_FROM = date(2014, 7, 1)

# I titoli di organismi internazionali costituiti con accordi resi esecutivi in Italia
# sono equiparati a tutti gli effetti fiscali ai titoli dello Stato italiano: D.Lgs.
# 461/1997, art. 12, c. 13-bis (fino al 31/12/2026), poi art. 46, c. 4, del nuovo TUIR
# (D.Lgs. 117/2026), con lo stesso testo. Circ. AdE 11/E/2012, par. 2.1.


def intl_org_equivalent(on: date) -> str:
    return (
        "organismo internazionale costituito con accordo reso esecutivo in Italia: titoli "
        f"equiparati ai titoli di Stato italiani ({law_ref('INTL_ORG_EQUIVALENT', on)})"
    )


INTL_ORG_EQUIVALENT = intl_org_equivalent(date(2026, 12, 31))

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
    issuer_intl_org_ratified_it: bool = False,
    fund_regime: str | None = None,
) -> Classification:
    """issuer_whitelisted: None se la White List non è ricostruita alla data.

    issuer_intl_org_ratified_it: organismo internazionale costituito con un accordo
    reso esecutivo in Italia (verificato sulla fonte dell'emittente).

    fund_regime: per gli ETF, il regime del fondo alla data (UCITS,
    NON_UCITS_SUPERVISED, NON_UCITS_UNSUPERVISED); None se non verificato.
    """
    if instrument_class == "ETF":
        return classify_fund(fund_regime, on)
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

    if issuer_type == "SUPRANATIONAL":
        if issuer_intl_org_ratified_it:
            return Classification(REDUCED_GOVT, intl_org_equivalent(on))
        return Classification(
            None,
            "organismo sovranazionale: non ancora verificato che l'accordo istitutivo sia "
            "reso esecutivo in Italia (condizione per l'equiparazione ai titoli di Stato)",
        )

    if issuer_type in ("CORPORATE", "FINANCIAL"):
        return Classification(STANDARD, "obbligazione societaria")

    return Classification(None, f"regime per emittenti {issuer_type} non ancora verificato")


def classify_fund(fund_regime: str | None, on: date | None = None) -> Classification:
    """Regime dei proventi di un OICR (ETF) per una persona fisica non imprenditore.

    on: data dell'evento, per citare i riferimenti in vigore (senza data: fino al 2026).
    """
    taxed = fund_taxed_at_source(on)
    irpef_ref = law_ref("OICR_NOT_SUPERVISED", on or date(2026, 12, 31))
    if fund_regime == UCITS:
        return Classification(STANDARD, f"OICR armonizzato (UCITS): {taxed}")
    if fund_regime == NON_UCITS_SUPERVISED:
        return Classification(
            STANDARD,
            f"OICR non armonizzato istituito in UE/SEE con gestore vigilato: {taxed}",
        )
    if fund_regime == NON_UCITS_UNSUPERVISED:
        return Classification(
            IRPEF_ORDINARY,
            "OICR non armonizzato e non vigilato in UE/SEE (es. ETF statunitensi): i proventi "
            "concorrono al reddito complessivo e sono tassati con le aliquote IRPEF per "
            f"scaglioni ({irpef_ref})",
        )
    return Classification(None, "regime del fondo (armonizzato o no) non ancora verificato")
