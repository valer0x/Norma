-- =============================================================================
-- Lista d'attesa della landing page (modulo "Avvisami").
-- -----------------------------------------------------------------------------
-- I contatti stanno nello schema norma_waitlist, che l'API non espone e su cui
-- anon e authenticated non hanno alcun permesso: nessuno può leggerli con la
-- chiave pubblica. Si consultano dalla dashboard di Supabase (ruolo postgres).
--
-- Unica via di scrittura dall'esterno:
--   POST https://<progetto>.supabase.co/rest/v1/rpc/join_waitlist
--   {"p_email": ..., "p_profile": ..., "p_interests": [...], "p_note": ...,
--    "p_consent_version": "2026-12"}
-- La funzione gira con i permessi del proprietario (SECURITY DEFINER), valida
-- ogni campo, non restituisce mai dati e limita il numero di iscrizioni al
-- minuto per proteggere il piano gratuito dagli abusi.
--
-- Una seconda iscrizione con la stessa email aggiorna profilo, interessi e
-- consenso invece di creare un duplicato.
--
-- GDPR: si salva la versione dell'informativa accettata e l'istante del
-- consenso. Revoca o cancellazione: DELETE della riga dalla dashboard.
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS norma_waitlist;
REVOKE ALL ON SCHEMA norma_waitlist FROM PUBLIC;

CREATE TABLE norma_waitlist.signups (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email            text NOT NULL,
    profile          text CHECK (profile IN ('developer', 'accountant', 'investor', 'other')),
    interests        text[] NOT NULL DEFAULT '{}',
    note             text CHECK (char_length(note) <= 1000),
    consent_version  text NOT NULL,
    consented_at     timestamptz NOT NULL DEFAULT now(),
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT signups_email_format CHECK (
        char_length(email) <= 254 AND email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
    CONSTRAINT signups_interests_known CHECK (interests <@ ARRAY[
        'etf', 'stocks', 'corporate_bonds', 'capital_gains', 'ivafe_rw', 'excel', 'api']::text[])
);
CREATE UNIQUE INDEX signups_email_key ON norma_waitlist.signups (lower(email));
CREATE INDEX signups_created_at_idx ON norma_waitlist.signups (created_at);
ALTER TABLE norma_waitlist.signups ENABLE ROW LEVEL SECURITY;  -- nessuna policy: chiuso a tutti tranne il proprietario

CREATE OR REPLACE FUNCTION public.join_waitlist(
    p_email text,
    p_consent_version text,
    p_profile text DEFAULT NULL,
    p_interests text[] DEFAULT '{}',
    p_note text DEFAULT NULL)
RETURNS void
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    v_email text := lower(btrim(coalesce(p_email, '')));
    v_note text := nullif(btrim(coalesce(p_note, '')), '');
    v_interests text[] := coalesce(p_interests, '{}');
BEGIN
    IF v_email !~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' OR char_length(v_email) > 254 THEN
        RAISE SQLSTATE 'PGRST' USING
            message = '{"code":"invalid-email","message":"Indirizzo email non valido","details":null,"hint":null}',
            detail = '{"status":422,"headers":{}}';
    END IF;
    IF nullif(btrim(coalesce(p_consent_version, '')), '') IS NULL THEN
        RAISE SQLSTATE 'PGRST' USING
            message = '{"code":"consent-required","message":"Serve il consenso","details":null,"hint":null}',
            detail = '{"status":422,"headers":{}}';
    END IF;
    IF (p_profile IS NOT NULL AND p_profile NOT IN ('developer', 'accountant', 'investor', 'other'))
       OR NOT v_interests <@ ARRAY['etf', 'stocks', 'corporate_bonds', 'capital_gains',
                                   'ivafe_rw', 'excel', 'api']::text[]
       OR char_length(coalesce(v_note, '')) > 1000
       OR char_length(p_consent_version) > 20 THEN
        RAISE SQLSTATE 'PGRST' USING
            message = '{"code":"invalid-parameter","message":"Dati del modulo non validi","details":null,"hint":null}',
            detail = '{"status":422,"headers":{}}';
    END IF;
    -- Freno agli abusi: al massimo 20 iscrizioni o aggiornamenti al minuto in tutto.
    IF (SELECT count(*) FROM norma_waitlist.signups
        WHERE updated_at > now() - interval '1 minute') >= 20 THEN
        RAISE SQLSTATE 'PGRST' USING
            message = '{"code":"too-many-requests","message":"Troppe richieste, riprova tra un minuto","details":null,"hint":null}',
            detail = '{"status":429,"headers":{}}';
    END IF;

    INSERT INTO norma_waitlist.signups AS s (email, profile, interests, note, consent_version)
    VALUES (v_email, p_profile, (SELECT coalesce(array_agg(DISTINCT x ORDER BY x), '{}') FROM unnest(v_interests) x),
            v_note, p_consent_version)
    ON CONFLICT (lower(email)) DO UPDATE SET
        profile = coalesce(EXCLUDED.profile, s.profile),
        interests = EXCLUDED.interests,
        note = coalesce(EXCLUDED.note, s.note),
        consent_version = EXCLUDED.consent_version,
        consented_at = now(),
        updated_at = now();
END;
$$;

REVOKE EXECUTE ON FUNCTION public.join_waitlist(text, text, text, text[], text) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        GRANT EXECUTE ON FUNCTION public.join_waitlist(text, text, text, text[], text) TO anon;
    END IF;
END;
$$;
