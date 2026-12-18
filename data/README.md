# Dataset

Ogni valore è verificato sulla fonte indicata in `source_id` (vedi `sources.yaml`).
Formati e regole: `_schemas/` e `scripts/validate_data.py`.

## Struttura

| Percorso | Contenuto | Tabella |
|---|---|---|
| `sources.yaml` | fonti normative e istituzionali citate da ogni riga (`source_id`) | `sources` |
| `reference/countries.csv` | Paesi ISO 3166 | `countries` |
| `reference/reference_series.yaml` | serie di indicizzazione (Euribor 6M, FOI senza tabacchi); le osservazioni non sono ancora caricate | `reference_series` |
| `issuers/issuers.csv` | emittenti (Stati, organismi sovranazionali) con LEI dove disponibile | `issuers` |
| `instruments/govt_it/*.csv` | BTP, BTP Italia, CCTeu, BOT | `instruments` |
| `instruments/govt_foreign/*.csv` | titoli di Stato esteri, solo anagrafica | `instruments` |
| `instruments/etf/*.csv` | ETF (per ora tre esempi: due UCITS irlandesi, uno statunitense) | `instruments` |
| `coupons/<paese>/<ISIN>.csv` | calendario di cedole e rimborsi di un titolo | `coupon_schedules` |
| `fiscal/tax_rules.yaml` | aliquote nel tempo per tipo di imposta, regime e contribuente | `tax_rules` |
| `fiscal/countries_whitelist.csv` | appartenenza degli Stati alle liste (White List, Stati a regime privilegiato) nel tempo | `countries_whitelist` |
| `fiscal/list_coverage.yaml` | da quale data ogni lista è ricostruita per intero | `list_coverage` |
| `fiscal/fund_attributes.csv` | regime degli ETF (armonizzato o no) e quota in titoli di Stato nel tempo | `instrument_fiscal_attributes` |
| `fiscal/dividend_withholding.csv` | ritenuta estera sui dividendi e limite della convenzione con l'Italia, per Stato | `dividend_withholding` |
| `fx/ECB_REFERENCE/<VALUTA>.csv` | cambi di riferimento BCE giornalieri dal 2012 (`scripts/fetch_ecb_fx.py`) | `fx_rates` |
| `fx/BDI_MONTHLY_AVG/<VALUTA>.csv` | medie mensili Banca d'Italia dal 2013 (`scripts/fetch_bdi_fx.py`) | `fx_rates` |
| `_schemas/*.schema.json` | JSON Schema di ogni tipo di file | |

Dopo una modifica: `python scripts/validate_data.py`, poi `python scripts/sync_db.py` (con
`DATABASE_URL` verso Supabase per aggiornare il database di produzione).
Il database va sempre aggiornato da qui, mai a mano: la sync riporta le tabelle a coincidere con
i file.

## Note sui contenuti

- I nomi degli strumenti sono descrittivi, non la denominazione ufficiale del decreto di emissione.
- Gli importi cedolari regolari dei BTP a tasso fisso sono calcolati come tasso annuo / 2;
  la prima cedola (spesso corta) è quella pubblicata dal MEF.
- Le date di pagamento sono quelle nominali del calendario: se cadono in un giorno festivo,
  il pagamento effettivo slitta al primo giorno lavorativo successivo.

## Lacune note (da colmare solo con fonti verificate)

- **White List** (`fiscal/countries_whitelist.csv`): ricostruita dal D.M. 4/9/1996 (G.U. 19/9/1996)
  con i dodici decreti successivi fino al D.M. 23/3/2017, tutti letti in G.U. Punti aperti:
  - nessun decreto indica una data di efficacia: si usa quella di pubblicazione in G.U.;
  - "Jugoslavia" (1996-2016) resta YU: non è stabilito se coprisse Serbia e Montenegro, che
    quindi prima del 22/8/2016 risultano fuori lista;
  - Alderney e Herm sono dentro GG (Guernsey), perché non hanno un codice ISO proprio;
  - nessuna modifica trovata dopo il 2017, cercando nei titoli della G.U. fino al 5/12/2026.
  `fiscal/list_coverage.yaml` dichiara da quale data ogni lista è completa: prima di quella data
  l'API risponde "non lo so" invece di applicare l'aliquota ordinaria.
- **Titoli di Stato esteri** (`instruments/govt_foreign/`): solo anagrafica, niente calendari
  cedolari. Francia assente: i dati AFT non sono ancora stati verificati sulla fonte. Per la
  Spagna GLEIF non ha un LEI dello Stato emittente (solo del Tesoro come ufficio) e la convenzione
  di calcolo dei giorni non è dichiarata esplicitamente: entrambi lasciati vuoti.
- **Organismi sovranazionali**: BEI e Banca mondiale sono nell'elenco della Circ. AdE 11/E/2012,
  par. 2.1. MES (ESM) e EFSF non sono in quell'elenco: non ancora inseriti.
- **Stati a regime fiscale privilegiato** (D.M. 4/5/1999, IVAFE al 4 per mille): ricostruito con
  le modifiche del 2010, 2014 e 2023. Codici ISO assegnati dal progetto: Alderney e Sark rientrano
  in GG (Guernsey); le Antille Olandesi restano AN, e per Curaçao, Sint Maarten e Bonaire l'API
  non si pronuncia. Le date di efficacia del 2010 e del 2014 sono quelle di pubblicazione in G.U.
- **BTP Italia**: cedole dipendenti dall'inflazione FOI, i cui importi non sono ancora caricati;
  manca il premio finale dell'1% della tranche retail.
- **CCTeu IT0005652828**: cedola in corso (15/10/2026 - 15/04/2027) non ancora caricata.
- **Prezzi di emissione** ai fini fiscali (scarto di emissione): disponibili nelle fonti MEF, da
  caricare quando esisterà il dataset `instrument_fiscal_attributes`.
- **ETF**: quota in titoli di Stato caricata per 15 ETF iShares (14 obbligazionari e l'MSCI
  World) dai "Report White List" semestrali di BlackRock: II semestre 2025, I e II semestre 2026
  (una riga SCD2 per semestre; dal 1/1/2027 vuota finché non esce il file nuovo). Prima del
  luglio 2025 e per gli altri ETF (Vanguard, SPDR...) l'API chiede di indicarla. Da aggiornare
  ogni semestre (gennaio e luglio) da https://www.blackrock.com/it/consulenti/documentazione-fiscale. Non coperti: regime transitorio 2014,
  fondi non quotati, ETC/ETN (che sono redditi diversi, non OICR).
- **Dividendi esteri** (`fiscal/dividend_withholding.csv`): sette Stati dal 1/1/2018. Ritenute
  interne lette su PwC Worldwide Tax Summaries (fonte secondaria, da sostituire con le fonti
  fiscali dei singoli Stati); limiti delle convenzioni dalle leggi di ratifica. Mancano Stati a
  regime privilegiato (art. 47-bis TUIR), REIT/RIC e il credito d'imposta.
- **Dal 2027** L. 77/1983, art. 10-ter, è abrogato (D.Lgs. 33/2025, art. 241) e il TUIR è
  sostituito dal D.Lgs. 117/2026: le aliquote non cambiano, i riferimenti normativi delle
  regole su fondi e dividendi sono da aggiornare articolo per articolo.
- Vedi anche l'intestazione di `fiscal/tax_rules.yaml` per le regole non ancora coperte.
