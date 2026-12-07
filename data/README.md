# Dataset

Ogni valore è verificato sulla fonte indicata in `source_id` (vedi `sources.yaml`).
Formati e regole: `_schemas/` e `scripts/validate_data.py`.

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
- Vedi anche l'intestazione di `fiscal/tax_rules.yaml` per le regole non ancora coperte.
