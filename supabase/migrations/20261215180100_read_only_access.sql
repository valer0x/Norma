-- =============================================================================
-- Accesso dall'API REST automatica di Supabase (PostgREST): sola lettura.
-- -----------------------------------------------------------------------------
-- Supabase espone lo schema public con i ruoli anon (chiave pubblica) e
-- authenticated. Senza RLS chiunque abbia la chiave pubblica potrebbe anche
-- scrivere. Qui:
--   * RLS attiva su tutte le tabelle;
--   * una policy SELECT per tutti: i dati di Norma sono pubblici per scelta;
--   * nessuna policy di scrittura, e permessi di scrittura revocati.
-- Le scritture passano solo da scripts/sync_db.py e dall'API FastAPI, che si
-- collegano con il ruolo postgres (proprietario delle tabelle, RLS non si applica).
--
-- Su un PostgreSQL senza i ruoli Supabase (docker-compose locale) la parte
-- sui ruoli viene saltata: RLS resta attiva ma il proprietario non ne è toccato.
-- =============================================================================

DO $$
DECLARE
    t text;
    has_roles boolean := EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon')
                     AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated');
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'sources', 'countries', 'reference_series', 'issuers', 'instruments',
        'list_coverage', 'countries_whitelist', 'tax_rules', 'instrument_fiscal_attributes',
        'coupon_schedules', 'reference_observations', 'fx_rates'
    ] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        IF has_roles THEN
            EXECUTE format('REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.%I FROM anon, authenticated', t);
            EXECUTE format('GRANT SELECT ON public.%I TO anon, authenticated', t);
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR SELECT TO anon, authenticated USING (true)',
                'read_all_' || t, t);
        END IF;
    END LOOP;
END;
$$;
