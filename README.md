# Norma

Dati anagrafici e regole fiscali italiane normalizzate sugli strumenti finanziari, con storico
(*Time-Travel*): quale aliquota, quale White List, quale cambio valevano **a una certa data**.

> **Stato: MVP in costruzione.** Perimetro attuale: Titoli di Stato italiani, regole fiscali
> (redditi di capitale, bollo, IVAFE), White List, cambi di riferimento BCE.

> **Avvertenza.** I dati sono forniti a scopo informativo e non costituiscono consulenza fiscale.
> Ogni regola riporta la propria fonte normativa: verificala prima di usarla in una dichiarazione.

## Struttura

```
data/        dataset versionati (Data-as-Code) + JSON Schema in data/_schemas/
db/          schema PostgreSQL (SCD Type 2) e smoke test
scripts/     validazione dati, sync verso il DB, fetcher di fonti pubbliche
app/         API FastAPI (core) — app/domain contiene la logica condivisa
tests/       pytest: unit, validazione dati, fixture sintetiche
```

## Convenzioni dei dati

- **Mai float.** Aliquote e importi sono stringhe decimali: nei file YAML vanno tra virgolette
  (`rate: "0.26"`). Le aliquote sono frazioni: `"0.125"` = 12,5%.
- **Storico SCD2.** Ogni versione vale nell'intervallo `[valid_from, valid_to)`; `valid_to` vuoto
  = versione in vigore. Per cambiare una regola si chiude la versione precedente con
  `valid_to` = data di inizio della nuova, e se ne aggiunge una nuova.
- **Ogni fatto ha una fonte.** `source_id` rimanda a `data/sources.yaml`.
- CSV in UTF-8 senza BOM; cella vuota = valore assente.

## Sviluppo

```bash
python -m venv .venv            # su OneDrive conviene creare il venv fuori dalla cartella sincronizzata
.venv/Scripts/activate          # Windows (Linux/macOS: source .venv/bin/activate)
pip install -e ".[dev]"

python scripts/validate_data.py # valida data/
pytest                          # test
ruff check . && mypy            # lint e tipi
```

Database locale (richiede Docker):

```bash
docker compose up -d
docker compose exec db psql -U norma -v ON_ERROR_STOP=1 -f /smoke_test.sql

# Carica data/ nel database (valida prima; tutto o niente; rilanciabile senza effetti)
export DATABASE_URL="host=localhost user=norma password=norma dbname=norma"
python scripts/sync_db.py --dry-run   # mostra cosa cambierebbe
python scripts/sync_db.py             # applica

# Test di integrazione contro il database
NORMA_TEST_DSN="$DATABASE_URL" pytest tests/integration
```

## API

```bash
export DATABASE_URL="host=localhost user=norma password=norma dbname=norma"
uvicorn app.main:app --reload       # documentazione interattiva su http://localhost:8000/docs
```

| Endpoint | Cosa restituisce |
|---|---|
| `GET /api/v1/instruments/{isin}?date=` | anagrafica, regime fiscale e aliquote alla data, cedola in maturazione |
| `GET /api/v1/instruments/{isin}?format=csv&header=false` | la stessa cosa in una riga CSV, per Google Sheets ed Excel |
| `GET /api/v1/instruments/{isin}/cash-flows` | calendario di cedole e rimborsi |
| `GET /api/v1/tax-rules?date=&tax_type=` | regole fiscali in vigore alla data |
| `GET /api/v1/fx/{valuta}?date=` | cambio di riferimento BCE alla data (festivi: ultimo giorno pubblicato) |

Google Sheets: `=IMPORTDATA("https://<host>/api/v1/instruments/IT0005671273?format=csv")`

## Cambi BCE

I cambi di riferimento BCE dal 2012 stanno in `data/fx/ECB_REFERENCE/<VALUTA>.csv`, così come
pubblicati (unità di valuta per 1 euro). Per aggiornarli, poi validare e sincronizzare:

```bash
python scripts/fetch_ecb_fx.py   # scarica il file storico ufficiale e aggiunge i giorni nuovi
```

Lo script si ferma senza scrivere nulla se un valore già salvato cambiasse o sparisse.

Gli errori seguono RFC 7807 (`application/problem+json`). Senza `date` si usa la data odierna
(ora italiana).

## Licenza

Da definire (codice e dati avranno licenze separate).
