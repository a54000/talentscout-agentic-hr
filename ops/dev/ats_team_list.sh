#!/usr/bin/env bash
# Lists ATS team members with their ids and the clients they cover, to create TalentScout logins
# (runbook K): a recruiter needs atsTeamMemberId, a delivery lead needs clientIds (client names).
# Read-only: the query runs in a read-only transaction. Prints names and roles only, never emails
# or phone numbers. Run from the repository folder on the Mac, with the stack up.
set -euo pipefail

docker compose exec -T ats-db sh -c 'psql -X -q -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' <<'SQL'
SET default_transaction_read_only = on;
\pset footer off
\echo 'ATS team members (use "id" as atsTeamMemberId for a recruiter):'
SELECT tm.id,
       tm.name,
       COALESCE(NULLIF(tm.role, ''), '-') AS role,
       COALESCE(string_agg(c.client_name, ', ' ORDER BY c.client_name), '-') AS clients
FROM team_members tm
LEFT JOIN team_client_mappings m ON m.team_member_id = tm.id
LEFT JOIN clients c ON c.id = m.client_id
GROUP BY tm.id, tm.name, tm.role
ORDER BY tm.name;
\echo ''
\echo 'ATS clients (use these exact names as clientIds for a delivery lead):'
SELECT client_name FROM clients ORDER BY client_name;
SQL
