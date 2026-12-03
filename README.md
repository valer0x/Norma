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

## Licenza

Da definire (codice e dati avranno licenze separate).
