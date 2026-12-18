-- Read-only database role for the tim-ops MCP server (ChatGPT read access).
-- NOT executed by Claude. Run once by an admin (psql as the postgres superuser) after Uzi's explicit word:
--   psql -d tim -v ON_ERROR_STOP=1 -f ops/postgres/tim_ops_ro.sql
-- Then set the password interactively (never in a file, chat or commit) and store it in the Keychain:
--   \password tim_ops_ro
-- The server refuses any connection whose role is not tim_ops_ro, is privileged, may create objects or has a
-- write right on any table, view or sequence of ANY schema (src/ops_mcp/marketdata.py, _check_role).

CREATE ROLE tim_ops_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 5;
ALTER ROLE tim_ops_ro SET default_transaction_read_only = on;
ALTER ROLE tim_ops_ro SET statement_timeout = '60s';
ALTER ROLE tim_ops_ro SET idle_in_transaction_session_timeout = '30s';

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM tim_ops_ro;
REVOKE CREATE ON SCHEMA public FROM tim_ops_ro;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM tim_ops_ro;
REVOKE CREATE ON DATABASE tim FROM tim_ops_ro;
GRANT CONNECT ON DATABASE tim TO tim_ops_ro;
GRANT USAGE ON SCHEMA public TO tim_ops_ro;
-- Only the tables the read tools use. ingestion_outbox (internal queue) is deliberately not granted.
GRANT SELECT ON agg_trades, candles, orderflow_observations, orderflow_validations, orderflow_validations_long,
    observations, research_cases, ingestion_gap_incidents, ingestion_metrics, ingestion_cursors TO tim_ops_ro;

-- Verification (SELECT only). Expected: role exists, 0 rows everywhere below, cannot create in ANY schema.
-- All queries cover EVERY non-system schema (not only "public"), tables/views/materialized/foreign tables and column-level rights.
SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls FROM pg_roles WHERE rolname = 'tim_ops_ro';
SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_toast%' AND n.nspname NOT LIKE 'pg\_temp\_%'
   AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
   AND (has_table_privilege('tim_ops_ro', c.oid, 'INSERT') OR has_table_privilege('tim_ops_ro', c.oid, 'UPDATE')
        OR has_table_privilege('tim_ops_ro', c.oid, 'DELETE') OR has_table_privilege('tim_ops_ro', c.oid, 'TRUNCATE')
        OR has_any_column_privilege('tim_ops_ro', c.oid, 'INSERT') OR has_any_column_privilege('tim_ops_ro', c.oid, 'UPDATE'));
SELECT n.nspname FROM pg_namespace n
 WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_toast%' AND n.nspname NOT LIKE 'pg\_temp\_%'
   AND has_schema_privilege('tim_ops_ro', n.oid, 'CREATE');

-- ---- PUBLIC-Rechte (gelten fuer JEDE Rolle, also auch fuer tim_ops_ro). Jede der folgenden Abfragen muss
-- 0 Zeilen (bzw. false) liefern. Der MCP-Server prueft dasselbe bei jeder Verbindung und verweigert sonst.
-- Nur ansehen: ein REVOKE FROM PUBLIC aendert die Rechte ALLER Rollen und braucht Uzis Wort.
-- 1) Tabellen/Sichten in jedem Schema, auf die PUBLIC schreiben darf:
SELECT n.nspname, c.relname, a.privilege_type FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
       LATERAL aclexplode(c.relacl) a
 WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_toast%' AND n.nspname NOT LIKE 'pg\_temp\_%'
   AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND a.grantee = 0
   AND a.privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE');
-- 2) Sequenzen in jedem Schema, die PUBLIC nutzen darf (nextval veraendert den Stand):
SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
       LATERAL aclexplode(c.relacl) a
 WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_toast%' AND n.nspname NOT LIKE 'pg\_temp\_%'
   AND c.relkind = 'S' AND a.grantee = 0 AND a.privilege_type IN ('USAGE', 'UPDATE');
-- 3) Funktionen mit Besitzerrechten (SECURITY DEFINER) in jedem Schema, die tim_ops_ro ausfuehren darf:
SELECT n.nspname, p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
 WHERE p.prosecdef AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_toast%'
   AND n.nspname NOT LIKE 'pg\_temp\_%' AND has_function_privilege('tim_ops_ro', p.oid, 'EXECUTE');
-- 4) Darf die Rolle Schemata oder (ueber PUBLIC) Objekte anlegen, gehoert ihr etwas, ist sie in anderen Rollen Mitglied?
SELECT has_database_privilege('tim_ops_ro', current_database(), 'CREATE') AS can_create_schema,
       EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member WHERE r.rolname = 'tim_ops_ro') AS has_memberships,
       EXISTS (SELECT 1 FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner WHERE r.rolname = 'tim_ops_ro') AS owns_objects;
-- Hinweis: PUBLIC darf standardmaessig TEMP-Tabellen anlegen (nur in der eigenen Sitzung, verschwinden beim Trennen);
-- das ist kein dauerhafter Schreibzugriff. Wer es trotzdem sperren will: REVOKE TEMP ON DATABASE tim FROM PUBLIC (Wort von Uzi).
