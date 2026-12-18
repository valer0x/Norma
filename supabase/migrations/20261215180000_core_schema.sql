-- =============================================================================
-- Norma — schema core PostgreSQL (>= 15), prima migrazione Supabase
-- -----------------------------------------------------------------------------
-- Convenzioni
--   * Valori finanziari sempre NUMERIC, mai FLOAT/REAL/DOUBLE.
--   * Aliquote e tassi sono FRAZIONI decimali: 0.125000 = 12,5%.
--   * Importi cedolari espressi "per 100 di nominale".
--   * SCD Type 2: intervallo semiaperto [valid_from, valid_to).
--       valid_to NULL  = versione corrente (aperta).
--       Le sovrapposizioni sono impedite da vincoli EXCLUDE (GiST) DEFERRABLE,
--       così la sync può chiudere la versione vecchia e aprire la nuova
--       nello stesso transaction senza preoccuparsi dell'ordine.
--       La chiave naturale (entità, valid_from) è UNIQUE e fa da arbitro
--       per gli upsert idempotenti (INSERT ... ON CONFLICT DO UPDATE).
--   * Le serie puntuali (cambi, indici, tassi di riferimento) NON sono SCD2:
--     ogni osservazione è un fatto datato; il Time-Travel è un lookup "as-of"
--     (ultima osservazione con data <= data richiesta).
-- =============================================================================

-- Niente BEGIN/COMMIT: Supabase applica ogni migrazione in una transazione,
-- e lo stesso vale per psql con --single-transaction.

-- Estensioni nello schema "extensions" (convenzione Supabase): fuori dallo
-- schema public esposto dall'API REST automatica.
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA extensions;   -- '=' su scalari dentro EXCLUDE/GiST

-- =============================================================================
-- 1. Funzioni di validazione e domini
-- =============================================================================

-- ISIN (ISO 6166): 2 lettere paese + 9 alfanumerici + check digit Luhn
-- (lettere convertite A=10 ... Z=35). Difesa in profondità: la stessa regola
-- vive in Pydantic e in scripts/validate_data.py.
CREATE OR REPLACE FUNCTION isin_is_valid(p text) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE
SET search_path = ''
AS $$
DECLARE
    digits text := '';
    ch     text;
    d      int;
    total  int := 0;
    dbl    boolean := true;   -- si raddoppia partendo dalla cifra più a destra del payload
BEGIN
    IF p !~ '^[A-Z]{2}[A-Z0-9]{9}[0-9]$' THEN
        RETURN false;
    END IF;
    FOR i IN 1..11 LOOP
        ch := substr(p, i, 1);
        IF ch ~ '[0-9]' THEN
            digits := digits || ch;
        ELSE
            digits := digits || (ascii(ch) - 55)::text;
        END IF;
    END LOOP;
    FOR i IN REVERSE length(digits)..1 LOOP
        d := substr(digits, i, 1)::int;
        IF dbl THEN
            d := d * 2;
            IF d > 9 THEN d := d - 9; END IF;
        END IF;
        total := total + d;
        dbl := NOT dbl;
    END LOOP;
    RETURN (10 - total % 10) % 10 = substr(p, 12, 1)::int;
END;
$$;

-- LEI (ISO 17442): 18 alfanumerici + 2 check digit, ISO 7064 MOD 97-10.
CREATE OR REPLACE FUNCTION lei_is_valid(p text) RETURNS boolean
LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE
SET search_path = ''
AS $$
DECLARE
    r  int := 0;
    ch text;
BEGIN
    IF p !~ '^[A-Z0-9]{18}[0-9]{2}$' THEN
        RETURN false;
    END IF;
    FOR i IN 1..20 LOOP
        ch := substr(p, i, 1);
        IF ch ~ '[0-9]' THEN
            r := (r * 10 + ch::int) % 97;
        ELSE
            r := (r * 100 + ascii(ch) - 55) % 97;
        END IF;
    END LOOP;
    RETURN r = 1;
END;
$$;

CREATE DOMAIN isin_code     AS text CHECK (isin_is_valid(VALUE));
CREATE DOMAIN lei_code      AS text CHECK (lei_is_valid(VALUE));
CREATE DOMAIN country_code  AS text CHECK (VALUE ~ '^[A-Z]{2}$');   -- ISO 3166-1 alpha-2
CREATE DOMAIN currency_code AS text CHECK (VALUE ~ '^[A-Z]{3}$');   -- ISO 4217
CREATE DOMAIN tax_rate      AS numeric(9,6) CHECK (VALUE >= 0 AND VALUE <= 1);
CREATE DOMAIN share_ratio   AS numeric(9,6) CHECK (VALUE >= 0 AND VALUE <= 1);

CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

-- =============================================================================
-- 2. Provenienza dei dati (fonti normative e istituzionali)
-- =============================================================================
-- Ogni fatto fiscale deve poter citare la propria fonte: è ciò che rende
-- il dato utilizzabile da un commercialista.
CREATE TABLE sources (
    source_id    text PRIMARY KEY,           -- es. 'DM_1996_09_04', 'ECB_EXR', 'MEF_DEBT_ISSUANCE'
    publisher    text NOT NULL,              -- MEF, BANCA_ITALIA, BCE, ADE, ISTAT, GLEIF, EMITTENTE
    title        text NOT NULL,
    legal_ref    text,                       -- riferimento normativo testuale (D.M., D.Lgs., art. TUIR)
    url          text,
    published_on date,
    notes        text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- =============================================================================
-- 3. Anagrafiche di base
-- =============================================================================
CREATE TABLE countries (
    country_code country_code PRIMARY KEY,
    name_it      text NOT NULL,
    name_en      text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- Catalogo delle serie di riferimento (indici inflazione, tassi).
-- Definito qui perché instruments lo referenzia (BTP Italia, BTP€i, CCTeu).
CREATE TABLE reference_series (
    series_code text PRIMARY KEY,            -- es. 'FOI_EX_TOBACCO', 'HICP_EX_TOBACCO_EA', 'EURIBOR_6M', 'ECB_MRO'
    name        text NOT NULL,
    publisher   text NOT NULL,               -- ISTAT, EUROSTAT, EMMI, BCE
    frequency   text NOT NULL CHECK (frequency IN ('DAILY', 'MONTHLY')),
    unit        text NOT NULL CHECK (unit IN ('INDEX', 'RATE')),
    base_period text,                        -- es. '2015=100'
    source_id   text REFERENCES sources,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE issuers (
    issuer_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- Chiave naturale stabile usata nei file data/ e dagli upsert della sync
    issuer_code  text NOT NULL UNIQUE CHECK (issuer_code ~ '^[A-Z0-9_]{2,40}$'),   -- es. 'IT_REPUBBLICA'
    lei          lei_code UNIQUE,            -- NULL ammesso: non tutti gli emittenti sovrani hanno LEI
    name         text NOT NULL,
    issuer_type  text NOT NULL CHECK (issuer_type IN (
                     'SOVEREIGN',            -- Stato centrale
                     'SUB_SOVEREIGN',        -- enti territoriali
                     'SUPRANATIONAL',        -- BEI, BIRS, ...
                     'AGENCY',
                     'FINANCIAL',
                     'CORPORATE',
                     'FUND_MANAGER',         -- emittente/gestore di ETF
                     'ETP_VEHICLE')),        -- veicolo di ETC/ETN
    country_code country_code REFERENCES countries,
    -- Organismo internazionale costituito con accordi resi esecutivi in Italia:
    -- condizione per l'aliquota ridotta sui titoli sovranazionali.
    is_intl_org_ratified_it boolean NOT NULL DEFAULT false,
    source_id    text REFERENCES sources,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_issuer_country
        CHECK (issuer_type = 'SUPRANATIONAL' OR country_code IS NOT NULL),
    CONSTRAINT ck_intl_org_only_supranational
        CHECK (NOT is_intl_org_ratified_it OR issuer_type = 'SUPRANATIONAL')
);
CREATE INDEX ix_issuers_country ON issuers (country_code);
CREATE INDEX ix_issuers_type    ON issuers (issuer_type);

-- -----------------------------------------------------------------------------
-- Strumenti: solo identità e termini contrattuali (immutabili o quasi).
-- Tutto ciò che è fiscale e cambia nel tempo sta in instrument_fiscal_attributes.
-- -----------------------------------------------------------------------------
CREATE TABLE instruments (
    isin              isin_code PRIMARY KEY,
    name              text NOT NULL,
    instrument_class  text NOT NULL CHECK (instrument_class IN ('BOND', 'ETF', 'ETC', 'ETN')),
    product_line      text,                  -- es. 'BTP','BOT','CCTEU','CTZ','BTP_ITALIA','BTP_EI','BTP_VALORE','BTP_GREEN'
    issuer_id         bigint NOT NULL REFERENCES issuers,
    currency          currency_code NOT NULL,
    status            text NOT NULL DEFAULT 'ACTIVE'
                          CHECK (status IN ('ACTIVE', 'MATURED', 'REDEEMED_EARLY', 'DELISTED')),

    -- Termini obbligazionari (NULL per ETF/ETC)
    issue_date        date,
    maturity_date     date,
    is_perpetual      boolean NOT NULL DEFAULT false,
    coupon_type       text CHECK (coupon_type IN
                          ('FIXED', 'FLOATING', 'ZERO', 'INFLATION_LINKED', 'STEP_UP', 'STEP_DOWN')),
    coupon_frequency  smallint CHECK (coupon_frequency IN (0, 1, 2, 4, 12)),
    day_count         text CHECK (day_count IN ('ACT/ACT_ICMA', '30/360', 'ACT/360', 'ACT/365F')),
    min_denomination  numeric(18,2) CHECK (min_denomination > 0),   -- taglio minimo negoziabile
    floating_series   text REFERENCES reference_series,             -- es. EURIBOR_6M per CCTeu
    floating_spread   numeric(9,6),
    inflation_series  text REFERENCES reference_series,             -- FOI / HICP ex tabacchi

    -- Fondi / ETP
    fund_domicile     country_code REFERENCES countries,

    source_id         text REFERENCES sources,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT ck_bond_terms CHECK (
        instrument_class <> 'BOND'
        OR (coupon_type IS NOT NULL AND issue_date IS NOT NULL
            AND (maturity_date IS NOT NULL OR is_perpetual))),
    CONSTRAINT ck_maturity_after_issue CHECK (
        maturity_date IS NULL OR issue_date IS NULL OR maturity_date > issue_date),
    CONSTRAINT ck_perpetual_no_maturity CHECK (NOT is_perpetual OR maturity_date IS NULL),
    CONSTRAINT ck_no_coupon_for_etf_etc CHECK (
        instrument_class NOT IN ('ETF', 'ETC') OR coupon_type IS NULL),
    CONSTRAINT ck_floating_terms CHECK (
        coupon_type IS DISTINCT FROM 'FLOATING' OR floating_series IS NOT NULL),
    CONSTRAINT ck_inflation_terms CHECK (
        coupon_type IS DISTINCT FROM 'INFLATION_LINKED' OR inflation_series IS NOT NULL)
);
CREATE INDEX ix_instruments_issuer   ON instruments (issuer_id);
CREATE INDEX ix_instruments_class    ON instruments (instrument_class, product_line);
CREATE INDEX ix_instruments_maturity ON instruments (maturity_date) WHERE instrument_class = 'BOND';

-- =============================================================================
-- 4. Tabelle SCD Type 2 (Time-Travel)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Copertura delle liste: da quale data ciascuna lista è ricostruita per intero.
-- Senza copertura, l'assenza di uno Stato non dimostra nulla: le query devono
-- rispondere "non lo so" e non "fuori lista" (che vorrebbe dire aliquota piena).
-- -----------------------------------------------------------------------------
CREATE TABLE list_coverage (
    list_code    text PRIMARY KEY
                     CHECK (list_code IN ('IT_WHITE_LIST', 'IT_PRIVILEGED_TAX_DM_1999')),
    known_from   date NOT NULL,
    source_id    text NOT NULL REFERENCES sources,
    notes        text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- -----------------------------------------------------------------------------
-- Liste di Stati (White List ex D.M. 4/9/1996 e successivi aggiornamenti;
-- list_code lascia spazio ad altre liste con effetti fiscali, es. gli Stati a
-- fiscalità privilegiata del D.M. 4/5/1999, per i quali dal 2024 l'IVAFE è
-- al 4 per mille: art. 19 c. 20-bis D.L. 201/2011).
-- -----------------------------------------------------------------------------
CREATE TABLE countries_whitelist (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    country_code country_code NOT NULL REFERENCES countries,
    list_code    text NOT NULL DEFAULT 'IT_WHITE_LIST'
                     CHECK (list_code IN ('IT_WHITE_LIST', 'IT_PRIVILEGED_TAX_DM_1999')),
    valid_from   date NOT NULL,
    valid_to     date,
    validity     daterange GENERATED ALWAYS AS (daterange(valid_from, valid_to, '[)')) STORED,
    source_id    text NOT NULL REFERENCES sources,
    notes        text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_whitelist_range CHECK (valid_to IS NULL OR valid_to > valid_from),
    CONSTRAINT uq_whitelist_version UNIQUE (country_code, list_code, valid_from),
    CONSTRAINT ex_whitelist_no_overlap
        EXCLUDE USING gist (country_code WITH =, list_code WITH =, validity WITH &&)
        DEFERRABLE INITIALLY DEFERRED
);
-- "Quali Stati erano in lista alla data D?"
CREATE INDEX ix_whitelist_list_validity ON countries_whitelist USING gist (list_code, validity);
-- Fast path per la versione corrente (nessun ?date=). Non UNIQUE di proposito:
-- l'unicità della versione aperta è già garantita da EXCLUDE (differito),
-- mentre un indice UNIQUE scatterebbe subito a metà sync. Vale anche sotto.
CREATE INDEX ix_whitelist_current
    ON countries_whitelist (country_code, list_code) WHERE valid_to IS NULL;

-- -----------------------------------------------------------------------------
-- Regole fiscali: (tipo imposta, regime, tipo contribuente) -> aliquota nel tempo.
--
-- La CLASSIFICAZIONE di uno strumento in un regime (es. titolo di Stato di un
-- Paese white list -> 'REDUCED_GOVT') è calcolata dal motore fiscale in
-- app/domain a partire da issuer_type, countries_whitelist alla data e
-- instrument_fiscal_attributes. Questa tabella dice solo QUANTO vale ciascun
-- regime in ciascun periodo.
--
-- Risoluzione taxpayer_type: la riga specifica (NATURAL_PERSON / LEGAL_ENTITY)
-- prevale su 'ANY'.
-- -----------------------------------------------------------------------------
CREATE TABLE tax_rules (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tax_type      text NOT NULL CHECK (tax_type IN (
                      'CAPITAL_INCOME',      -- interessi, cedole, scarto di emissione, proventi OICR
                      'CAPITAL_GAIN',        -- plusvalenze (redditi diversi)
                      'STAMP_DUTY',          -- imposta di bollo su prodotti finanziari
                      'IVAFE')),             -- imposta sul valore delle attività finanziarie estere
    regime_code   text NOT NULL,             -- es. 'REDUCED_GOVT', 'STANDARD', 'DEFAULT', 'PRIVILEGED_TAX_STATE'
    taxpayer_type text NOT NULL DEFAULT 'ANY'
                      CHECK (taxpayer_type IN ('ANY', 'NATURAL_PERSON', 'LEGAL_ENTITY')),
    rate          tax_rate NOT NULL,
    min_amount    numeric(14,2) CHECK (min_amount >= 0),     -- minimo annuo, se previsto
    max_amount    numeric(14,2) CHECK (max_amount >= 0),     -- tetto annuo, se previsto
    valid_from    date NOT NULL,
    valid_to      date,
    validity      daterange GENERATED ALWAYS AS (daterange(valid_from, valid_to, '[)')) STORED,
    description   text NOT NULL,
    legal_ref     text NOT NULL,             -- obbligatorio: niente aliquote senza norma
    source_id     text NOT NULL REFERENCES sources,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_tax_rules_range  CHECK (valid_to IS NULL OR valid_to > valid_from),
    CONSTRAINT ck_tax_rules_minmax CHECK (min_amount IS NULL OR max_amount IS NULL OR max_amount >= min_amount),
    CONSTRAINT uq_tax_rules_version UNIQUE (tax_type, regime_code, taxpayer_type, valid_from),
    CONSTRAINT ex_tax_rules_no_overlap
        EXCLUDE USING gist (tax_type WITH =, regime_code WITH =, taxpayer_type WITH =, validity WITH &&)
        DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_tax_rules_current
    ON tax_rules (tax_type, regime_code, taxpayer_type) WHERE valid_to IS NULL;

-- -----------------------------------------------------------------------------
-- Attributi fiscali dello strumento che cambiano nel tempo.
--   * fund_regime: ETF armonizzato UCITS vs non armonizzato (vigilato o no)
--   * govt_bond_share: quota investita in titoli di Stato / white list,
--     aggiornata semestralmente dal gestore; determina la parte di provento
--     tassata al 12,5%.
--   * tax_reference_price: prezzo di emissione ai fini fiscali (scarto di
--     emissione), che può cambiare con le riaperture.
--   * regime_override: forzatura documentata (es. titoli equiparati).
-- -----------------------------------------------------------------------------
CREATE TABLE instrument_fiscal_attributes (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    isin                isin_code NOT NULL REFERENCES instruments,
    fund_regime         text CHECK (fund_regime IN
                            ('UCITS', 'NON_UCITS_SUPERVISED', 'NON_UCITS_UNSUPERVISED')),
    govt_bond_share     share_ratio,
    tax_reference_price numeric(12,6) CHECK (tax_reference_price > 0),   -- per 100 nominali
    regime_override     text,
    override_reason     text,
    valid_from          date NOT NULL,
    valid_to            date,
    validity            daterange GENERATED ALWAYS AS (daterange(valid_from, valid_to, '[)')) STORED,
    source_id           text NOT NULL REFERENCES sources,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_ifa_range    CHECK (valid_to IS NULL OR valid_to > valid_from),
    CONSTRAINT ck_ifa_override CHECK (regime_override IS NULL OR override_reason IS NOT NULL),
    CONSTRAINT uq_ifa_version UNIQUE (isin, valid_from),
    CONSTRAINT ex_ifa_no_overlap
        EXCLUDE USING gist (isin WITH =, validity WITH &&)
        DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX ix_ifa_current ON instrument_fiscal_attributes (isin) WHERE valid_to IS NULL;

-- =============================================================================
-- 5. Flussi cedolari e di capitale
-- =============================================================================
-- Una riga per flusso. Per i variabili/indicizzati le cedole future sono
-- 'PROJECTED' finché il tasso non è fissato ('FIXED'), poi 'PAID'.
CREATE TABLE coupon_schedules (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    isin                 isin_code NOT NULL REFERENCES instruments,
    flow_type            text NOT NULL CHECK (flow_type IN (
                             'COUPON',
                             'PRINCIPAL',               -- rimborso (anche parziale/amortizing)
                             'INFLATION_REVALUATION',   -- rivalutazione capitale (es. BTP Italia)
                             'LOYALTY_PREMIUM')),       -- premio fedeltà (BTP Italia/Valore/Più)
    accrual_start        date,
    accrual_end          date,
    payment_date         date NOT NULL,
    record_date          date,
    annual_rate          numeric(12,8),                 -- tasso annuo lordo (frazione); NULL se non cedola
    gross_amount_per_100 numeric(20,10),                -- importo lordo per 100 nominali
    index_ratio          numeric(16,10) CHECK (index_ratio > 0),   -- coefficiente di indicizzazione
    status               text NOT NULL DEFAULT 'PROJECTED'
                             CHECK (status IN ('PROJECTED', 'FIXED', 'PAID', 'CANCELLED')),
    fixed_on             date,                          -- data di fixing del tasso (variabili)
    source_id            text REFERENCES sources,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_coupon_accrual CHECK (
        flow_type <> 'COUPON'
        OR (accrual_start IS NOT NULL AND accrual_end IS NOT NULL AND accrual_end > accrual_start)),
    CONSTRAINT ck_coupon_amount_known CHECK (
        status NOT IN ('FIXED', 'PAID') OR gross_amount_per_100 IS NOT NULL),
    -- Chiave naturale per upsert idempotenti dalla pipeline Data-as-Code
    CONSTRAINT uq_coupon_flow UNIQUE (isin, flow_type, payment_date),
    -- Nessuna sovrapposizione di periodi cedolari per lo stesso titolo
    CONSTRAINT ex_coupon_periods_no_overlap
        EXCLUDE USING gist (isin WITH =, daterange(accrual_start, accrual_end, '[)') WITH &&)
        WHERE (flow_type = 'COUPON' AND status <> 'CANCELLED')
        DEFERRABLE INITIALLY DEFERRED   -- la sync può correggere i periodi in qualsiasi ordine
);
-- Calendario cedole su un intervallo di date (tutti i titoli)
CREATE INDEX ix_coupons_payment_date ON coupon_schedules (payment_date) INCLUDE (isin, flow_type);
-- Rateo alla data D: periodo cedolare che contiene D (usato dal calcolo Pro)
CREATE INDEX ix_coupons_accrual
    ON coupon_schedules USING gist (isin, daterange(accrual_start, accrual_end, '[)'))
    WHERE flow_type = 'COUPON';

-- =============================================================================
-- 6. Serie puntuali: indici, tassi di riferimento, cambi
-- =============================================================================

-- Osservazioni di serie (FOI, HICP, Euribor, tassi BCE).
-- published_on + revision consentono il Time-Travel "come era noto alla data"
-- (bitemporale leggero): utile quando un indice viene rivisto.
CREATE TABLE reference_observations (
    series_code  text NOT NULL REFERENCES reference_series,
    obs_date     date NOT NULL,              -- per serie mensili: primo giorno del mese
    revision     smallint NOT NULL DEFAULT 0 CHECK (revision >= 0),
    value        numeric(20,8) NOT NULL,     -- livello indice o tasso (frazione)
    published_on date NOT NULL,
    source_id    text REFERENCES sources,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (series_code, obs_date, revision)
);
-- La PK copre il lookup as-of: WHERE series_code = ? AND obs_date <= ? ORDER BY obs_date DESC

-- Cambi ufficiali contro EUR (quotazione "incerto per certo": unità di valuta per 1 EUR).
CREATE TABLE fx_rates (
    currency      currency_code NOT NULL CHECK (currency <> 'EUR'),
    rate_type     text NOT NULL CHECK (rate_type IN (
                      'ECB_REFERENCE',       -- tassi di riferimento BCE (giornalieri)
                      'BDI_DAILY',           -- cambi giornalieri Banca d'Italia
                      'BDI_MONTHLY_AVG')),   -- medie mensili Banca d'Italia (rate_date = 1° del mese)
    rate_date     date NOT NULL,
    units_per_eur numeric(20,10) NOT NULL CHECK (units_per_eur > 0),
    source_id     text REFERENCES sources,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (currency, rate_type, rate_date)
);
-- La PK copre il lookup as-of con scansione all'indietro (festivi e weekend inclusi).

-- Helper: cambio valido alla data (ultima quotazione disponibile <= p_date).
CREATE OR REPLACE FUNCTION fx_rate_as_of(p_currency text, p_rate_type text, p_date date)
RETURNS TABLE (rate_date date, units_per_eur numeric)
LANGUAGE sql STABLE PARALLEL SAFE
SET search_path = ''
AS $$
    SELECT f.rate_date, f.units_per_eur
    FROM public.fx_rates f
    WHERE f.currency = p_currency
      AND f.rate_type = p_rate_type
      AND f.rate_date <= p_date
    ORDER BY f.rate_date DESC
    LIMIT 1;
$$;

-- =============================================================================
-- 7. Trigger updated_at
-- =============================================================================
DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'sources', 'countries', 'reference_series', 'issuers', 'instruments',
        'list_coverage', 'countries_whitelist', 'tax_rules', 'instrument_fiscal_attributes',
        'coupon_schedules', 'reference_observations', 'fx_rates'
    ] LOOP
        EXECUTE format(
            'CREATE TRIGGER trg_%s_updated_at BEFORE UPDATE ON %I
             FOR EACH ROW EXECUTE FUNCTION set_updated_at()', t, t);
    END LOOP;
END;
$$;


-- =============================================================================
-- Esempi di query Time-Travel (riferimento per i repository dell'app)
-- =============================================================================
-- Paese in White List alla data (prima controllare list_coverage.known_from <= data,
-- altrimenti la risposta è "non lo so"):
--   SELECT EXISTS (
--     SELECT 1 FROM countries_whitelist
--     WHERE country_code = 'DE' AND list_code = 'IT_WHITE_LIST'
--       AND validity @> DATE '2019-06-30');
--
-- Aliquota vigente alla data (specifico prevale su ANY):
--   SELECT rate, max_amount FROM tax_rules
--   WHERE tax_type = 'STAMP_DUTY' AND regime_code = 'DEFAULT'
--     AND taxpayer_type IN ('LEGAL_ENTITY', 'ANY')
--     AND validity @> DATE '2023-12-31'
--   ORDER BY (taxpayer_type = 'ANY')          -- false (specifico) prima
--   LIMIT 1;
--
-- Attributi fiscali di un ETF alla data:
--   SELECT * FROM instrument_fiscal_attributes
--   WHERE isin = :isin AND validity @> :d;
--
-- Cedola in maturazione alla data (base del rateo):
--   SELECT * FROM coupon_schedules
--   WHERE isin = :isin AND flow_type = 'COUPON'
--     AND daterange(accrual_start, accrual_end, '[)') @> :d;
--
-- Cambio USD al 31/12 (es. valorizzazione IVAFE):
--   SELECT * FROM fx_rate_as_of('USD', 'ECB_REFERENCE', DATE '2025-12-31');
