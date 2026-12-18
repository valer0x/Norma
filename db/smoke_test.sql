-- Smoke test dello schema (supabase/migrations). Non lascia dati: tutto avviene in una transazione annullata.
-- Uso: psql -v ON_ERROR_STOP=1 -f db/smoke_test.sql

BEGIN;

DO $$
BEGIN
    -- Identificativi: codici reali validi e varianti con check digit errato
    ASSERT isin_is_valid('US0378331005'),         'ISIN valido rifiutato';
    ASSERT NOT isin_is_valid('US0378331006'),     'ISIN con check digit errato accettato';
    ASSERT NOT isin_is_valid('us0378331005'),     'ISIN minuscolo accettato';
    ASSERT lei_is_valid('5493001KJTIIGC8Y1R12'),  'LEI valido rifiutato';
    ASSERT NOT lei_is_valid('5493001KJTIIGC8Y1R13'), 'LEI con check digit errato accettato';
END;
$$;

INSERT INTO sources (source_id, publisher, title) VALUES ('SMOKE', 'TEST', 'smoke test');

-- Due versioni NON sovrapposte: devono passare
INSERT INTO tax_rules (tax_type, regime_code, rate, valid_from, valid_to, description, legal_ref, source_id)
VALUES ('CAPITAL_INCOME', 'SMOKE', 0.200000, '2012-01-01', '2014-07-01', 'test', 'test', 'SMOKE'),
       ('CAPITAL_INCOME', 'SMOKE', 0.260000, '2014-07-01', NULL,         'test', 'test', 'SMOKE');

-- Versione sovrapposta: il vincolo EXCLUDE (differito) deve scattare
DO $$
BEGIN
    INSERT INTO tax_rules (tax_type, regime_code, rate, valid_from, valid_to, description, legal_ref, source_id)
    VALUES ('CAPITAL_INCOME', 'SMOKE', 0.990000, '2013-01-01', NULL, 'test', 'test', 'SMOKE');
    SET CONSTRAINTS ALL IMMEDIATE;
    RAISE EXCEPTION 'sovrapposizione SCD2 NON rilevata';
EXCEPTION
    WHEN exclusion_violation THEN
        RAISE NOTICE 'OK: sovrapposizione SCD2 rilevata';
END;
$$;

-- Time-Travel: aliquota alla data
DO $$
DECLARE
    r numeric;
BEGIN
    SELECT rate INTO r FROM tax_rules
    WHERE tax_type = 'CAPITAL_INCOME' AND regime_code = 'SMOKE' AND validity @> DATE '2013-06-30';
    ASSERT r = 0.20, format('time-travel 2013: atteso 0.20, ottenuto %s', r);

    SELECT rate INTO r FROM tax_rules
    WHERE tax_type = 'CAPITAL_INCOME' AND regime_code = 'SMOKE' AND validity @> DATE '2014-07-01';
    ASSERT r = 0.26, format('time-travel 2014-07-01: atteso 0.26, ottenuto %s', r);
END;
$$;

ROLLBACK;

\echo 'smoke test OK'
