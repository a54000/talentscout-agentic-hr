-- TS-EA-08 / ADR-0007: the SELECT-only role the TalentScout connector uses to read the ATS.
-- Idempotent: safe to run again (it also resets the password and the grants).
-- The password comes from the environment, so it is never typed on a command line:
--   docker compose exec -T -e TALENTSCOUT_READER_PASSWORD ats-db \
--     psql -v ON_ERROR_STOP=1 -U hrguru -d hrguru_ats < apps/ats/deploy/sql/talentscout_reader.sql
\getenv reader_password TALENTSCOUT_READER_PASSWORD
\if :{?reader_password}
\else
  \warn 'TALENTSCOUT_READER_PASSWORD is not set; nothing changed'
  -- psql has no "exit with error"; a failing statement under ON_ERROR_STOP stops with exit code 3.
  SELECT 'TALENTSCOUT_READER_PASSWORD missing'::int;
\endif

DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'talentscout_reader') THEN
    CREATE ROLE talentscout_reader LOGIN;
  END IF;
END $$;

ALTER ROLE talentscout_reader WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  CONNECTION LIMIT 3 PASSWORD :'reader_password';
-- Every transaction is read-only unless the session changes it; the grants below make writes
-- impossible even then.
ALTER ROLE talentscout_reader SET default_transaction_read_only = on;
ALTER ROLE talentscout_reader SET statement_timeout = '30s';

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM talentscout_reader;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM talentscout_reader;
GRANT CONNECT ON DATABASE :"DBNAME" TO talentscout_reader;
GRANT USAGE ON SCHEMA public TO talentscout_reader;
-- Only what TalentScout needs (no users, passwords, tokens, settings or logs).
GRANT SELECT ON candidates, requirements, requirement_checks, requirement_submissions TO talentscout_reader;
-- TS-E7-09: who sourced a submission. Three columns only: no email, phone, API keys or login data.
-- (REVOKE ALL above also removes column grants, so this stays idempotent.)
GRANT SELECT (id, name, role) ON team_members TO talentscout_reader;
