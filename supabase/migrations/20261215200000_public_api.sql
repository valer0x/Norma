-- =============================================================================
-- API pubblica di Norma dentro il database (Supabase / PostgREST).
-- -----------------------------------------------------------------------------
-- Ogni funzione di public diventa un endpoint GET dell'API REST di Supabase:
--
--   https://<progetto>.supabase.co/rest/v1/rpc/<funzione>?<parametro>=<valore>
--
-- con la chiave pubblica nell'header `apikey` o nel parametro `?apikey=`.
--
--   rpc/instrument    anagrafica, regime fiscale e aliquote di un titolo alla data
--   rpc/cash_flows    calendario di cedole e rimborsi
--   rpc/tax_rules_at  regole fiscali in vigore alla data
--   rpc/fx_rate       cambio BCE alla data, o media mensile Banca d'Italia
--   rpc/ivafe         IVAFE su un prodotto finanziario estero (persone fisiche)
--
-- Le funzioni di supporto stanno nello schema norma_private, che l'API non espone.
-- Tutte le funzioni girano con i permessi di chi chiama (anon): leggono soltanto,
-- attraverso le policy RLS di sola lettura della migrazione read_only_access.
--
-- Errori: RAISE SQLSTATE 'PGRST' con un corpo JSON {code, message, details, hint}
-- e lo stato HTTP scelto (404, 422). `code` è uno slug stabile, es. "invalid-isin".
--
-- Numeri: valori JSON numerici senza zeri finali inutili (trim_scale), importi in
-- euro con due decimali.
--
-- La logica replica app/domain (tax_engine.py, ivafe.py) e app/api/v1.py; i test
-- sono in tests/integration/test_sql_api.py.
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS norma_private;

-- -----------------------------------------------------------------------------
-- Supporto
-- -----------------------------------------------------------------------------

-- Errore applicativo: PostgREST lo restituisce con lo stato HTTP indicato e il
-- messaggio JSON come corpo.
CREATE OR REPLACE FUNCTION norma_private.fail(p_status int, p_code text, p_title text, p_detail text)
RETURNS void
LANGUAGE plpgsql IMMUTABLE
SET search_path = ''
AS $$
BEGIN
    RAISE SQLSTATE 'PGRST' USING
        message = json_build_object(
            'code', p_code, 'message', p_title, 'details', p_detail, 'hint', NULL)::text,
        detail = json_build_object('status', p_status, 'headers', json_build_object())::text;
END;
$$;

-- Oggi in Italia: la data di default delle richieste.
CREATE OR REPLACE FUNCTION norma_private.today_rome() RETURNS date
LANGUAGE sql STABLE
SET search_path = ''
AS $$ SELECT (now() AT TIME ZONE 'Europe/Rome')::date $$;

-- 0.125000 -> 0.125, 100.00 -> 100
CREATE OR REPLACE FUNCTION norma_private.plain(p numeric) RETURNS numeric
LANGUAGE sql IMMUTABLE PARALLEL SAFE
SET search_path = ''
AS $$ SELECT trim_scale(p) $$;

CREATE OR REPLACE FUNCTION norma_private.check_isin(p_isin text) RETURNS text
LANGUAGE plpgsql IMMUTABLE
SET search_path = ''
AS $$
DECLARE
    v text := upper(btrim(coalesce(p_isin, '')));
BEGIN
    IF NOT public.isin_is_valid(v) THEN
        PERFORM norma_private.fail(422, 'invalid-isin', 'ISIN non valido',
            format('%L non è un ISIN valido (formato o cifra di controllo errati)', p_isin));
    END IF;
    RETURN v;
END;
$$;

CREATE OR REPLACE FUNCTION norma_private.check_currency(p_currency text, p_allow_eur boolean)
RETURNS text
LANGUAGE plpgsql IMMUTABLE
SET search_path = ''
AS $$
DECLARE
    v text := upper(btrim(coalesce(p_currency, '')));
BEGIN
    IF v !~ '^[A-Z]{3}$' OR (v = 'EUR' AND NOT p_allow_eur) THEN
        PERFORM norma_private.fail(422, 'invalid-currency', 'Valuta non valida',
            format('%L: serve un codice ISO 4217 diverso da EUR (i cambi sono contro euro)',
                   p_currency));
    END IF;
    RETURN v;
END;
$$;

-- Lo Stato è nella lista alla data? NULL = non lo sappiamo (lista non ricostruita).
-- L'assenza di una riga vale "fuori lista" solo se list_coverage copre la data.
CREATE OR REPLACE FUNCTION norma_private.list_status(p_country text, p_list text, p_on date)
RETURNS boolean
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    SELECT CASE
        WHEN EXISTS (SELECT 1 FROM public.countries_whitelist w
                     WHERE w.country_code = p_country AND w.list_code = p_list
                       AND w.validity @> p_on) THEN true
        WHEN EXISTS (SELECT 1 FROM public.list_coverage c
                     WHERE c.list_code = p_list AND c.known_from <= p_on) THEN false
        ELSE NULL
    END
$$;

-- Regime fiscale dei redditi di capitale (stessa logica di app/domain/tax_engine.py).
-- regime NULL = caso non verificato sulle fonti: meglio nessuna risposta che una sbagliata.
CREATE OR REPLACE FUNCTION norma_private.classify_capital_income(
    p_instrument_class text,
    p_issuer_type text,
    p_issuer_country text,
    p_issuer_whitelisted boolean,
    p_on date,
    p_intl_org_ratified_it boolean
)
RETURNS TABLE (regime text, reason text)
LANGUAGE plpgsql IMMUTABLE
SET search_path = ''
AS $$
DECLARE
    -- D.L. 66/2014, art. 3, c. 2, lett. b: enti territoriali White List al 12,5%
    sub_sovereign_from constant date := DATE '2014-07-01';
    white_list_unknown constant text :=
        'White List non ancora ricostruita per questa data: impossibile dire se lo Stato '
        'fosse in lista (12,5%) o no (aliquota ordinaria)';
BEGIN
    IF p_instrument_class <> 'BOND' THEN
        RETURN QUERY SELECT NULL::text,
            format('regime fiscale per %s non ancora supportato', p_instrument_class);
    ELSIF p_issuer_type = 'SOVEREIGN' THEN
        IF p_issuer_country = 'IT' THEN
            RETURN QUERY SELECT 'REDUCED_GOVT', 'titolo di Stato italiano';
        ELSIF p_issuer_whitelisted IS NULL THEN
            RETURN QUERY SELECT NULL::text, white_list_unknown;
        ELSIF p_issuer_whitelisted THEN
            RETURN QUERY SELECT 'REDUCED_GOVT', 'titolo di uno Stato in White List alla data';
        ELSE
            RETURN QUERY SELECT 'STANDARD', 'titolo di uno Stato non in White List alla data';
        END IF;
    ELSIF p_issuer_type = 'SUB_SOVEREIGN' AND p_issuer_country IS DISTINCT FROM 'IT' THEN
        IF p_issuer_whitelisted IS NULL THEN
            RETURN QUERY SELECT NULL::text, white_list_unknown;
        ELSIF NOT p_issuer_whitelisted THEN
            RETURN QUERY SELECT 'STANDARD', 'ente territoriale di uno Stato non in White List';
        ELSIF p_on >= sub_sovereign_from THEN
            RETURN QUERY SELECT 'REDUCED_GOVT',
                'ente territoriale di uno Stato White List (dal 1/7/2014)';
        ELSE
            RETURN QUERY SELECT 'STANDARD',
                'ente territoriale di uno Stato White List, prima del 1/7/2014';
        END IF;
    ELSIF p_issuer_type = 'SUPRANATIONAL' THEN
        IF p_intl_org_ratified_it THEN
            RETURN QUERY SELECT 'REDUCED_GOVT',
                'organismo internazionale costituito con accordo reso esecutivo in Italia: '
                'titoli equiparati ai titoli di Stato italiani (D.Lgs. 461/1997, art. 12, '
                'c. 13-bis; dal 2027 TUIR art. 46, c. 4)';
        ELSE
            RETURN QUERY SELECT NULL::text,
                'organismo sovranazionale: non ancora verificato che l''accordo istitutivo sia '
                'reso esecutivo in Italia (condizione per l''equiparazione ai titoli di Stato)';
        END IF;
    ELSIF p_issuer_type IN ('CORPORATE', 'FINANCIAL') THEN
        RETURN QUERY SELECT 'STANDARD', 'obbligazione societaria';
    ELSE
        RETURN QUERY SELECT NULL::text,
            format('regime per emittenti %s non ancora verificato', p_issuer_type);
    END IF;
END;
$$;

-- Aliquota con riferimento normativo, nel formato delle risposte.
CREATE OR REPLACE FUNCTION norma_private.rate_json(p_rule_id bigint) RETURNS jsonb
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    SELECT jsonb_build_object(
        'rate', norma_private.plain(r.rate),
        'valid_from', r.valid_from,
        'valid_to', r.valid_to,
        'legal_ref', r.legal_ref,
        'source_url', s.url)
    FROM public.tax_rules r
    LEFT JOIN public.sources s ON s.source_id = r.source_id
    WHERE r.id = p_rule_id
$$;

-- Media mensile Banca d'Italia di quel mese esatto: mai quella di un altro mese.
CREATE OR REPLACE FUNCTION norma_private.monthly_fx(p_currency text, p_month date)
RETURNS TABLE (rate_date date, units_per_eur numeric, source_url text)
LANGUAGE plpgsql STABLE
SET search_path = ''
AS $$
BEGIN
    RETURN QUERY
        SELECT f.rate_date, f.units_per_eur, s.url
        FROM public.fx_rates f
        LEFT JOIN public.sources s ON s.source_id = f.source_id
        WHERE f.currency = p_currency AND f.rate_type = 'BDI_MONTHLY_AVG'
          AND f.rate_date = p_month;
    IF NOT FOUND THEN
        PERFORM norma_private.fail(404, 'fx-rate-not-found', 'Cambio non disponibile',
            format('media mensile di %s per %s non disponibile',
                   to_char(p_month, 'MM/YYYY'), p_currency));
    END IF;
END;
$$;

-- -----------------------------------------------------------------------------
-- Endpoint
-- -----------------------------------------------------------------------------

-- GET rpc/instrument?isin=IT0005671273&as_of=2026-06-15
CREATE OR REPLACE FUNCTION public.instrument(isin text, as_of date DEFAULT NULL)
RETURNS jsonb
LANGUAGE plpgsql STABLE
SET search_path = ''
AS $$
DECLARE
    v_isin text := norma_private.check_isin(instrument.isin);
    v_on date := coalesce(instrument.as_of, norma_private.today_rome());
    i record;
    c record;
    v_ci bigint;
    v_cg bigint;
    v_note text;
    v_coupon jsonb;
BEGIN
    SELECT ins.*, iss.issuer_code, iss.name AS issuer_name, iss.issuer_type,
           iss.is_intl_org_ratified_it, iss.country_code AS issuer_country,
           src.url AS source_url
    INTO i
    FROM public.instruments ins
    JOIN public.issuers iss ON iss.issuer_id = ins.issuer_id
    LEFT JOIN public.sources src ON src.source_id = ins.source_id
    WHERE ins.isin = v_isin;
    IF NOT FOUND THEN
        PERFORM norma_private.fail(404, 'instrument-not-found', 'Strumento non trovato',
            format('%s non è nel dataset', v_isin));
    END IF;

    SELECT * INTO c FROM norma_private.classify_capital_income(
        i.instrument_class, i.issuer_type, i.issuer_country,
        norma_private.list_status(i.issuer_country, 'IT_WHITE_LIST', v_on),
        v_on, i.is_intl_org_ratified_it);

    IF c.regime IS NOT NULL THEN
        SELECT r.id INTO v_ci FROM public.tax_rules r
        WHERE r.regime_code = c.regime AND r.taxpayer_type = 'ANY'
          AND r.tax_type = 'CAPITAL_INCOME' AND r.validity @> v_on;
        SELECT r.id INTO v_cg FROM public.tax_rules r
        WHERE r.regime_code = c.regime AND r.taxpayer_type = 'ANY'
          AND r.tax_type = 'CAPITAL_GAIN' AND r.validity @> v_on;
        IF v_ci IS NULL AND v_cg IS NULL THEN
            v_note := format('nessuna aliquota registrata per il regime %s alla data', c.regime);
        END IF;
    END IF;

    SELECT jsonb_build_object(
        'accrual_start', cs.accrual_start,
        'accrual_end', cs.accrual_end,
        'payment_date', cs.payment_date,
        'annual_rate', norma_private.plain(cs.annual_rate),
        'gross_amount_per_100', norma_private.plain(cs.gross_amount_per_100),
        'status', cs.status)
    INTO v_coupon
    FROM public.coupon_schedules cs
    WHERE cs.isin = v_isin AND cs.flow_type = 'COUPON' AND cs.status <> 'CANCELLED'
      AND daterange(cs.accrual_start, cs.accrual_end, '[)') @> v_on;

    RETURN jsonb_build_object(
        'isin', i.isin,
        'name', i.name,
        'instrument_class', i.instrument_class,
        'product_line', i.product_line,
        'currency', i.currency,
        'status', i.status,
        'issuer', jsonb_build_object(
            'code', i.issuer_code,
            'name', i.issuer_name,
            'type', i.issuer_type,
            'country', i.issuer_country),
        'issue_date', i.issue_date,
        'maturity_date', i.maturity_date,
        'coupon', jsonb_build_object(
            'type', i.coupon_type,
            'frequency', i.coupon_frequency,
            'day_count', i.day_count,
            'floating_series', i.floating_series,
            'floating_spread', norma_private.plain(i.floating_spread),
            'inflation_series', i.inflation_series),
        'as_of', v_on,
        'outstanding', (i.issue_date IS NULL OR i.issue_date <= v_on)
                       AND (i.maturity_date IS NULL OR v_on < i.maturity_date),
        'tax', jsonb_build_object(
            'regime', c.regime,
            'reason', c.reason,
            'capital_income', norma_private.rate_json(v_ci),
            'capital_gain', norma_private.rate_json(v_cg),
            'note', v_note),
        'current_coupon', v_coupon,
        'source_url', i.source_url);
END;
$$;

-- GET rpc/cash_flows?isin=IT0005652828
-- Restituisce righe: PostgREST permette anche filtri (&flow_type=eq.COUPON),
-- ordinamenti e CSV (header Accept: text/csv).
CREATE OR REPLACE FUNCTION public.cash_flows(isin text)
RETURNS TABLE (
    flow_type text,
    accrual_start date,
    accrual_end date,
    payment_date date,
    annual_rate numeric,
    gross_amount_per_100 numeric,
    index_ratio numeric,
    status text
)
LANGUAGE plpgsql STABLE
SET search_path = ''
AS $$
DECLARE
    v_isin text := norma_private.check_isin(cash_flows.isin);
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.instruments ins WHERE ins.isin = v_isin) THEN
        PERFORM norma_private.fail(404, 'instrument-not-found', 'Strumento non trovato',
            format('%s non è nel dataset', v_isin));
    END IF;
    RETURN QUERY
        SELECT cs.flow_type, cs.accrual_start, cs.accrual_end, cs.payment_date,
               norma_private.plain(cs.annual_rate),
               norma_private.plain(cs.gross_amount_per_100),
               norma_private.plain(cs.index_ratio),
               cs.status
        FROM public.coupon_schedules cs
        WHERE cs.isin = v_isin
        ORDER BY cs.payment_date, cs.flow_type;
END;
$$;

-- GET rpc/tax_rules_at?as_of=2013-06-30
-- GET rpc/tax_rules_at?as_of=2013-06-30&tax_type=eq.CAPITAL_INCOME
-- Restituisce righe: tax_type, regime_code ecc. si filtrano con la sintassi di PostgREST.
CREATE OR REPLACE FUNCTION public.tax_rules_at(as_of date DEFAULT NULL)
RETURNS TABLE (
    tax_type text,
    regime_code text,
    taxpayer_type text,
    rate numeric,
    min_amount numeric,
    max_amount numeric,
    valid_from date,
    valid_to date,
    description text,
    legal_ref text,
    source_url text
)
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    SELECT r.tax_type, r.regime_code, r.taxpayer_type,
           norma_private.plain(r.rate),
           norma_private.plain(r.min_amount),
           norma_private.plain(r.max_amount),
           r.valid_from, r.valid_to, r.description, r.legal_ref, s.url
    FROM public.tax_rules r
    LEFT JOIN public.sources s ON s.source_id = r.source_id
    WHERE r.validity @> coalesce(tax_rules_at.as_of, norma_private.today_rome())
    ORDER BY r.tax_type, r.regime_code, r.taxpayer_type
$$;

-- GET rpc/fx_rate?currency=USD&as_of=2026-01-03
-- GET rpc/fx_rate?currency=USD&as_of=2025-12-31&rate_type=BDI_MONTHLY_AVG
CREATE OR REPLACE FUNCTION public.fx_rate(
    currency text,
    as_of date DEFAULT NULL,
    rate_type text DEFAULT 'ECB_REFERENCE'
)
RETURNS jsonb
LANGUAGE plpgsql STABLE
SET search_path = ''
AS $$
DECLARE
    -- Oltre questa distanza dall'ultimo cambio pubblicato il dato manca: meglio un errore
    -- che un cambio vecchio (le chiusure TARGET più lunghe, a Pasqua, sono di 4 giorni).
    max_gap constant int := 7;
    v_code text := norma_private.check_currency(fx_rate.currency, false);
    v_type text := upper(btrim(coalesce(fx_rate.rate_type, 'ECB_REFERENCE')));
    v_today date := norma_private.today_rome();
    v_on date := coalesce(fx_rate.as_of, v_today);
    f record;
BEGIN
    IF v_type NOT IN ('ECB_REFERENCE', 'BDI_MONTHLY_AVG') THEN
        PERFORM norma_private.fail(422, 'invalid-parameter', 'Parametro non valido',
            format('rate_type %L: valori ammessi ECB_REFERENCE, BDI_MONTHLY_AVG',
                   fx_rate.rate_type));
    END IF;
    IF v_on > v_today THEN
        PERFORM norma_private.fail(422, 'date-in-future', 'Data futura',
            format('il cambio del %s non è ancora pubblicato', v_on));
    END IF;

    IF v_type = 'BDI_MONTHLY_AVG' THEN
        SELECT * INTO f FROM norma_private.monthly_fx(v_code, date_trunc('month', v_on)::date);
    ELSE
        SELECT x.rate_date, x.units_per_eur, s.url AS source_url
        INTO f
        FROM public.fx_rates x
        LEFT JOIN public.sources s ON s.source_id = x.source_id
        WHERE x.currency = v_code AND x.rate_type = 'ECB_REFERENCE' AND x.rate_date <= v_on
        ORDER BY x.rate_date DESC
        LIMIT 1;
        IF NOT FOUND OR v_on - f.rate_date > max_gap THEN
            PERFORM norma_private.fail(404, 'fx-rate-not-found', 'Cambio non disponibile',
                format('nessun cambio ECB_REFERENCE per %s nei %s giorni fino al %s',
                       v_code, max_gap, v_on));
        END IF;
    END IF;

    RETURN jsonb_build_object(
        'currency', v_code,
        'rate_type', v_type,
        'as_of', v_on,
        'rate_date', f.rate_date,
        'units_per_eur', norma_private.plain(f.units_per_eur),
        'source_url', f.source_url);
END;
$$;

-- GET rpc/ivafe?value=11709&currency=USD&country=US&year=2025
-- Regole e scelte dove le fonti tacciono: vedi app/domain/ivafe.py.
CREATE OR REPLACE FUNCTION public.ivafe(
    value numeric,
    country text,
    year int,
    currency text DEFAULT 'EUR',
    held_from date DEFAULT NULL,
    held_to date DEFAULT NULL,
    share numeric DEFAULT 1,
    fx_month int DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql STABLE
SET search_path = ''
AS $$
DECLARE
    first_year constant int := 2013;   -- dal 2013 cambio medio mensile; prima media annuale
    v_value numeric := ivafe.value;
    v_year int := ivafe.year;
    v_share numeric := coalesce(ivafe.share, 1);
    v_code text := norma_private.check_currency(coalesce(ivafe.currency, 'EUR'), true);
    v_state text := upper(btrim(coalesce(ivafe.country, '')));
    v_start date;
    v_end date;
    v_days int;
    v_year_days int;
    v_month date;
    v_units numeric := 1;
    v_fx jsonb;
    v_privileged boolean;
    v_rule bigint;
    v_rate numeric;
    v_value_eur numeric;
    v_taxable numeric;
    v_tax numeric;
    f record;
BEGIN
    IF v_value IS NULL OR v_year IS NULL OR ivafe.country IS NULL THEN
        PERFORM norma_private.fail(422, 'invalid-parameter', 'Parametro non valido',
            'value, country e year sono obbligatori');
    END IF;
    IF v_value < 0 THEN
        PERFORM norma_private.fail(422, 'invalid-parameter', 'Parametro non valido',
            'value: il valore non può essere negativo');
    END IF;
    IF NOT (v_share > 0 AND v_share <= 1) THEN
        PERFORM norma_private.fail(422, 'invalid-parameter', 'Parametro non valido',
            'share: la quota di possesso deve essere maggiore di 0 e al massimo 1');
    END IF;
    IF ivafe.fx_month IS NOT NULL AND ivafe.fx_month NOT BETWEEN 1 AND 12 THEN
        PERFORM norma_private.fail(422, 'invalid-parameter', 'Parametro non valido',
            'fx_month: mese da 1 a 12');
    END IF;
    IF v_state !~ '^[A-Z]{2}$' THEN
        PERFORM norma_private.fail(422, 'invalid-country', 'Stato non valido',
            format('%L', ivafe.country));
    END IF;
    -- Ex Antille Olandesi: nel D.M. 4/5/1999, ma nessun testo ufficiale dice se l'elenco
    -- copra gli Stati nati dal loro scioglimento (10/10/2010).
    IF v_state IN ('CW', 'SX', 'BQ') THEN
        PERFORM norma_private.fail(422, 'privileged-status-unknown', 'Regime dello Stato incerto',
            format('%s deriva dalle ex Antille Olandesi, elencate nel D.M. 4/5/1999: nessun '
                   'testo ufficiale chiarisce se l''aliquota del 4 per mille si applichi',
                   v_state));
    END IF;

    -- Periodo di detenzione, primo e ultimo giorno compresi
    IF v_year < first_year OR v_year > 2100 THEN
        PERFORM norma_private.fail(422, 'invalid-holding-period', 'Periodo non valido',
            format('anni prima del %s non coperti: si usava il cambio medio annuale',
                   first_year));
    END IF;
    v_start := coalesce(ivafe.held_from, make_date(v_year, 1, 1));
    v_end := coalesce(ivafe.held_to, make_date(v_year, 12, 31));
    IF date_part('year', v_start) <> v_year OR date_part('year', v_end) <> v_year THEN
        PERFORM norma_private.fail(422, 'invalid-holding-period', 'Periodo non valido',
            format('il periodo di detenzione deve stare nell''anno %s', v_year));
    END IF;
    IF v_end < v_start THEN
        PERFORM norma_private.fail(422, 'invalid-holding-period', 'Periodo non valido',
            'la fine della detenzione precede l''inizio');
    END IF;
    IF v_end > norma_private.today_rome() THEN
        PERFORM norma_private.fail(422, 'date-in-future', 'Periodo futuro',
            'il periodo di detenzione non è concluso');
    END IF;
    v_days := v_end - v_start + 1;
    v_year_days := make_date(v_year, 12, 31) - make_date(v_year, 1, 1) + 1;

    -- Cambio: media mensile del mese in cui si rileva il valore, salvo fx_month
    IF v_code <> 'EUR' THEN
        v_month := CASE WHEN ivafe.fx_month IS NOT NULL THEN make_date(v_year, ivafe.fx_month, 1)
                        ELSE date_trunc('month', v_end)::date END;
        SELECT * INTO f FROM norma_private.monthly_fx(v_code, v_month);
        v_units := f.units_per_eur;
        v_fx := jsonb_build_object(
            'currency', v_code,
            'month', v_month,
            'units_per_eur', norma_private.plain(v_units),
            'source_url', f.source_url);
    END IF;

    v_privileged := norma_private.list_status(v_state, 'IT_PRIVILEGED_TAX_DM_1999', v_end);
    IF v_privileged IS NULL THEN
        PERFORM norma_private.fail(404, 'list-not-covered', 'Elenco non disponibile',
            format('elenco degli Stati a regime privilegiato non ricostruito al %s', v_end));
    END IF;

    -- Il 4 per mille esiste dal 2024: prima anche questi Stati pagavano l'aliquota ordinaria.
    -- La riga per le persone fisiche prevale su quella generica (ANY).
    IF v_privileged THEN
        SELECT r.id, r.rate INTO v_rule, v_rate FROM public.tax_rules r
        WHERE r.tax_type = 'IVAFE' AND r.regime_code = 'PRIVILEGED_TAX_STATE'
          AND r.taxpayer_type IN ('NATURAL_PERSON', 'ANY') AND r.validity @> v_end
        ORDER BY (r.taxpayer_type = 'ANY') LIMIT 1;
    END IF;
    IF v_rule IS NULL THEN
        SELECT r.id, r.rate INTO v_rule, v_rate FROM public.tax_rules r
        WHERE r.tax_type = 'IVAFE' AND r.regime_code = 'DEFAULT'
          AND r.taxpayer_type IN ('NATURAL_PERSON', 'ANY') AND r.validity @> v_end
        ORDER BY (r.taxpayer_type = 'ANY') LIMIT 1;
    END IF;
    IF v_rule IS NULL THEN
        PERFORM norma_private.fail(404, 'rate-not-found', 'Aliquota non disponibile',
            format('nessuna aliquota IVAFE al %s', v_end));
    END IF;

    -- round() di PostgreSQL arrotonda la metà lontano da zero: per importi positivi è
    -- lo stesso ROUND_HALF_UP di app/domain/ivafe.py.
    v_value_eur := v_value / v_units;
    v_taxable := v_value_eur * v_share * v_days / v_year_days;
    v_tax := v_taxable * v_rate;

    RETURN jsonb_build_object(
        'year', v_year,
        'country', v_state,
        'privileged_tax_state', v_privileged,
        'held_from', v_start,
        'held_to', v_end,
        'days', v_days,
        'year_days', v_year_days,
        'share', norma_private.plain(v_share),
        'value', norma_private.plain(v_value),
        'fx', v_fx,
        'value_eur', round(v_value_eur, 2),
        'taxable_eur', round(v_taxable, 2),
        'rate', norma_private.rate_json(v_rule),
        'tax', round(v_tax, 2),
        'tax_rounded', round(v_tax, 0),
        'notes', jsonb_build_array(
            'Il versamento non è dovuto se l''IVAFE complessiva dell''anno (tutti i prodotti, '
            'al netto dei crediti per imposte patrimoniali estere) non supera 12 euro.',
            'Cambio: media mensile del mese in cui si rileva il valore (dicembre se il prodotto '
            'è posseduto al 31/12, altrimenti il mese di vendita), salvo fx_month.',
            'Giorni di detenzione contati includendo il primo e l''ultimo, divisi per i giorni '
            'dell''anno (365 o 366).'));
END;
$$;

-- -----------------------------------------------------------------------------
-- Permessi
-- -----------------------------------------------------------------------------
-- I ruoli dell'API (anon, authenticated) eseguono gli endpoint e, attraverso di essi,
-- le funzioni di supporto. norma_private non è tra gli schemi esposti da PostgREST:
-- le sue funzioni non sono raggiungibili come rpc/.
-- Su un PostgreSQL senza i ruoli Supabase (docker-compose, CI) i GRANT si saltano.
REVOKE ALL ON SCHEMA norma_private FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA norma_private FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon')
       AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        GRANT USAGE ON SCHEMA norma_private TO anon, authenticated;
        GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA norma_private TO anon, authenticated;
        GRANT EXECUTE ON FUNCTION
            public.instrument(text, date),
            public.cash_flows(text),
            public.tax_rules_at(date),
            public.fx_rate(text, date, text),
            public.ivafe(numeric, text, int, text, date, date, numeric, int)
        TO anon, authenticated;
    END IF;
END;
$$;
