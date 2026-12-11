-- Mask a restored copy of the HR Guru ATS for staging (TS-EA-18).
--
-- Run with:  psql -v ON_ERROR_STOP=1 -d <restore database> -f mask.sql
-- It runs on a scratch database that the staging ATS never uses until this has finished and its
-- final check has passed (ops/staging/restore_staging.sh). Any error, or any address or phone
-- number found by the final check, stops the script, and the restore script then drops the copy.
--
-- What it does, in order:
--   1. Replaces e-mail addresses and phone numbers in every other text column with [email] / [phone]
--      (first, so that removing names cannot break an address into pieces the pattern misses).
--   2. Removes each candidate's own name from that candidate's free-text fields.
--   3. Masks the columns that hold a person's name, username, e-mail or phone. The same input always
--      gives the same output (MD5-based), so joins by name or e-mail and duplicate detection still
--      work. CV file references are replaced, as the CV files themselves are not restored.
--   4. Deletes logs, caches, tokens and stored secrets, and disables every password (the restore
--      script then adds one staging admin).
--   5. Checks: no e-mail outside example.invalid and no phone number is left anywhere.
-- A column or table missing in an older database is skipped, never an error.

\set ON_ERROR_STOP on
BEGIN;
DROP SCHEMA IF EXISTS ts_mask CASCADE;
CREATE SCHEMA ts_mask;

-- Patterns. A phone: 10 digits (optionally 5+5 with a space or dash) or + country code and digits.
-- Dates and times stored as text (2026-12-04 10:00:00) do not match.
CREATE FUNCTION ts_mask.email_re() RETURNS text IMMUTABLE LANGUAGE sql AS
$$ SELECT '[A-Za-z0-9._%+-]+@(?!example\.invalid)[A-Za-z0-9.-]+\.[A-Za-z]{2,}' $$;
CREATE FUNCTION ts_mask.phone_re() RETURNS text IMMUTABLE LANGUAGE sql AS
$$ SELECT '(\+\d{1,3}[ -]?)?\m\d{5}[ -]?\d{5}\M|\+\d{1,3}[ -]?\d{3,4}[ -]?\d{3,4}[ -]?\d{3,4}' $$;

CREATE FUNCTION ts_mask.h(v text) RETURNS text IMMUTABLE LANGUAGE sql AS
$$ SELECT md5(lower(btrim(v))) $$;
CREATE FUNCTION ts_mask.person(v text) RETURNS text IMMUTABLE LANGUAGE sql AS
$$ SELECT CASE WHEN v IS NULL OR btrim(v) = '' THEN v ELSE 'Person ' || upper(left(ts_mask.h(v), 6)) END $$;
CREATE FUNCTION ts_mask.username(v text) RETURNS text IMMUTABLE LANGUAGE sql AS
$$ SELECT CASE WHEN v IS NULL OR btrim(v) = '' THEN v ELSE 'user_' || left(ts_mask.h(v), 8) END $$;
CREATE FUNCTION ts_mask.email(v text) RETURNS text IMMUTABLE LANGUAGE sql AS
$$ SELECT CASE WHEN v IS NULL OR btrim(v) = '' THEN v ELSE 'u' || left(ts_mask.h(v), 10) || '@example.invalid' END $$;
CREATE FUNCTION ts_mask.phone(v text) RETURNS text IMMUTABLE LANGUAGE sql AS
$$ SELECT CASE WHEN v IS NULL OR btrim(v) = '' THEN v ELSE
     '+91 9' || lpad(((('x' || left(md5(regexp_replace(v, '\D', '', 'g')), 8))::bit(32)::bigint) % 1000000000)::text, 9, '0')
   END $$;
CREATE FUNCTION ts_mask.scrub(v text) RETURNS text IMMUTABLE LANGUAGE sql AS
$$ SELECT regexp_replace(regexp_replace(v, ts_mask.email_re(), '[email]', 'g'), ts_mask.phone_re(), '[phone]', 'g') $$;

-- The structured columns and how each is masked (kind: person | username | email | phone).
CREATE TABLE ts_mask.columns (tbl text, col text, kind text);
INSERT INTO ts_mask.columns VALUES
  ('candidates', 'candidate_name', 'person'), ('candidates', 'recruiter_name', 'person'),
  ('candidates', 'email_addr', 'email'), ('candidates', 'recruiter_email', 'email'),
  ('candidates', 'phone', 'phone'),
  ('team_members', 'name', 'person'), ('team_members', 'email', 'email'), ('team_members', 'phone', 'phone'),
  ('app_users', 'username', 'username'), ('app_users', 'email', 'email'),
  ('alerts', 'recruiter_email', 'email'),
  ('ai_screening_logs', 'candidate_name', 'person'),
  ('approvals', 'requestor_name', 'person'), ('approvals', 'requestor_email', 'email'),
  ('approvals', 'reviewed_by', 'person'),
  ('communication_campaigns', 'created_by', 'username'),
  ('communication_campaign_recipients', 'first_name', 'person'),
  ('communication_campaign_recipients', 'email_addr', 'email'),
  ('email_log', 'recipient', 'email'),
  ('google_sheet_import_state', 'updated_by', 'username'),
  ('hiring_managers', 'name', 'person'), ('hiring_managers', 'email', 'email'),
  ('interviews', 'interviewer_name', 'person'), ('interviews', 'interviewer_email', 'email'),
  ('performance_logs', 'recruiter_name', 'person'), ('performance_logs', 'recruiter_email', 'email'),
  ('performance_logs', 'username', 'username'),
  ('requirement_submissions', 'submitted_by', 'username'),
  ('requirements', 'created_by', 'username'), ('requirements', 'taggd_recruiter_name', 'person'),
  ('submissions', 'hm_name', 'person'), ('submissions', 'hm_email', 'email'),
  ('submissions', 'recruiter_name', 'person'), ('submissions', 'recruiter_email', 'email'),
  ('taggd_recruiters', 'name', 'person'), ('taggd_recruiters', 'email', 'email'),
  ('taggd_recruiters', 'created_by', 'username'),
  ('upload_jobs', 'recruiter_name', 'person'), ('upload_jobs', 'recruiter_email', 'email'),
  ('upload_jobs', 'owner_key', 'username'),
  ('upload_log', 'recruiter_name', 'person'), ('upload_log', 'recruiter_email', 'email'),
  ('user_login_audit', 'display_name', 'person'), ('user_login_audit', 'email', 'email'),
  ('user_login_audit', 'username', 'username'),
  ('user_registration_requests', 'name', 'person'), ('user_registration_requests', 'email', 'email'),
  ('user_registration_requests', 'username', 'username'),
  ('candidates', 'cv_filename', 'cv'), ('candidates', 'cv_url', 'cv'), ('candidates', 'cv_public_id', 'cv');

CREATE FUNCTION ts_mask.has(t text, c text) RETURNS boolean LANGUAGE sql AS
$$ SELECT EXISTS (SELECT 1 FROM information_schema.columns
                  WHERE table_schema = 'public' AND table_name = t AND column_name = c) $$;
CREATE FUNCTION ts_mask.has_table(t text) RETURNS boolean LANGUAGE sql AS
$$ SELECT to_regclass('public.' || quote_ident(t)) IS NOT NULL $$;

-- 1. E-mail addresses and phone numbers in every other text column (dates, ids and hashes skipped).
DO $$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT c.table_name, c.column_name FROM information_schema.columns c
    JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name
    WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE'
      AND c.data_type IN ('text', 'character varying')
      AND c.column_name !~* '(_at|_date|date|_hash|_id)$'
      AND NOT EXISTS (SELECT 1 FROM ts_mask.columns m WHERE m.tbl = c.table_name AND m.col = c.column_name)
  LOOP
    EXECUTE format('UPDATE %1$I SET %2$I = ts_mask.scrub(%2$I) WHERE %2$I ~ $1 OR %2$I ~ $2',
                   r.table_name, r.column_name) USING ts_mask.email_re(), ts_mask.phone_re();
  END LOOP;
END $$;

-- 2. A candidate's own name (in full, and each word of 3+ letters) out of their free text.
DO $$
DECLARE c text;
BEGIN
  IF NOT ts_mask.has('candidates', 'candidate_name') THEN RETURN; END IF;
  FOREACH c IN ARRAY ARRAY['cv_summary', 'remarks', 'candidate_feedback', 'extra_fields'] LOOP
    IF ts_mask.has('candidates', c) THEN
      EXECUTE format($q$
        UPDATE candidates SET %1$I = regexp_replace(%1$I,
          '\m(' || array_to_string(ARRAY(
             SELECT w FROM regexp_split_to_table(regexp_replace(candidate_name, '[^[:alpha:] ]', ' ', 'g'), '\s+') AS w
             WHERE length(w) >= 3), '|') || ')\M', '[name]', 'gi')
        WHERE %1$I IS NOT NULL AND candidate_name ~ '[[:alpha:]]{3}'$q$, c);
    END IF;
  END LOOP;
END $$;

-- 3. The structured columns.
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM ts_mask.columns LOOP
    CONTINUE WHEN NOT ts_mask.has(r.tbl, r.col);
    IF r.kind = 'cv' THEN  -- the CV files are not restored; keep only the extension
      EXECUTE format($q$UPDATE %1$I SET %2$I = CASE WHEN %2$I IS NULL OR btrim(%2$I) = '' THEN %2$I
                       ELSE 'staging-cv-' || id || coalesce(substring(%2$I from '\.[A-Za-z0-9]{2,5}$'), '') END$q$,
                     r.tbl, r.col);
    ELSE
      EXECUTE format('UPDATE %1$I SET %2$I = ts_mask.%3$s(%2$I) WHERE %2$I IS NOT NULL', r.tbl, r.col, r.kind);
    END IF;
  END LOOP;
END $$;

-- 4. Logs, caches, tokens and secrets; passwords disabled.
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['email_log', 'user_login_audit', 'password_reset_tokens', 'user_registration_requests',
                           'parsed_resume_cache', 'embedding_cache', 'match_results', 'match_audit_log',
                           'ai_screening_logs'] LOOP
    IF ts_mask.has_table(t) THEN EXECUTE format('DELETE FROM %I', t); END IF;
  END LOOP;
  IF ts_mask.has('team_members', 'gemini_api_key_enc') THEN
    UPDATE team_members SET gemini_api_key_enc = NULL;
  END IF;
  IF ts_mask.has('communication_campaign_recipients', 'tracking_token') THEN
    UPDATE communication_campaign_recipients SET tracking_token = md5(random()::text);
  END IF;
  IF ts_mask.has('app_settings', 'key') THEN
    DELETE FROM app_settings WHERE key ~* '(password|passwd|secret|token|api_?key|credential|smtp|gmail|oauth|whatsapp)';
  END IF;
  IF ts_mask.has('app_users', 'password') THEN
    UPDATE app_users SET password = '!disabled-in-staging';
  END IF;
END $$;

-- 5. The check: nothing that looks like an address or a phone number is left, structured columns
--    hold only masked values. Counts only; the values are never printed.
DO $$
DECLARE r record; n bigint; total bigint := 0;
BEGIN
  FOR r IN
    SELECT c.table_name, c.column_name FROM information_schema.columns c
    JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name
    WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE'
      AND c.data_type IN ('text', 'character varying')
      AND c.column_name !~* '(_at|_date|date|_hash|_id)$'
      AND NOT EXISTS (SELECT 1 FROM ts_mask.columns m WHERE m.tbl = c.table_name AND m.col = c.column_name
                      AND m.kind = 'phone')
  LOOP
    EXECUTE format('SELECT count(*) FROM %1$I WHERE %2$I ~ $1 OR %2$I ~ $2', r.table_name, r.column_name)
      INTO n USING ts_mask.email_re(), ts_mask.phone_re();
    IF n > 0 THEN
      RAISE WARNING 'mask check: %.% still has % value(s) with an e-mail or phone', r.table_name, r.column_name, n;
      total := total + n;
    END IF;
  END LOOP;
  FOR r IN SELECT * FROM ts_mask.columns WHERE kind IN ('person', 'email', 'phone') LOOP
    CONTINUE WHEN NOT ts_mask.has(r.tbl, r.col);
    EXECUTE format($q$SELECT count(*) FROM %1$I WHERE %2$I IS NOT NULL AND btrim(%2$I) <> '' AND NOT %2$I ~ %3$L$q$,
                   r.tbl, r.col, CASE r.kind WHEN 'person' THEN '^Person [0-9A-F]{6}$'
                                             WHEN 'email' THEN '^u[0-9a-f]{10}@example\.invalid$'
                                             ELSE '^\+91 9[0-9]{9}$' END) INTO n;
    IF n > 0 THEN
      RAISE WARNING 'mask check: %.% has % unmasked value(s)', r.tbl, r.col, n;
      total := total + n;
    END IF;
  END LOOP;
  IF total > 0 THEN
    RAISE EXCEPTION 'mask check failed: % value(s) left; the copy must not be used', total;
  END IF;
  RAISE NOTICE 'mask check passed';
END $$;

DROP SCHEMA ts_mask CASCADE;
COMMIT;
