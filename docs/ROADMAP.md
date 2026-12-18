# Norma — roadmap

Aggiornata il 15/12/2026: API spostata dentro Supabase.

Vincolo generale: solo servizi gratuiti, nessun piano a pagamento.

Legenda: `[ ]` da fare · `[x]` fatto · **Decisione** = scelta di Paolo prima di procedere.

## Dove siamo

- [x] Database migrato su Supabase (progetto **Norma**, eu-west-1, piano gratuito): schema in
  `supabase/migrations/`, RLS in sola lettura per l'API REST automatica, 48.272 righe caricate
  da `data/` con `scripts/sync_db.py`, security advisor senza segnalazioni.
- [x] Repository GitHub `valer0x/Norma` con CI (GitHub Actions): lint, tipi, test unitari e di
  integrazione su un PostgreSQL di servizio con le migrazioni di `supabase/migrations/`,
  validazione dei dati.
- [x] **Decisione (15/12/2026)**: l'API pubblica è Supabase stesso. Il calcolo (regime fiscale,
  cambi, IVAFE) è scritto come funzioni SQL nel database e Supabase le pubblica come endpoint
  REST: nessun server da ospitare. La webapp va su Vercel, dal repository git.
- [x] API pubblica online (vedi punto 1).
- [x] `db/schema.sql` eliminato (da includere nel prossimo commit).
- [ ] **Decisione**: cosa fare della FastAPI (`app/`). Oggi resta come riferimento; i test
  `tests/integration/test_sql_api.py` controllano che il regime fiscale in SQL dia gli stessi
  risultati di `app/domain/tax_engine.py`.

I prossimi obiettivi sono la **documentazione delle API** e la **webapp di dimostrazione**.

---

## 1. API pubblica su Supabase

Come funziona: Supabase espone ogni funzione SQL dello schema `public` come
`GET https://jqpqkvipymhhytggxirh.supabase.co/rest/v1/rpc/<funzione>?<parametri>`, con la chiave
pubblica (*publishable key*) nell'header `apikey` o nel parametro `?apikey=`. Le funzioni girano
con il ruolo `anon`, che può solo leggere.

- [x] Migrazione `supabase/migrations/20261215200000_public_api.sql`, applicata a Supabase:

  | Endpoint | Cosa restituisce |
  |---|---|
  | `rpc/instrument?isin=&as_of=` | anagrafica, emittente, regime fiscale e aliquote alla data, cedola in corso |
  | `rpc/cash_flows?isin=` | calendario di cedole e rimborsi (righe: filtrabili, anche in CSV) |
  | `rpc/tax_rules_at?as_of=` | regole fiscali in vigore alla data (righe: `&tax_type=eq.IVAFE`) |
  | `rpc/fx_rate?currency=&as_of=&rate_type=` | cambio BCE alla data o media mensile Banca d'Italia |
  | `rpc/ivafe?value=&country=&year=&currency=&held_from=&held_to=&share=&fx_month=` | IVAFE con il dettaglio del calcolo |

  `as_of` è facoltativo (default: oggi, ora italiana). Anche le tabelle sono leggibili
  direttamente, es. `/rest/v1/instruments?select=isin,name`.
- [x] Errori applicativi con stato HTTP 404 o 422 e corpo
  `{"code": "invalid-isin", "message": ..., "details": ..., "hint": null}`; `code` è uno slug
  stabile. Gli errori di PostgREST stesso (parametro mancante, tipo sbagliato) hanno un codice
  `PGRST...` o SQLSTATE.
- [x] Test: `tests/integration/test_sql_api.py` (59 test sulle funzioni SQL con il dataset reale,
  nella CI esistente).
- [x] CORS già aperto da Supabase; schema `norma_private` (funzioni di supporto) non esposto.
- [x] Pausa di Supabase dopo 7 giorni senza richieste: `.github/workflows/keep-alive.yml` lancia
  ogni giorno gli smoke test contro l'API pubblica.
- [ ] Limiti noti del piano gratuito: nessun limite di richieste per IP sulle GET (si possono
  limitare solo le scritture) e quota mensile di traffico in uscita; URL con l'id del progetto
  (il dominio personalizzato è a pagamento).
- [ ] Google Sheets: `IMPORTDATA` non può mandare l'header `Accept: text/csv`, quindi oggi riceve
  JSON. Da valutare se serve un formato CSV raggiungibile con il solo URL.
- [ ] README: sezione API riscritta sugli endpoint Supabase.

---

## 2. Documentazione delle API

Obiettivo: chi arriva capisce cosa fa Norma e sa usare ogni endpoint senza leggere il codice.

- [ ] **Decisione**: lingua (solo italiano, o italiano + inglese).
- [ ] Contratto OpenAPI scritto a mano (`docs/openapi.yaml`): quello generato da Supabase non è
  leggibile con la chiave pubblica. Gli esempi di `app/api/v1.py` (`_examples`, `_scenarios`)
  sono un buon punto di partenza.
- [ ] Riferimento interattivo (Swagger UI, Redoc o Scalar) con il pulsante "prova" verso l'API
  pubblica.
- [ ] Pagine di guida:
  - introduzione: cosa fa Norma, per chi è (commercialisti, sviluppatori, investitori con
    Excel/Sheets), avvertenza "non è consulenza fiscale";
  - guida rapida: primo esempio con `curl`, Google Sheets (`IMPORTDATA`) ed Excel (Power Query);
  - una pagina per endpoint: parametri, risposta JSON e CSV, errori, riferimento normativo;
  - fonti e aggiornamento dei dati (MEF, BCE, Banca d'Italia, Gazzetta Ufficiale) e scelte del
    progetto dove le fonti tacciono (vedi README, sezione IVAFE);
  - errori: tabella dei `code` restituiti dalle funzioni.

---

## 3. Webapp di dimostrazione

Obiettivo: provare Norma dal browser, senza scrivere URL. L'API è in sola lettura, quindi la
webapp può chiamarla direttamente senza rischi per i dati.

- [x] Prima versione in `landing/demo.html` (pagina non indicizzata, per i contatti privati):
  scheda titolo con calendario cedole, IVAFE passo per passo, cambi, chiamata `curl` equivalente.
- [ ] Moduli guidati:
  - ricerca per ISIN → scheda dello strumento e calendario cedole;
  - aliquote in vigore a una data;
  - convertitore di cambio BCE / media mensile Banca d'Italia;
  - calcolatore IVAFE con il calcolo spiegato passo per passo.
- [ ] Sotto ogni risultato la chiamata equivalente: `curl` fatto, formula Google Sheets da fare.
- [ ] Messaggi d'errore leggibili, ricavati dai campi `message` e `details` degli errori.
- [x] **Decisione**: webapp su Vercel (piano gratuito), collegata al repository git. Chiama
  Supabase direttamente dal browser con la chiave pubblica.
- [ ] Controllo su mobile e accessibilità di base (contrasto, tastiera).

**Fatto quando:** webapp e documentazione sono online e ogni endpoint è provabile dal browser.

---

## 4. Test dell'API pubblica

Regola: i test di `tests/integration` svuotano le tabelle in una transazione annullata, quindi
**non vanno mai lanciati contro Supabase**. Contro l'API pubblica solo richieste HTTP in lettura.

- [x] `tests/smoke/`, attivi solo con `NORMA_API_BASE_URL` e `NORMA_API_KEY` (chiave pubblica): un test per endpoint con valori noti
  da `data/` (es. `IT0005671273`, `USD` al 2025-12-31 = `1.175`, IVAFE al 2 e al 4 per mille),
  e ogni `code` d'errore.
- [ ] Test generati dal contratto OpenAPI (es. Schemathesis): nessuna risposta 500.
- [ ] `scripts/check_public_api.py`: confronta un campione di `data/` con le risposte dell'API,
  da lanciare dopo ogni `sync_db.py`.
- [ ] Monitor di disponibilità gratuito con avviso via email; tempi di risposta annotati nel
  README.
- [ ] Nella CI esistente: smoke test contro Supabase dopo ogni nuova migrazione.

---

## 5. ETF, fondi esteri e azioni estere

Obiettivo: coprire gli errori più frequenti dei dichiaranti fai da te.

- [x] Migrazione `supabase/migrations/20261218030000_funds_and_foreign_dividends.sql` (applicata
  su Supabase e dati caricati il 18/12/2026): ETF in
  `rpc/instrument`, `rpc/fund_income`, `rpc/foreign_dividend`, tabella `dividend_withholding`.
- [x] Dati: tre ETF di esempio, regime del fondo, ritenute estere e convenzioni di sette Stati.
- [x] Test: `tests/unit/test_funds_dividends.py`, `tests/integration/test_sql_funds_dividends.py`.
- [x] Quote in titoli di Stato di 14 ETF obbligazionari iShares (più l'MSCI World) dai Report
  White List BlackRock, II sem. 2025 - II sem. 2026 (18/12/2026).
- [x] Sito: landing con ETF e dividendi esteri; demo con calcolatori "ETF" e "Dividendo estero".
- [ ] Aggiornare le quote ogni semestre (gennaio e luglio) e aggiungere Vanguard, Xtrackers,
  Amundi (pubblicano documenti analoghi).
- [ ] Altri Stati per i dividendi (Belgio, Danimarca, Irlanda, Canada, Giappone...) e ritenute
  interne dalle fonti ufficiali dei singoli Stati invece che da PwC.
- [ ] Smoke test dei due nuovi endpoint, dopo l'applicazione della migrazione.
- [x] Riferimenti normativi dal 2027 (D.Lgs. 33/2025 e nuovo TUIR D.Lgs. 117/2026): migrazione
  `20261218060000_legal_refs_2027.sql` (`norma_private.law_ref`, replica in
  `app/domain/legal_refs.py`) e nuove righe di `tax_rules` dal 1/1/2027 (aliquote invariate).
  Corrispondenze verificate su Normattiva il 18/12/2026, elencate nelle fonti
  `DLGS_33_2025` e `DLGS_117_2026_TUIR`.
- [ ] Poi: ETC/ETN (redditi diversi, compensano le minusvalenze), obbligazioni estere e
  sovranazionali, conti esteri, cripto.

---

## Ordine consigliato

1 (API, fatto) → 4 (smoke test, brevi) → 2 (documentazione) → 3 (webapp).
