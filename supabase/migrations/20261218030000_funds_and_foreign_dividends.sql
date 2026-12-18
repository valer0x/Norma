-- =============================================================================
-- ETF e fondi esteri, dividendi di azioni estere.
-- -----------------------------------------------------------------------------
--   * tabella dividend_withholding: ritenuta estera sui dividendi e limite della
--     convenzione con l'Italia, per Stato e periodo (data/fiscal/dividend_withholding.csv);
--   * instrument_fiscal_attributes ora alimentata da data/fiscal/fund_attributes.csv;
--   * classify_capital_income riconosce gli ETF (regime del fondo alla data);
--   * rpc/instrument: blocco "fund" per gli ETF;
--   * nuovi endpoint rpc/fund_income e rpc/foreign_dividend.
--
-- La logica replica app/domain (tax_engine.py, funds.py, dividends.py); i test sono in
-- tests/integration/test_sql_funds_dividends.py.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Ritenute estere sui dividendi (persone fisiche, partecipazioni non qualificate)
-- -----------------------------------------------------------------------------
CREATE TABLE dividend_withholding (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    country_code        country_code NOT NULL REFERENCES countries,
    valid_from          date NOT NULL,
    valid_to            date,
    validity            daterange GENERATED ALWAYS AS (daterange(valid_from, valid_to, '[)')) STORED,
    statutory_rate      tax_rate NOT NULL,     -- ritenuta interna dello Stato estero
    treaty_rate         tax_rate,              -- limite della convenzione; NULL = nessuna ritenuta
    statutory_source_id text NOT NULL REFERENCES sources,
    treaty_source_id    text NOT NULL REFERENCES sources,
    notes               text,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_dw_range CHECK (valid_to IS NULL OR valid_to > valid_from),
    CONSTRAINT ck_dw_not_italy CHECK (country_code <> 'IT'),
    CONSTRAINT uq_dw_version UNIQUE (country_code, valid_from),
    CONSTRAINT ex_dw_no_overlap
        EXCLUDE USING gist (country_code WITH =, validity WITH &&)
        DEFERRABLE INITIALLY DEFERRED
);

DO $$
DECLARE
    has_roles boolean := EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon')
                     AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated');
BEGIN
    ALTER TABLE public.dividend_withholding ENABLE ROW LEVEL SECURITY;
    IF has_roles THEN
        REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.dividend_withholding
            FROM anon, authenticated;
        GRANT SELECT ON public.dividend_withholding TO anon, authenticated;
        CREATE POLICY read_all_dividend_withholding ON public.dividend_withholding
            FOR SELECT TO anon, authenticated USING (true);
    END IF;
END;
$$;

-- -----------------------------------------------------------------------------
-- Supporto
-- -----------------------------------------------------------------------------

-- Regime fiscale dei redditi di capitale, ora anche per gli ETF (p_fund_regime).
DROP FUNCTION norma_private.classify_capital_income(text, text, text, boolean, date, boolean);

CREATE FUNCTION norma_private.classify_capital_income(
    p_instrument_class text,
    p_issuer_type text,
    p_issuer_country text,
    p_issuer_whitelisted boolean,
    p_on date,
    p_intl_org_ratified_it boolean,
    p_fund_regime text DEFAULT NULL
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
    fund_taxed constant text :=
        'proventi e guadagni da cessione o rimborso sono redditi di capitale (TUIR art. 44, '
        'c. 1, lett. g) tassati con l''aliquota ordinaria, salvo la quota riferibile a titoli di '
        'Stato ed equiparati (12,5%); le perdite sono redditi diversi e non si compensano con '
        'questi guadagni';
BEGIN
    IF p_instrument_class = 'ETF' THEN
        IF p_fund_regime = 'UCITS' THEN
            RETURN QUERY SELECT 'STANDARD', 'OICR armonizzato (UCITS): ' || fund_taxed;
        ELSIF p_fund_regime = 'NON_UCITS_SUPERVISED' THEN
            RETURN QUERY SELECT 'STANDARD',
                'OICR non armonizzato istituito in UE/SEE con gestore vigilato: ' || fund_taxed;
        ELSIF p_fund_regime = 'NON_UCITS_UNSUPERVISED' THEN
            RETURN QUERY SELECT 'IRPEF_ORDINARY',
                'OICR non armonizzato e non vigilato in UE/SEE (es. ETF statunitensi): i '
                'proventi concorrono al reddito complessivo e sono tassati con le aliquote IRPEF '
                'per scaglioni (L. 77/1983, art. 10-ter, c. 6)';
        ELSE
            RETURN QUERY SELECT NULL::text,
                'regime del fondo (armonizzato o no) non ancora verificato';
        END IF;
    ELSIF p_instrument_class <> 'BOND' THEN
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

-- Parte dei proventi di OICR riferibili a titoli pubblici che entra nella base imponibile
-- (D.M. 13/12/2011, art. 1, c. 5; D.L. 66/2014, art. 3, c. 12; Circ. 19/E/2014, par. 5.1).
-- NULL prima del 2012: non coperto.
CREATE FUNCTION norma_private.govt_taxable_fraction(p_on date) RETURNS numeric
LANGUAGE sql IMMUTABLE PARALLEL SAFE
SET search_path = ''
AS $$
    SELECT CASE
        WHEN p_on >= DATE '2014-07-01' THEN 0.4808
        WHEN p_on >= DATE '2012-01-01' THEN 0.625
    END
$$;

-- Attributi del fondo alla data
CREATE FUNCTION norma_private.fund_attributes_at(p_isin text, p_on date)
RETURNS TABLE (fund_regime text, govt_bond_share numeric, source_url text)
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    SELECT a.fund_regime, a.govt_bond_share, s.url
    FROM public.instrument_fiscal_attributes a
    LEFT JOIN public.sources s ON s.source_id = a.source_id
    WHERE a.isin = p_isin AND a.validity @> p_on
$$;

-- Aliquota ordinaria dei redditi di capitale alla data (id della regola)
CREATE FUNCTION norma_private.capital_income_rule(p_regime text, p_on date) RETURNS bigint
LANGUAGE sql STABLE
SET search_path = ''
AS $$
    SELECT r.id FROM public.tax_rules r
    WHERE r.tax_type = 'CAPITAL_INCOME' AND r.regime_code = p_regime
      AND r.taxpayer_type IN ('NATURAL_PERSON', 'ANY') AND r.validity @> p_on
    ORDER BY (r.taxpayer_type = 'ANY') LIMIT 1
$$;

-- -----------------------------------------------------------------------------
-- Endpoint
-- -----------------------------------------------------------------------------

-- GET rpc/instrument?isin=IE00B4L5Y983&as_of=2026-06-15
-- Come nella migrazione public_api, più il regime degli ETF e il blocco "fund".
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
    f record;
    v_ci bigint;
    v_cg bigint;
    v_note text;
    v_coupon jsonb;
    v_fund jsonb;
    v_fund_regime text;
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

    IF i.instrument_class = 'ETF' THEN
        SELECT * INTO f FROM norma_private.fund_attributes_at(v_isin, v_on);
        v_fund_regime := f.fund_regime;
        v_fund := jsonb_build_object(
            'domicile', i.fund_domicile,
            'fund_regime', f.fund_regime,
            'govt_bond_share', norma_private.plain(f.govt_bond_share),
            'source_url', f.source_url);
    END IF;

    SELECT * INTO c FROM norma_private.classify_capital_income(
        i.instrument_class, i.issuer_type, i.issuer_country,
        norma_private.list_status(i.issuer_country, 'IT_WHITE_LIST', v_on),
        v_on, i.is_intl_org_ratified_it, v_fund_regime);

    IF c.regime = 'IRPEF_ORDINARY' THEN
        v_note := 'aliquote IRPEF per scaglioni del contribuente: nessuna aliquota fissa';
    ELSIF c.regime IS NOT NULL THEN
        SELECT r.id INTO v_ci FROM public.tax_rules r
        WHERE r.regime_code = c.regime AND r.taxpayer_type = 'ANY'
          AND r.tax_type = 'CAPITAL_INCOME' AND r.validity @> v_on;
        -- Per i fondi anche i guadagni da cessione sono redditi di capitale.
        IF i.instrument_class <> 'ETF' THEN
            SELECT r.id INTO v_cg FROM public.tax_rules r
            WHERE r.regime_code = c.regime AND r.taxpayer_type = 'ANY'
              AND r.tax_type = 'CAPITAL_GAIN' AND r.validity @> v_on;
        ELSE
            v_note := 'capital_gain vuoto: i guadagni da cessione di quote sono redditi di '
                      'capitale (aliquota di capital_income); calcolo con rpc/fund_income';
        END IF;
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
        'fund', v_fund,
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

-- GET rpc/fund_income?amount=1000&isin=IE00B4L5Y983&govt_share=0&as_of=2026-06-15
-- GET rpc/fund_income?amount=-500&fund_regime=UCITS&govt_share=0.4
-- amount > 0: provento periodico o guadagno da cessione/rimborso; amount < 0: perdita.
-- govt_share (0..1) prevale sulla quota registrata; fund_regime serve senza isin.
CREATE OR REPLACE FUNCTION public.fund_income(
    amount numeric,
    isin text DEFAULT NULL,
    govt_share numeric DEFAULT NULL,
    fund_regime text DEFAULT NULL,
    as_of date DEFAULT NULL
)
RETURNS jsonb
LANGUAGE plpgsql STABLE
SET search_path = ''
AS $$
DECLARE
    v_amount numeric := fund_income.amount;
    v_on date := coalesce(fund_income.as_of, norma_private.today_rome());
    v_isin text;
    v_name text;
    v_regime text := upper(btrim(fund_income.fund_regime));
    v_share numeric := fund_income.govt_share;
    v_share_source text;
    v_fraction numeric := norma_private.govt_taxable_fraction(v_on);
    v_rule bigint;
    v_rate numeric;
    v_base numeric;
    v_tax numeric;
    v_kind text;
    v_notes jsonb := '[]'::jsonb;
    i record;
    f record;
    loss_note constant text :=
        'Perdita: reddito diverso (TUIR art. 67, c. 1, lett. c-ter). Si compensa solo con '
        'plusvalenze e altri redditi diversi (azioni, obbligazioni, ETC, derivati) dell''anno o '
        'dei quattro successivi (art. 68, c. 5), non con i guadagni di ETF e fondi, che sono '
        'redditi di capitale.';
BEGIN
    IF v_amount IS NULL THEN
        PERFORM norma_private.fail(422, 'invalid-parameter', 'Parametro non valido',
            'amount è obbligatorio: positivo per un provento o un guadagno, negativo per una '
            'perdita');
    END IF;
    IF v_fraction IS NULL THEN
        PERFORM norma_private.fail(422, 'date-not-covered', 'Data non coperta',
            'eventi anteriori al 2012 non coperti');
    END IF;
    IF v_share IS NOT NULL AND NOT (v_share >= 0 AND v_share <= 1) THEN
        PERFORM norma_private.fail(422, 'invalid-parameter', 'Parametro non valido',
            'govt_share: quota in titoli di Stato tra 0 e 1 (0.4 = 40%)');
    END IF;

    IF fund_income.isin IS NOT NULL THEN
        v_isin := norma_private.check_isin(fund_income.isin);
        SELECT ins.name, ins.instrument_class INTO i
        FROM public.instruments ins WHERE ins.isin = v_isin;
        IF NOT FOUND THEN
            PERFORM norma_private.fail(404, 'instrument-not-found', 'Strumento non trovato',
                format('%s non è nel dataset', v_isin));
        END IF;
        IF i.instrument_class <> 'ETF' THEN
            PERFORM norma_private.fail(422, 'not-a-fund', 'Lo strumento non è un fondo',
                format('%s è uno strumento %s, non un OICR', v_isin, i.instrument_class));
        END IF;
        v_name := i.name;
        SELECT * INTO f FROM norma_private.fund_attributes_at(v_isin, v_on);
        IF f.fund_regime IS NULL THEN
            PERFORM norma_private.fail(404, 'fund-regime-unknown', 'Regime del fondo non noto',
                format('regime di %s al %s non verificato', v_isin, v_on));
        END IF;
        IF v_regime IS NOT NULL AND v_regime <> f.fund_regime THEN
            PERFORM norma_private.fail(422, 'invalid-parameter', 'Parametro non valido',
                format('fund_regime %s in contrasto con quello registrato per %s (%s)',
                       v_regime, v_isin, f.fund_regime));
        END IF;
        v_regime := f.fund_regime;
        IF v_share IS NULL AND f.govt_bond_share IS NOT NULL THEN
            v_share := f.govt_bond_share;
            v_share_source := 'registrata';
        END IF;
    END IF;
    IF v_share IS NOT NULL AND v_share_source IS NULL THEN
        v_share_source := 'indicata';
    END IF;

    IF v_regime IS NULL OR v_regime NOT IN ('UCITS', 'NON_UCITS_SUPERVISED',
                                            'NON_UCITS_UNSUPERVISED') THEN
        PERFORM norma_private.fail(422, 'invalid-fund-regime', 'Regime del fondo non valido',
            'serve isin di un ETF nel dataset, oppure fund_regime: UCITS, '
            'NON_UCITS_SUPERVISED o NON_UCITS_UNSUPERVISED');
    END IF;

    v_kind := CASE WHEN v_amount < 0 THEN 'LOSS' ELSE 'INCOME' END;

    IF v_regime = 'NON_UCITS_UNSUPERVISED' THEN
        -- Il D.M. 13/12/2011 non riguarda questi fondi: niente quota titoli di Stato.
        v_share := NULL;
        v_share_source := NULL;
        v_fraction := NULL;
        v_base := abs(v_amount);
        v_notes := CASE WHEN v_kind = 'LOSS' THEN jsonb_build_array(loss_note)
            ELSE jsonb_build_array(
                'Il provento concorre al reddito complessivo: si dichiara nel modello Redditi e '
                'si tassa con le aliquote IRPEF per scaglioni del contribuente, qui non '
                'calcolate.') END;
    ELSE
        IF v_share IS NULL THEN
            PERFORM norma_private.fail(422, 'govt-share-required', 'Quota titoli di Stato mancante',
                'quota in titoli di Stato non registrata per questo fondo: indicarla in '
                'govt_share (0 per un ETF azionario)');
        END IF;
        v_base := abs(v_amount) * (1 - v_share) + abs(v_amount) * v_share * v_fraction;
        IF v_kind = 'INCOME' THEN
            v_rule := norma_private.capital_income_rule('STANDARD', v_on);
            IF v_rule IS NULL THEN
                PERFORM norma_private.fail(404, 'rate-not-found', 'Aliquota non disponibile',
                    format('nessuna aliquota sui redditi di capitale al %s', v_on));
            END IF;
            SELECT r.rate INTO v_rate FROM public.tax_rules r WHERE r.id = v_rule;
            v_tax := round(v_base * v_rate, 2);
            v_notes := jsonb_build_array(
                'Reddito di capitale (TUIR art. 44, c. 1, lett. g): proventi periodici e '
                'guadagni da cessione o rimborso. Con un intermediario italiano l''imposta è '
                'trattenuta da lui; altrimenti va nel quadro RM.',
                'Quota in titoli di Stato: media degli ultimi due prospetti (semestrali o '
                'annuali) redatti entro il semestre solare precedente l''evento (D.M. '
                '13/12/2011, art. 1); la comunica il gestore.');
            IF v_on < DATE '2019-01-01' THEN
                v_notes := v_notes || jsonb_build_array(
                    'Non calcolato il regime transitorio: per quote possedute al 30/6/2014 la '
                    'parte maturata fino a quella data è tassata al 20% (Circ. 19/E/2014, '
                    'par. 5.1).');
            END IF;
        ELSE
            v_notes := jsonb_build_array(loss_note);
        END IF;
    END IF;

    RETURN jsonb_build_object(
        'as_of', v_on,
        'isin', v_isin,
        'name', v_name,
        'fund_regime', v_regime,
        'kind', v_kind,
        'amount', norma_private.plain(v_amount),
        'govt_bond_share', norma_private.plain(v_share),
        'govt_bond_share_source', v_share_source,
        'govt_taxable_fraction', norma_private.plain(v_fraction),
        'taxable', CASE WHEN v_kind = 'INCOME' THEN round(v_base, 2) END,
        'rate', norma_private.rate_json(v_rule),
        'tax', v_tax,
        'net', CASE WHEN v_tax IS NOT NULL THEN round(v_amount, 2) - v_tax END,
        'deductible_loss', CASE WHEN v_kind = 'LOSS' THEN round(v_base, 2) END,
        'notes', v_notes);
END;
$$;

-- GET rpc/foreign_dividend?gross=100&country=US&as_of=2026-06-15&treaty_at_source=true
-- Persona fisica residente, partecipazione non qualificata.
CREATE OR REPLACE FUNCTION public.foreign_dividend(
    gross numeric,
    country text,
    as_of date DEFAULT NULL,
    treaty_at_source boolean DEFAULT false,
    intermediary boolean DEFAULT true
)
RETURNS jsonb
LANGUAGE plpgsql STABLE
SET search_path = ''
AS $$
DECLARE
    v_gross numeric := foreign_dividend.gross;
    v_state text := upper(btrim(coalesce(foreign_dividend.country, '')));
    v_on date := coalesce(foreign_dividend.as_of, norma_private.today_rome());
    v_at_source boolean := coalesce(foreign_dividend.treaty_at_source, false);
    v_intermediary boolean := coalesce(foreign_dividend.intermediary, true);
    w record;
    v_treaty_max numeric;
    v_applied numeric;
    v_foreign numeric;
    v_refund numeric;
    v_base numeric;
    v_rule bigint;
    v_rate numeric;
    v_it numeric;
    v_notes jsonb;
BEGIN
    IF v_gross IS NULL OR v_gross < 0 THEN
        PERFORM norma_private.fail(422, 'invalid-parameter', 'Parametro non valido',
            'gross: dividendo lordo, obbligatorio e non negativo');
    END IF;
    IF v_state !~ '^[A-Z]{2}$' THEN
        PERFORM norma_private.fail(422, 'invalid-country', 'Stato non valido',
            format('%L', foreign_dividend.country));
    END IF;
    IF v_state = 'IT' THEN
        PERFORM norma_private.fail(422, 'invalid-country', 'Stato non valido',
            'IT: per i dividendi italiani c''è solo la ritenuta del 26%');
    END IF;

    SELECT d.*, s1.url AS statutory_url, s2.url AS treaty_url, s2.legal_ref AS treaty_ref
    INTO w
    FROM public.dividend_withholding d
    JOIN public.sources s1 ON s1.source_id = d.statutory_source_id
    JOIN public.sources s2 ON s2.source_id = d.treaty_source_id
    WHERE d.country_code = v_state AND d.validity @> v_on;
    IF NOT FOUND THEN
        PERFORM norma_private.fail(404, 'country-not-covered', 'Stato non coperto',
            format('ritenuta sui dividendi di %s al %s non ancora verificata', v_state, v_on));
    END IF;

    v_rule := norma_private.capital_income_rule('STANDARD', v_on);
    IF v_rule IS NULL THEN
        PERFORM norma_private.fail(404, 'rate-not-found', 'Aliquota non disponibile',
            format('nessuna aliquota sui redditi di capitale al %s', v_on));
    END IF;
    SELECT r.rate INTO v_rate FROM public.tax_rules r WHERE r.id = v_rule;

    v_treaty_max := least(w.statutory_rate, coalesce(w.treaty_rate, w.statutory_rate));
    v_applied := CASE WHEN v_at_source THEN v_treaty_max ELSE w.statutory_rate END;
    v_foreign := round(v_gross * v_applied, 2);
    v_refund := round(v_gross * (v_applied - v_treaty_max), 2);
    v_base := CASE WHEN v_intermediary THEN v_gross - v_foreign ELSE v_gross END;
    v_it := round(v_base * v_rate, 2);

    v_notes := jsonb_build_array(
        'Il credito per le imposte estere (TUIR art. 165) non è calcolato: per l''Agenzia non '
        'spetta sui dividendi tassati a titolo d''imposta; la Cassazione (n. 25698/2022) lo ha '
        'riconosciuto in base alla convenzione con gli Stati Uniti.',
        'Non coperti: società di Stati a regime fiscale privilegiato (TUIR art. 47-bis), '
        'dividendi di REIT e fondi, partecipazioni qualificate deliberate prima del 2018.');
    IF v_intermediary THEN
        v_notes := jsonb_build_array(
            'Intermediario italiano: ritenuta del 26% sul dividendo al netto della ritenuta '
            'estera (D.P.R. 600/1973, art. 27, c. 4).') || v_notes;
    ELSE
        v_notes := jsonb_build_array(
            'Senza intermediario italiano (quadro RM): imposta sostitutiva sul lordo, come '
            'indica l''Agenzia (interpello 111/2020). Posizione contestata da parte della '
            'giurisprudenza, che ammette la base al netto della ritenuta estera.') || v_notes;
    END IF;
    IF v_refund > 0 THEN
        v_notes := v_notes || jsonb_build_array(format(
            'La ritenuta estera supera il limite della convenzione: l''eccedenza (%s) si '
            'recupera solo chiedendo il rimborso allo Stato estero.', v_refund));
    END IF;

    RETURN jsonb_build_object(
        'as_of', v_on,
        'country', v_state,
        'gross', norma_private.plain(v_gross),
        'foreign', jsonb_build_object(
            'statutory_rate', norma_private.plain(w.statutory_rate),
            'treaty_rate', norma_private.plain(w.treaty_rate),
            'applied_rate', norma_private.plain(v_applied),
            'tax', v_foreign,
            'refundable', v_refund,
            'treaty_ref', w.treaty_ref,
            'treaty_url', w.treaty_url,
            'statutory_url', w.statutory_url,
            'note', w.notes),
        'italy', jsonb_build_object(
            'intermediary', v_intermediary,
            'base', round(v_base, 2),
            'rate', norma_private.rate_json(v_rule),
            'tax', v_it),
        'net', round(v_gross, 2) - v_foreign - v_it,
        'total_tax_rate', CASE WHEN v_gross = 0 THEN 0
                               ELSE round((v_foreign + v_it) / v_gross, 4) END,
        'notes', v_notes);
END;
$$;

-- -----------------------------------------------------------------------------
-- Permessi (come nella migrazione public_api)
-- -----------------------------------------------------------------------------
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA norma_private FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon')
       AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA norma_private TO anon, authenticated;
        GRANT EXECUTE ON FUNCTION
            public.fund_income(numeric, text, numeric, text, date),
            public.foreign_dividend(numeric, text, date, boolean, boolean)
        TO anon, authenticated;
    END IF;
END;
$$;
