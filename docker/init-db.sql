-- ==============================================================================
-- SupplyPatch — Dual-Role PostgreSQL Initialization
-- Run in: Docker (postgres container). For Supabase, use the adapted SQL in docs/SCHEMA.md section 1.2.
-- ==============================================================================

-- Extensions
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

-- ==============================================================================
-- Role 1: supplypatch_app — Operational Read/Write Role
-- Used by: WMS/OMS APIs, Chaos Lab, Patch Executor
-- ==============================================================================
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'supplypatch_app') THEN
        CREATE ROLE supplypatch_app LOGIN PASSWORD 'supplypatch_app_dev_pass';
    END IF;
END
$$;

-- ==============================================================================
-- Role 2: supplypatch_readonly — Strictly Read-Only Diagnostic Role
-- Used by: Triage Copilot SQL Runner ONLY
-- Constraints: default_transaction_read_only = on, statement_timeout = 3000ms
-- ==============================================================================
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'supplypatch_readonly') THEN
        CREATE ROLE supplypatch_readonly LOGIN PASSWORD 'supplypatch_ro_dev_pass';
    END IF;
END
$$;

GRANT CONNECT ON DATABASE supplypatch TO supplypatch_app, supplypatch_readonly;
GRANT USAGE, CREATE ON SCHEMA public TO supplypatch_app;
GRANT USAGE ON SCHEMA public TO supplypatch_readonly;

-- App role: full CRUD on tables + sequence usage
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO supplypatch_app;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO supplypatch_app;

-- Read-only role: SELECT only on all tables
ALTER DEFAULT PRIVILEGES FOR ROLE supplypatch_app IN SCHEMA public
    GRANT SELECT ON TABLES TO supplypatch_readonly;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT ON TABLES TO supplypatch_readonly;

-- Read-only role constraints (defense in depth)
GRANT pg_read_all_stats TO supplypatch_readonly;
ALTER ROLE supplypatch_readonly SET default_transaction_read_only = on;
ALTER ROLE supplypatch_readonly SET statement_timeout = '3000ms';

-- ==============================================================================
-- IMPORTANT (Supabase SQL Editor caveats):
-- 1. Supabase may not allow creating custom roles via SQL Editor depending on
--    your project's plan and role restrictions. You may need to create roles
--    through the Supabase Dashboard (Database > Roles) instead.
-- 2. `ALTER ROLE ... SET default_transaction_read_only = on` and
--    `statement_timeout` are session-level defaults; they apply to new
--    connections for that role.
-- 3. `pg_read_all_stats` may not be available on Supabase; omit if it errors.
-- 4. At the end of Alembic migration 0001_initial_schema.py, explicitly run:
--    GRANT SELECT ON ALL TABLES IN SCHEMA public TO supplypatch_readonly;
-- ==============================================================================