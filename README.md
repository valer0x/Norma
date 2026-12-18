# Norma

API di dati anagrafici e regole fiscali italiane sugli strumenti finanziari, con storico
(*Time-Travel*): quale aliquota, quale White List, quale cambio valevano **a una certa data**.

Dato un ISIN, Norma risponde con l'anagrafica del titolo, il regime fiscale e le aliquote in
vigore alla data richiesta, la cedola in maturazione e il calendario dei flussi. Espone inoltre le
regole fiscali vigenti, i cambi ufficiali contro euro e un calcolo dell'IVAFE.

> **Stato: in ristrutturazione** (versione 0.1.0, dicembre 2026). Il database è migrato su
> Supabase e contiene già tutti i dati di `data/`. L'API funziona in locale ma non è ancora
> pubblicata. In arrivo: la **documentazione delle API** e una **webapp di dimostrazione** per
> provarle dal browser. Piano di lavoro in [`docs/ROADMAP.md`](docs/ROADMAP.md).
>
> Perimetro dei dati: Titoli di Stato italiani (BTP, BTP Italia, CCTeu, BOT), qualche titolo di
> Stato estero (Germania, Spagna) senza calendario cedolare, regole fiscali (redditi di capitale,
> redditi diversi, bollo, IVAFE), White List e Stati a regime fiscale privilegiato, cambi BCE e
> medie mensili Banca d'Italia.

> **Avvertenza.** I dati sono forniti a scopo informativo e non costituiscono consulenza fiscale.
> Ogni regola riporta la propria fonte normativa: verificala prima di usarla in una dichiarazione.

## Come funziona

```
data/  (CSV e YAML versionati: la fonte di verità)
  │   scripts/validate_data.py   JSON Schema, check digit, integrità, intervalli SCD2
  │   scripts/sync_db.py         sync idempotente, in un'unica transazione
  ▼
PostgreSQL su Supabase  (supabase/migrations/: tabelle SCD Type 2 con vincoli EXCLUDE,
  │                       RLS in sola lettura)
  ▼
app/  (FastAPI)  →  /api/v1/...  risposte JSON o CSV, errori RFC 7807, contratto /openapi.json
  │
  ▼  (in arrivo)
documentazione delle API (dal contratto OpenAPI) e webapp di dimostrazione che chiama l'API
```

Componenti:

| Componente | Dove | Stato |
|---|---|---|
| Dati versionati | `data/` | attivo |
| Database | Supabase, progetto **Norma** (eu-west-1, piano gratuito) | attivo, dati caricati |
| API | `app/` (FastAPI) | funziona in locale, non ancora pubblicata |
| Documentazione delle API | da definire | da fare |
| Webapp di dimostrazione | da definire | da fare |

- **Data-as-Code.** I dati si modificano nei file di `data/`, non nel database: dopo la sync il
  database contiene esattamente le righe dei file, per le tabelle gestite dalla sync.
- **Il regime si calcola, l'aliquota si legge.** `app/domain/tax_engine.py` decide a quale regime
  appartiene uno strumento a una data (es. `REDUCED_GOVT` per il titolo di uno Stato in White
  List); quanto vale quel regime a quella data lo dice la tabella `tax_rules`. Così un Paese che
  entra o esce dalla White List cambia regime senza toccare le aliquote.
- **Meglio "non lo so" che una risposta sbagliata.** Per i casi non ancora verificati sulle fonti
  (strumenti diversi dalle obbligazioni, organismi sovranazionali non verificati, date in cui una
  lista di Stati non è ancora ricostruita) l'API restituisce `regime: null` con il motivo, invece
  di applicare l'aliquota ordinaria.

## Struttura

```
app/
  main.py            crea l'app FastAPI, registra errori e rotte, espone /health
  api/v1.py          rotte /api/v1: validazione degli input, risposte JSON/CSV
  schemas.py         modelli Pydantic delle risposte
  repositories.py    query SQL (lookup storici con validity @> data)
  core/db.py         pool di connessioni psycopg, aperto al primo utilizzo
  core/errors.py     errori RFC 7807 (application/problem+json)
  domain/            logica pura, senza database:
    tax_engine.py      classificazione fiscale (regime) di uno strumento alla data
    ivafe.py           periodo di detenzione, mese del cambio, calcolo IVAFE
    funds.py           proventi e perdite di ETF e fondi (quota titoli di Stato al 12,5%)
    dividends.py       dividendi esteri: ritenuta estera, convenzione, 26% italiano
    legal_refs.py      riferimenti normativi prima e dopo i testi unici del 2027
    isin.py, lei.py    check digit ISIN (Luhn) e LEI (MOD 97-10)
data/                dataset versionati + JSON Schema in data/_schemas/ (vedi data/README.md)
supabase/migrations/ schema PostgreSQL (>= 15) in migrazioni versionate, le stesse su Supabase e in locale:
  ..._core_schema.sql       domini, tabelle SCD2, vincoli, funzioni
  ..._read_only_access.sql  RLS: l'API REST automatica di Supabase legge e basta
  ..._public_api.sql        API pubblica: funzioni SQL esposte come rpc/
  ..._funds_and_foreign_dividends.sql  ETF in rpc/instrument, rpc/fund_income, rpc/foreign_dividend
db/
  smoke_test.sql     verifica rapida dello schema
scripts/
  validate_data.py   valida data/
  sync_db.py         carica data/ nel database
  fetch_ecb_fx.py    aggiorna i cambi di riferimento BCE
  fetch_bdi_fx.py    aggiorna le medie mensili dei cambi Banca d'Italia
tests/
  unit/              senza database: dominio, identificativi, fetcher, API con DB sostituito
  data/              validatore, sui dati sintetici di tests/fixtures/minimal_valid/
  integration/       contro un PostgreSQL reale (attivi solo con NORMA_TEST_DSN)
docs/
  ROADMAP.md         piano di lavoro: API pubblica, documentazione, webapp, test
.github/workflows/   CI su GitHub Actions (vedi "Integrazione continua")
```

Lo schema prevede anche due tabelle che oggi nessuno alimenta né legge:
`instrument_fiscal_attributes` (attributi fiscali dello strumento che cambiano nel tempo, es. per
gli ETF) e `reference_observations` (osservazioni di indici e tassi, come FOI ed Euribor).

## Convenzioni dei dati

- **Mai float.** Aliquote e importi sono stringhe decimali: nei file YAML vanno tra virgolette
  (`rate: "0.26"`). Le aliquote sono frazioni: `"0.125"` = 12,5%. Nel database sono `NUMERIC`,
  nel codice `Decimal`.
- **Storico SCD2.** Ogni versione vale nell'intervallo `[valid_from, valid_to)`; `valid_to` vuoto
  = versione in vigore. Per cambiare una regola si chiude la versione precedente con
  `valid_to` = data di inizio della nuova, e se ne aggiunge una nuova.
- **Serie puntuali** (cambi, indici): non sono SCD2. Ogni osservazione è un fatto datato e il
  valore a una data è l'ultima osservazione con data uguale o precedente.
- **Ogni fatto ha una fonte.** `source_id` rimanda a `data/sources.yaml`.
- Importi cedolari "per 100 di nominale".
- CSV in UTF-8 senza BOM; cella vuota = valore assente.

## Sviluppo

Requisiti: Python 3.12+. Docker serve solo per il database locale dei test di integrazione.

```bash
python -m venv .venv            # su OneDrive conviene creare il venv fuori dalla cartella sincronizzata
.venv/Scripts/activate          # Windows (Linux/macOS: source .venv/bin/activate)
pip install -e ".[dev]"

python scripts/validate_data.py # valida data/ (exit 1 se trova anche un solo errore)
pytest                          # test (quelli di integrazione si saltano senza NORMA_TEST_DSN)
ruff check . && mypy            # lint e tipi (mypy strict su app/ e scripts/)
```

Database locale (solo per sviluppo e test; il database vero è su Supabase, vedi sotto):

```bash
docker compose up -d            # PostgreSQL 16; le migrazioni vengono eseguite solo al primo avvio
docker compose exec db psql -U norma -v ON_ERROR_STOP=1 -f /smoke_test.sql
# Per ricreare lo schema da zero: docker compose down -v && docker compose up -d

# Carica data/ nel database (valida prima; tutto o niente; rilanciabile senza effetti)
export DATABASE_URL="host=localhost user=norma password=norma dbname=norma"
python scripts/sync_db.py --dry-run   # mostra cosa cambierebbe, poi annulla
python scripts/sync_db.py             # applica

# Test di integrazione (ogni test lavora in una transazione che viene annullata)
NORMA_TEST_DSN="$DATABASE_URL" pytest tests/integration
```

Le credenziali di `docker-compose.yml` vanno bene solo per lo sviluppo locale.

### Supabase

Il database di produzione è il progetto Supabase **Norma** (regione eu-west-1, piano gratuito),
migrato il 15/12/2026 con le migrazioni di `supabase/migrations/` e caricato con `sync_db.py`.

- **Schema**: una nuova modifica va in un nuovo file `supabase/migrations/AAAAMMGGHHMMSS_nome.sql`;
  i file già applicati non si toccano più.
- **Connessione** (`DATABASE_URL`): dalla dashboard, *Connect* → *Session pooler* (IPv4).
  La connessione diretta `db.<progetto>.supabase.co` sul piano gratuito è solo IPv6.
  Anche il *Transaction pooler* (porta 6543) funziona per l'API: il pool apre le
  connessioni senza prepared statement.
- **Dati**: `python scripts/sync_db.py` con quel `DATABASE_URL`, come in locale.
- **API REST automatica**: le tabelle di `public` sono leggibili con la chiave pubblica
  (`anon`) ma non scrivibili (RLS). Le scritture passano solo da `sync_db.py`.
- **Test di integrazione**: mai contro Supabase (svuotano le tabelle, sia pure in una
  transazione annullata); usare il database locale.
- Sul piano gratuito un progetto senza richieste per 7 giorni viene messo in pausa e va
  riattivato dalla dashboard.

### Integrazione continua

Il codice è su GitHub (`valer0x/Norma`, branch `main`) con due workflow GitHub Actions in
`.github/workflows/`:

- `ci.yml`, a ogni push su `main` e a ogni pull request:
  - job `python`: `ruff check`, `ruff format --check`, `mypy`, `pytest`;
  - job `database`: su un PostgreSQL 16 di servizio applica le migrazioni di
    `supabase/migrations/` in ordine, lancia `db/smoke_test.sql`, i test di integrazione, la
    sync del dataset reale, una seconda sync con `--expect-no-changes` e alcuni controlli
    *Time-Travel* sui dati (aliquote, cambi, liste di Stati).
- `validate-data.yml`, quando cambiano `data/` o il validatore: `validate_data.py --format github`,
  che mostra gli errori come annotazioni sulle righe dei file nella pull request.

La CI non tocca mai Supabase: usa solo il proprio PostgreSQL usa e getta.

### Opzioni degli script

| Script | Opzioni |
|---|---|
| `validate_data.py` | `--data-dir` (default `data/`), `--format text\|github` (`github` in automatico se `GITHUB_ACTIONS=true`) |
| `sync_db.py` | `--data-dir`, `--dsn` (default `DATABASE_URL`, altrimenti le variabili `PG*`), `--dry-run`, `--expect-no-changes` (fallisce se il DB non è già allineato) |
| `fetch_ecb_fx.py` | `--data-dir`, `--zip FILE` (usa un `eurofxref-hist.zip` già scaricato), `--force` |
| `fetch_bdi_fx.py` | `--data-dir`, `--force` |

### Configurazione

| Variabile | Uso |
|---|---|
| `DATABASE_URL` | connessione PostgreSQL dell'API e di `sync_db.py`, in formato libpq (es. `host=... user=... dbname=...`) |
| `NORMA_DB_POOL_MAX` | connessioni massime del pool dell'API (default 10) |
| `NORMA_TEST_DSN` | database per `tests/integration`; senza, quei test vengono saltati |

L'app parte anche senza database raggiungibile: il pool si apre alla prima richiesta che ne ha
bisogno.

## API

Per provarla in locale, con `DATABASE_URL` verso Supabase (Session pooler) o verso il database
locale:

```bash
uvicorn app.main:app --reload       # documentazione interattiva su http://localhost:8000/docs
```

L'API non ha ancora un indirizzo pubblico: gli esempi qui sotto usano `<host>` al suo posto.

| Endpoint | Cosa restituisce |
|---|---|
| `GET /health` | `{"status": "ok"}`, senza interrogare il database |
| `GET /api/v1/instruments/{isin}?date=` | anagrafica, emittente, termini cedolari, regime fiscale e aliquote (redditi di capitale e diversi) alla data, cedola in maturazione |
| `GET /api/v1/instruments/{isin}?format=csv&header=false` | la stessa cosa in una riga CSV, per Google Sheets ed Excel |
| `GET /api/v1/instruments/{isin}/cash-flows` | calendario di cedole e rimborsi |
| `GET /api/v1/tax-rules?date=&tax_type=` | regole fiscali in vigore alla data; `tax_type` tra `CAPITAL_INCOME`, `CAPITAL_GAIN`, `STAMP_DUTY`, `IVAFE` |
| `GET /api/v1/fx/{valuta}?date=` | cambio di riferimento BCE alla data (festivi: ultimo giorno pubblicato, al massimo 7 giorni prima) |
| `GET /api/v1/fx/{valuta}?date=&rate_type=BDI_MONTHLY_AVG` | media mensile Banca d'Italia del mese (quella dei provvedimenti dell'Agenzia delle Entrate) |
| `GET /api/v1/ivafe?value=&currency=&country=&year=` | IVAFE su un prodotto finanziario estero (persone fisiche), con il dettaglio del calcolo |

Regole comuni:

- Senza `date` si usa la data odierna (ora italiana).
- `instruments/{isin}`, `fx` e `ivafe` accettano `format=csv`; `header=false` toglie la riga di
  intestazione.
- I cambi sono espressi in unità di valuta per 1 euro. Valute coperte: USD, GBP, CHF, JPY, CAD,
  AUD, SEK, NOK, DKK, CNY, HKD, SGD. Le date future vengono rifiutate.
- Google Sheets: `=IMPORTDATA("https://<host>/api/v1/instruments/IT0005671273?format=csv")`

### IVAFE

Parametri: `value` (valore di mercato in valuta), `country` (ISO 3166, Stato di detenzione),
`year` (dal 2013), `currency` (default `EUR`). Facoltativi: `held_from`/`held_to` per chi ha
posseduto il prodotto solo parte dell'anno, `share` per la quota di possesso (es. `0.5` se
cointestato), `fx_month` per scegliere un altro mese del cambio medio.

Aliquota: 2 per mille; dal 2024, 4 per mille per i prodotti detenuti negli Stati a regime
fiscale privilegiato del D.M. 4/5/1999. La risposta dà l'imposta al centesimo e arrotondata
all'euro; la soglia di 12 euro vale sul totale dell'anno e quindi non viene applicata al singolo
prodotto. Per Curaçao, Sint Maarten e Bonaire (ex Antille Olandesi) l'API non si pronuncia.

Scelte del progetto, dichiarate nella risposta, dove le fonti ufficiali tacciono: il cambio
è la media del mese in cui si rileva il valore (dicembre o il mese di vendita) e i giorni di
detenzione (primo e ultimo inclusi) si dividono per i giorni dell'anno (365 o 366).

### ETF, fondi e dividendi esteri (API Supabase)

Solo nell'API dentro Supabase (`supabase/migrations/20261218030000_funds_and_foreign_dividends.sql`),
per persone fisiche non imprenditori:

- `rpc/instrument?isin=IE00B4L5Y983` per un ETF aggiunge il blocco `fund` (domicilio, regime
  `UCITS` / `NON_UCITS_SUPERVISED` / `NON_UCITS_UNSUPERVISED`, quota in titoli di Stato) e il
  regime: `STANDARD` per armonizzati e non armonizzati UE/SEE vigilati (anche i guadagni da
  vendita sono redditi di capitale, quindi `capital_gain` è vuoto), `IRPEF_ORDINARY` per gli ETF
  non vigilati come quelli statunitensi.
- `rpc/fund_income?amount=1000&isin=IE00B4L5Y983&govt_share=0.4`: imposta su un provento o un
  guadagno (`amount` positivo) o perdita deducibile (`amount` negativo). La quota in titoli di
  Stato entra nella base al 48,08% (62,5% fino al 30/6/2014), cioè è tassata al 12,5%. Senza
  quota registrata va indicata in `govt_share` (0 per un ETF azionario): l'API non la indovina.
  Le perdite sono redditi diversi e la risposta lo spiega: non si compensano con i guadagni di
  ETF e fondi.
- `rpc/foreign_dividend?gross=100&country=US&treaty_at_source=true`: ritenuta estera (interna o
  limite della convenzione), eccedenza da chiedere a rimborso allo Stato estero, 26% italiano
  sul netto (con intermediario) o sul lordo (`intermediary=false`, posizione dell'Agenzia),
  netto finale. Stati coperti dal 2018: Stati Uniti, Germania, Francia, Svizzera, Paesi Bassi,
  Spagna, Regno Unito. Il credito d'imposta per le imposte estere non viene calcolato (vedi le
  note della risposta).

Dal 1° gennaio 2027 le norme citate nelle risposte (`reason`, `notes`, `legal_ref`) sono quelle
del nuovo TUIR (D.Lgs. 117/2026) e del testo unico versamenti e riscossione (D.Lgs. 33/2025);
per eventi fino al 31/12/2026 restano le vecchie (TUIR 1986, L. 77/1983, D.P.R. 600/1973).
Le aliquote non cambiano. Corrispondenze in `app/domain/legal_refs.py` e
`supabase/migrations/20261218060000_legal_refs_2027.sql`.

### Errori

Gli errori seguono RFC 7807 (`application/problem+json`) con un `type` stabile
`urn:norma:problem:<slug>`:

| Slug | Stato | Quando |
|---|---|---|
| `invalid-isin` | 422 | formato o cifra di controllo dell'ISIN errati |
| `invalid-currency`, `invalid-country` | 422 | codice ISO non valido (per i cambi anche `EUR`) |
| `invalid-parameter` | 422 | parametro fuori dominio; il dettaglio per campo è in `errors` |
| `invalid-holding-period` | 422 | periodo IVAFE fuori dall'anno o incoerente |
| `date-in-future` | 422 | cambio o periodo di detenzione nel futuro |
| `privileged-status-unknown` | 422 | Stato nato dalle ex Antille Olandesi |
| `instrument-not-found` | 404 | ISIN valido ma assente dal dataset |
| `fx-rate-not-found` | 404 | cambio mancante per quella valuta e data |
| `list-not-covered` | 404 | elenco degli Stati non ricostruito alla data |
| `rate-not-found` | 404 | nessuna aliquota registrata alla data |

## Cambi

I cambi di riferimento BCE dal 2012 stanno in `data/fx/ECB_REFERENCE/<VALUTA>.csv`, così come
pubblicati. Le medie mensili Banca d'Italia dal 2013, usate per l'IVAFE, stanno in
`data/fx/BDI_MONTHLY_AVG/`, una riga per mese datata al primo del mese. Per aggiornarli:

```bash
python scripts/fetch_ecb_fx.py   # scarica il file storico ufficiale BCE e aggiunge i giorni nuovi
python scripts/fetch_bdi_fx.py   # interroga l'API Banca d'Italia solo per i mesi mancanti
python scripts/validate_data.py && python scripts/sync_db.py
```

Entrambi gli script si fermano senza scrivere nulla se un valore già salvato cambiasse o
sparisse (salvo `--force`). Per aggiungere una valuta basta inserirla in `CURRENCIES` in
`scripts/fetch_ecb_fx.py`.

## Licenza

Da definire (codice e dati avranno licenze separate).
