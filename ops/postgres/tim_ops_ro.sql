-- Read-only database role for the tim-ops MCP server (ChatGPT read access).
-- NOT executed by Claude. Run once by an admin (psql as the postgres superuser) after Uzi's explicit word:
--   psql -d tim -v ON_ERROR_STOP=1 -f ops/postgres/tim_ops_ro.sql
-- Then set the password interactively (never in a file, chat or commit) and store it in the Keychain:
--   \password tim_ops_ro
-- The server refuses any connection whose role is not tim_ops_ro, is privileged, may create objects or has a
-- write right on any public table (src/ops_mcp/marketdata.py, _check_role).

CREATE ROLE tim_ops_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 5;
ALTER ROLE tim_ops_ro SET default_transaction_read_only = on;
ALTER ROLE tim_ops_ro SET statement_timeout = '60s';
ALTER ROLE tim_ops_ro SET idle_in_transaction_session_timeout = '30s';

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM tim_ops_ro;
REVOKE CREATE ON SCHEMA public FROM tim_ops_ro;
GRANT CONNECT ON DATABASE tim TO tim_ops_ro;
GRANT USAGE ON SCHEMA public TO tim_ops_ro;
-- Only the tables the read tools use. ingestion_outbox (internal queue) is deliberately not granted.
GRANT SELECT ON agg_trades, candles, orderflow_observations, orderflow_validations, orderflow_validations_long,
    observations, research_cases, ingestion_gap_incidents, ingestion_metrics, ingestion_cursors TO tim_ops_ro;

-- Verification (SELECT only). Expected: role exists, 0 writable tables, cannot create.
SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = 'tim_ops_ro';
SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
   AND (has_table_privilege('tim_ops_ro', c.oid, 'INSERT') OR has_table_privilege('tim_ops_ro', c.oid, 'UPDATE')
        OR has_table_privilege('tim_ops_ro', c.oid, 'DELETE') OR has_table_privilege('tim_ops_ro', c.oid, 'TRUNCATE'));
SELECT has_schema_privilege('tim_ops_ro', 'public', 'CREATE') AS can_create;
