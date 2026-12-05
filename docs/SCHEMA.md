# Database Schema & Support SQL Reference (`docs/SCHEMA.md`)

**Database:** PostgreSQL 16+ (Supabase Free Tier runs PostgreSQL 17) + pgvector (Supabase or Docker `pgvector/pgvector:pg16`)  
**Extensions:** `pgcrypto`, `vector`  
**Migrations:** Alembic (`backend/alembic/`)

---

## 1. Dual-Role Initialization

### 1.1 Local Docker (PostgreSQL 16)

Run `docker/init-db.sql` automatically via the Postgres container entrypoint, or execute it manually:

```sql
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'supplypatch_app') THEN
        CREATE ROLE supplypatch_app LOGIN PASSWORD 'supplypatch_app_dev_pass';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'supplypatch_readonly') THEN
        CREATE ROLE supplypatch_readonly LOGIN PASSWORD 'supplypatch_ro_dev_pass';
    END IF;
END
$$;

GRANT CONNECT ON DATABASE supplypatch TO supplypatch_app, supplypatch_readonly;
GRANT USAGE, CREATE ON SCHEMA public TO supplypatch_app;
GRANT USAGE ON SCHEMA public TO supplypatch_readonly;

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO supplypatch_app;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO supplypatch_app;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT ON TABLES TO supplypatch_readonly;

GRANT pg_read_all_stats TO supplypatch_readonly;
ALTER ROLE supplypatch_readonly SET default_transaction_read_only = on;
ALTER ROLE supplypatch_readonly SET statement_timeout = '3000ms';
ALTER ROLE supplypatch_app SET statement_timeout = '10000ms';
```

### 1.2 Supabase Free Tier (PostgreSQL 17 + pgvector)

Supabase's database is named `postgres` (not `supplypatch`), and the `postgres` role has `CREATEROLE` / `CREATEDB` but is **not** a superuser. Run this adapted SQL in the Supabase SQL Editor, replacing the placeholder passwords with strong URL-safe values (and store the same values in `.env`):

```sql
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'supplypatch_app') THEN
        CREATE ROLE supplypatch_app LOGIN PASSWORD 'REPLACE_APP_PASSWORD';
    ELSE
        ALTER ROLE supplypatch_app WITH LOGIN PASSWORD 'REPLACE_APP_PASSWORD';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'supplypatch_readonly') THEN
        CREATE ROLE supplypatch_readonly LOGIN PASSWORD 'REPLACE_READONLY_PASSWORD';
    ELSE
        ALTER ROLE supplypatch_readonly WITH LOGIN PASSWORD 'REPLACE_READONLY_PASSWORD';
    END IF;
END
$$;

GRANT CONNECT ON DATABASE postgres TO supplypatch_app, supplypatch_readonly;
GRANT USAGE, CREATE ON SCHEMA public TO supplypatch_app;
GRANT USAGE ON SCHEMA public TO supplypatch_readonly;

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO supplypatch_app;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO supplypatch_app;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    GRANT SELECT ON TABLES TO supplypatch_readonly;

ALTER ROLE supplypatch_readonly SET default_transaction_read_only = on;
ALTER ROLE supplypatch_readonly SET statement_timeout = '3000ms';
ALTER ROLE supplypatch_app SET statement_timeout = '10000ms';
```

> **Supabase caveats:** `GRANT pg_read_all_stats` is omitted because the Supabase `postgres` role is not a superuser and cannot grant predefined roles. The app role's `statement_timeout` is set at the role level because Supavisor transaction mode does not reliably preserve session-level startup parameters. The `ALTER DEFAULT PRIVILEGES FOR ROLE supplypatch_app` line from the Docker setup is unnecessary on Supabase because Alembic migrations run as `postgres` through `DIRECT_URL`.

### 1.3 Supabase Connection Pooler (IPv4)

| Purpose | Pooler | Port | Role | URL |
|---|---|---|---|---|
| App / readonly runtime | Transaction mode (Supavisor) | `6543` | `supplypatch_app.<project-ref>` / `supplypatch_readonly.<project-ref>` | `DATABASE_URL`, `DATABASE_READONLY_URL` |
| Alembic migrations | Session mode | `5432` | `postgres.<project-ref>` | `DIRECT_URL` |

- Append `?ssl=require&prepared_statement_cache_size=0` to transaction-pooler URLs. Named prepared statements are not safe in transaction mode; SQLAlchemy's asyncpg dialect disables its cache when `prepared_statement_cache_size=0`.
- Use the session pooler for DDL/migrations; it supports prepared statements and session state.
- Percent-encode special characters in passwords in every URL (`#` -> `%23`, `@` -> `%40`, `/` -> `%2F`).
- The pooler username is `<database-role>.<project-ref>`, not just the role name.

> **Important Alembic Note:** At the end of migration `0001_initial_schema.py`, explicitly run `GRANT SELECT ON ALL TABLES IN SCHEMA public TO supplypatch_readonly;` so existing tables are guaranteed readable regardless of which role executed `alembic upgrade head`.

---

## 2. Canonical Table Definitions (12 Tables)

### 2.1 Operational Supply Chain Tables (WMS / OMS)

```sql
CREATE TABLE warehouses (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    code        VARCHAR(20) NOT NULL UNIQUE,           -- WH-CHN-01, WH-BLR-01, WH-MUM-01
    name        VARCHAR(120) NOT NULL,
    city        VARCHAR(80) NOT NULL,
    region      VARCHAR(40) NOT NULL,                  -- SOUTH, WEST, NORTH
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE skus (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sku_code    VARCHAR(32) NOT NULL UNIQUE,           -- SKU-1001..SKU-1010
    name        VARCHAR(150) NOT NULL,
    category    VARCHAR(60) NOT NULL,
    unit_price  NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE inventory (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    warehouse_id  UUID NOT NULL REFERENCES warehouses(id) ON DELETE RESTRICT,
    sku_id        UUID NOT NULL REFERENCES skus(id) ON DELETE RESTRICT,
    on_hand_qty   INTEGER NOT NULL DEFAULT 0 CHECK (on_hand_qty >= 0),
    allocated_qty INTEGER NOT NULL DEFAULT 0 CHECK (allocated_qty >= 0),
    safety_stock  INTEGER NOT NULL DEFAULT 10 CHECK (safety_stock >= 0),
    reorder_point INTEGER NOT NULL DEFAULT 25 CHECK (reorder_point >= 0),
    version       INTEGER NOT NULL DEFAULT 1,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_inventory_wh_sku UNIQUE (warehouse_id, sku_id)
);
CREATE INDEX idx_inventory_wh_sku ON inventory (warehouse_id, sku_id);
-- ATP = on_hand_qty - allocated_qty.
-- Normal WMS service enforces allocated_qty <= on_hand_qty; Chaos INC-02 intentionally
-- injects allocated_qty > on_hand_qty to simulate legacy ERP/WMS sync drift (see ADR-008).

CREATE TABLE inventory_ledger (
    id              BIGSERIAL PRIMARY KEY,
    warehouse_id    UUID NOT NULL REFERENCES warehouses(id) ON DELETE RESTRICT,
    sku_id          UUID NOT NULL REFERENCES skus(id) ON DELETE RESTRICT,
    delta_on_hand   INTEGER NOT NULL DEFAULT 0,
    delta_allocated INTEGER NOT NULL DEFAULT 0,
    reason_code     VARCHAR(50) NOT NULL,              -- ORDER_ALLOC, ORDER_CANCEL, PATCH_RECONCILE, REROUTE, RECEIPT
    reference_id    VARCHAR(64) NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_ledger_wh_sku_created ON inventory_ledger (warehouse_id, sku_id, created_at DESC);

CREATE TABLE orders (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_number          VARCHAR(40) NOT NULL UNIQUE, -- ORD-2026-0001
    external_order_ref    VARCHAR(80) UNIQUE,          -- Partner idempotency key
    customer_name         VARCHAR(120) NOT NULL,
    ship_to_city          VARCHAR(80) NOT NULL,
    assigned_warehouse_id UUID REFERENCES warehouses(id) ON DELETE RESTRICT,
    priority              VARCHAR(16) NOT NULL DEFAULT 'STANDARD'
                          CHECK (priority IN ('EXPEDITED', 'HIGH', 'STANDARD')),
    status                VARCHAR(24) NOT NULL DEFAULT 'CREATED'
                          CHECK (status IN ('CREATED', 'ALLOCATING', 'ALLOCATED', 'BACKORDERED', 'SHIPPED', 'FAILED', 'CANCELLED')),
    sla_due_at            TIMESTAMPTZ NOT NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_orders_status_sla ON orders (status, sla_due_at);
CREATE INDEX idx_orders_warehouse_status ON orders (assigned_warehouse_id, status);

CREATE TABLE order_items (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id      UUID NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    sku_id        UUID NOT NULL REFERENCES skus(id) ON DELETE RESTRICT,
    ordered_qty   INTEGER NOT NULL CHECK (ordered_qty > 0),
    allocated_qty INTEGER NOT NULL DEFAULT 0 CHECK (allocated_qty >= 0),
    CONSTRAINT uq_order_item_sku UNIQUE (order_id, sku_id)
);
CREATE INDEX idx_order_items_order_id ON order_items (order_id);
CREATE INDEX idx_order_items_sku_id ON order_items (sku_id);

CREATE TABLE integration_dlq (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_system     VARCHAR(60) NOT NULL,            -- ERP_SAP, PARTNER_EDI
    idempotency_key   VARCHAR(100) NOT NULL,
    raw_payload       JSONB NOT NULL,
    patched_payload   JSONB,
    error_code        VARCHAR(64) NOT NULL,
    validation_errors JSONB NOT NULL,
    status            VARCHAR(24) NOT NULL DEFAULT 'FAILED'
                      CHECK (status IN ('FAILED', 'REPLAYED', 'DISCARDED')),
    replayed_order_id UUID REFERENCES orders(id) ON DELETE SET NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    replayed_at       TIMESTAMPTZ
);
CREATE INDEX idx_dlq_status_created ON integration_dlq (status, created_at DESC);
```

### 2.2 Support Operations, Telemetry & Knowledge Tables

```sql
CREATE TABLE incidents (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    incident_key   VARCHAR(32) NOT NULL UNIQUE,        -- SP-1001
    scenario_code  VARCHAR(20),                        -- INC-01..INC-05 or NULL
    title          VARCHAR(200) NOT NULL,
    description    TEXT NOT NULL,
    severity       VARCHAR(4) NOT NULL CHECK (severity IN ('P1', 'P2', 'P3')),
    status         VARCHAR(24) NOT NULL DEFAULT 'OPEN'
                   CHECK (status IN ('OPEN', 'TRIAGING', 'PATCH_READY', 'RESOLVED')),
    correlation_id VARCHAR(64) NOT NULL,
    error_code     VARCHAR(64) NOT NULL,
    sla_due_at     TIMESTAMPTZ NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at    TIMESTAMPTZ
);
CREATE INDEX idx_incidents_status_sla ON incidents (status, sla_due_at);
CREATE INDEX idx_incidents_correlation ON incidents (correlation_id);

CREATE TABLE incident_logs (
    id             BIGSERIAL PRIMARY KEY,
    incident_id    UUID REFERENCES incidents(id) ON DELETE SET NULL,
    correlation_id VARCHAR(64) NOT NULL,
    service        VARCHAR(40) NOT NULL,               -- oms-api, wms-allocator, edi-gateway, db-monitor
    level          VARCHAR(16) NOT NULL CHECK (level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')),
    event          VARCHAR(80) NOT NULL,
    message        TEXT NOT NULL,
    context_json   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_incident_logs_incident_created ON incident_logs (incident_id, created_at DESC);
CREATE INDEX idx_incident_logs_corr ON incident_logs (correlation_id);

CREATE TABLE sop_runbooks (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    runbook_code     VARCHAR(32) NOT NULL UNIQUE,      -- SOP-LOCK-001..SOP-SLA-005
    title            VARCHAR(200) NOT NULL,
    category         VARCHAR(40) NOT NULL,             -- LOCKS, INVENTORY, EDI_DLQ, PERFORMANCE, SLA_ROUTING
    error_codes      TEXT[] NOT NULL DEFAULT '{}',
    content_markdown TEXT NOT NULL,
    search_vector    TSVECTOR GENERATED ALWAYS AS (
                         setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
                         setweight(to_tsvector('english', coalesce(content_markdown, '')), 'B')
                     ) STORED,
    embedding        vector(384),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_sop_fts ON sop_runbooks USING GIN (search_vector);
CREATE INDEX idx_sop_embedding ON sop_runbooks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE triage_runs (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    incident_id        UUID NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    llm_provider       VARCHAR(32) NOT NULL,
    llm_model          VARCHAR(80) NOT NULL,
    diagnostic_results JSONB NOT NULL,
    blast_radius       JSONB NOT NULL,
    retrieved_runbooks JSONB NOT NULL,
    triage_plan        JSONB NOT NULL,
    critic_status      VARCHAR(32) NOT NULL
                       CHECK (critic_status IN ('APPROVED_FOR_DRYRUN', 'BLOCKED_UNSAFE')),
    critic_notes       TEXT NOT NULL DEFAULT '',
    duration_ms        INTEGER NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_triage_runs_incident ON triage_runs (incident_id, created_at DESC);

CREATE TABLE patch_audit_log (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    incident_id          UUID NOT NULL REFERENCES incidents(id) ON DELETE RESTRICT,
    triage_run_id        UUID REFERENCES triage_runs(id) ON DELETE SET NULL,
    action_type          VARCHAR(64) NOT NULL,
    executed_sql_summary TEXT NOT NULL,
    before_snapshot      JSONB NOT NULL,
    after_snapshot       JSONB NOT NULL,
    rollback_strategy    TEXT NOT NULL,
    operator_note        TEXT NOT NULL DEFAULT '',
    applied_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_patch_audit_incident ON patch_audit_log (incident_id, applied_at DESC);
```

---

## 3. Baseline Seed Dataset (`backend/app/scripts/seed_db.py`)

* **3 Warehouses:**
* `WH-CHN-01` — Chennai Fulfillment Hub (Chennai, `SOUTH`)
* `WH-BLR-01` — Bengaluru Distribution Center (Bengaluru, `SOUTH`)
* `WH-MUM-01` — Mumbai Regional Depot (Mumbai, `WEST`)


* **10 SKUs (`SKU-1001`..`SKU-1010`):** Footwear, Apparel, Electronics Accessories, Cold-Chain Kits.
* **30 Inventory Rows** (3 warehouses × 10 SKUs) with clean initial ATP (`on_hand_qty >= allocated_qty`, `safety_stock=15`, `reorder_point=30`).
* **12 Baseline Orders** across `CREATED`, `ALLOCATED`, and `SHIPPED` states with matching `order_items` and `inventory_ledger` rows so the initial ATP audit returns **0 drift**.
* **5 SOP Runbooks (`runbooks/*.md`):**
1. `SOP-LOCK-001.md` (`DB_LOCK_TIMEOUT`)
2. `SOP-INV-002.md` (`ATP_INVARIANT_BREACH`)
3. `SOP-EDI-003.md` (`EDI_SCHEMA_VALIDATION_FAILED`)
4. `SOP-PERF-004.md` (`QUERY_TIMEOUT_EXCEEDED`)
5. `SOP-SLA-005.md` (`STOCKOUT_ALLOCATION_FAILED`)



---

## 4. Canonical Read-Only Diagnostic Queries

All executed strictly via `sqlglot` + `supplypatch_readonly`:

1. **Blocking DB Locks (`INC-01`):**

```sql
SELECT blocked.pid AS blocked_pid,
       blocking.pid AS blocking_pid,
       blocked.state,
       COALESCE(EXTRACT(EPOCH FROM (NOW() - blocked.query_start))::INT, 0) AS wait_seconds,
       LEFT(blocked.query, 200) AS blocked_query,
       LEFT(blocking.query, 200) AS blocking_query
FROM pg_stat_activity blocked
JOIN pg_locks bl ON bl.pid = blocked.pid AND NOT bl.granted
JOIN pg_locks kl ON kl.locktype = bl.locktype
     AND kl.relation IS NOT DISTINCT FROM bl.relation
     AND kl.page IS NOT DISTINCT FROM bl.page
     AND kl.tuple IS NOT DISTINCT FROM bl.tuple
     AND kl.pid <> bl.pid AND kl.granted
JOIN pg_stat_activity blocking ON blocking.pid = kl.pid
LIMIT 20;
```

2. **Orphaned Allocation & Negative ATP Drift (`INC-02`):**

```sql
SELECT i.id::TEXT AS inventory_id,
       w.code AS warehouse_code,
       s.sku_code,
       i.on_hand_qty,
       i.allocated_qty AS recorded_allocated,
       COALESCE(SUM(oi.allocated_qty) FILTER (WHERE o.status IN ('ALLOCATING', 'ALLOCATED')), 0)::INT AS true_open_allocated,
       (i.on_hand_qty - i.allocated_qty) AS current_atp
FROM inventory i
JOIN warehouses w ON w.id = i.warehouse_id
JOIN skus s ON s.id = i.sku_id
LEFT JOIN orders o ON o.assigned_warehouse_id = i.warehouse_id
LEFT JOIN order_items oi ON oi.order_id = o.id AND oi.sku_id = i.sku_id
GROUP BY i.id, w.code, s.sku_code, i.on_hand_qty, i.allocated_qty
HAVING i.allocated_qty <> COALESCE(SUM(oi.allocated_qty) FILTER (WHERE o.status IN ('ALLOCATING', 'ALLOCATED')), 0)
    OR (i.on_hand_qty - i.allocated_qty) < 0
LIMIT 50;
```

3. **Multi-Echelon Alternative Warehouse ATP (`INC-05`):**

```sql
SELECT w.id::TEXT AS warehouse_id,
       w.code AS warehouse_code,
       w.city,
       s.sku_code,
       i.on_hand_qty,
       i.allocated_qty,
       (i.on_hand_qty - i.allocated_qty) AS available_to_promise,
       i.safety_stock
FROM inventory i
JOIN warehouses w ON w.id = i.warehouse_id
JOIN skus s ON s.id = i.sku_id
WHERE s.sku_code = :sku_code
  AND w.is_active = TRUE
ORDER BY (i.on_hand_qty - i.allocated_qty) DESC
LIMIT 10;
```
