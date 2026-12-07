# Phased Implementation Plan — SupplyPatch (`docs/IMPLEMENTATION_PLAN.md`)

> **Execution Rule:** Give your AI agent **ONE Task ID at a time** (e.g., *"Implement `T1.2` per `RULES.md`, `docs/SCHEMA.md`, and `docs/IMPLEMENTATION_PLAN.md`. Run the verify command before concluding."*).
> If OpenCode fails `make check` twice on any task, escalate that exact Task ID + stderr to OpenCode + Nemotron 3.5 Super VL (visual QA / deep debugging).

---

## Phase 0 — Infrastructure, Schema & Runbook Knowledge Base (Days 1–2)

- [x] **T0.1 — Docker Compose & Dual-Role PostgreSQL Setup**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `docker-compose.yml`, `docker/init-db.sql`, `backend/Dockerfile`, `frontend/Dockerfile`
  - **Scope:** `pgvector/pgvector:pg16` with healthcheck, `init-db.sql` creating `supplypatch_app` & `supplypatch_readonly` roles (`default_transaction_read_only = on`, `3000ms` timeout).
  - **Verify:** `make up-db && docker compose exec postgres psql -U supplypatch_readonly -d supplypatch -c "SELECT 1;"`

- [x] **T0.2 — Backend Core Config, Dual Async Engines, Logging & Health**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/main.py`, `backend/app/core/config.py`, `backend/app/core/database.py`, `backend/app/core/logging.py`, `backend/app/core/errors.py`, `backend/app/api/v1/health.py`
  - **Scope:** `pydantic-settings` config (`ENABLE_CHAOS_LAB: bool = False`), dual `AsyncEngine` pools (`app_engine`, `readonly_engine`), `CorrelationIdMiddleware`, standardized JSON error envelope, JSON `structlog`, `/api/v1/health`.
  - **Verify:** `make lint-backend && make typecheck-backend`

- [x] **T0.3 — SQLAlchemy 2.0 Models & Initial Alembic Migration**
  - **Model:** OpenCode (`DeepSeek V4`) *(Backup: OpenCode + Nemotron 3.5 Super VL if pgvector/generated `tsvector` Alembic syntax trips up)*
  - **Files:** `backend/app/models/__init__.py`, `backend/app/models/wms.py`, `backend/app/models/support.py`, `backend/alembic/env.py`, `backend/alembic/versions/0001_initial_schema.py`
  - **Scope:** All 12 tables, constraints, GIN/HNSW indexes from `docs/SCHEMA.md`, plus explicit `GRANT SELECT ON ALL TABLES` to `supplypatch_readonly`.
  - **Verify:** `make migrate` succeeds cleanly; all 12 tables exist in PostgreSQL.

- [x] **T0.4 - Idempotent Seed Script & 5 Detailed SOP Runbooks**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/scripts/seed_db.py`, `runbooks/SOP-LOCK-001.md`, `runbooks/SOP-INV-002.md`, `runbooks/SOP-EDI-003.md`, `runbooks/SOP-PERF-004.md`, `runbooks/SOP-SLA-005.md`
  - **Scope:** Idempotent baseline seed (3 warehouses, 10 SKUs, 30 inventory rows, 12 orders with zero initial ATP drift) + 5 realistic enterprise SOP markdown files (Symptoms, Diagnostic SQL, Remediation, Rollback, Escalation).
  - **Verify:** Run `make seed` twice back-to-back with zero errors or duplicate rows.

- [x] **T0.5 — Local Embedding Provider & SOP Runbook Indexer**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/copilot/embeddings.py`, `backend/app/scripts/index_runbooks.py`, `backend/tests/unit/test_embeddings.py`
  - **Scope:** `local_fastembed` (`BAAI/bge-small-en-v1.5`, 384-dim) + deterministic `mock` provider; idempotent in-place embedding of all 5 seeded SOP runbooks into `sop_runbooks.embedding`; verified with pgvector cosine (`<=>`) and PostgreSQL full-text (`@@`) queries.
  - **Verify:** Run `python -m app.scripts.index_runbooks` twice; all 5 `sop_runbooks` rows have non-null 384-dim embeddings and cosine/FTS probes return `SOP-LOCK-001`.

---

## Phase 1 — Security Foundations & WMS/OMS Core (Days 3–6)

- [x] **T1.1 — 3-Layer `sqlglot` AST Guard, Redactor & HMAC Approval Tokens**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/safety/sql_guard.py`, `backend/app/safety/redactor.py`, `backend/app/safety/approval.py`, `backend/tests/unit/test_sql_guard.py`, `backend/tests/unit/test_redactor.py`, `backend/tests/unit/test_approval_token.py`
  - **Scope:** Strict `sqlglot` parser rejecting writable CTEs, DML, locking, forbidden PG functions, and missing/excessive `LIMIT`; recursive secret/PII redactor; HMAC-SHA256 signer/verifier.
  - **Verify:** `make test-unit`

- [x] **T1.2 — WMS/OMS Service, Order State Machine & Operational Routes**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/schemas/wms.py`, `backend/app/services/wms_service.py`, `backend/app/api/v1/wms.py`, `backend/tests/unit/test_order_state.py`
  - **Scope:** Warehouse, Inventory (computed ATP + low-stock flags), Orders CRUD/allocation with deterministic `(warehouse_id, sku_id)` row lock ordering, ledger writes, strict state-transition validation.
  - **Verify:** `make test-unit && make lint-backend && make typecheck-backend`

- [x] **T1.3 — Partner EDI Ingestion & Idempotent DLQ Replay**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/schemas/dlq.py`, `backend/app/services/dlq_service.py`, `backend/app/api/v1/integrations.py`, `backend/app/api/v1/dlq.py`, `backend/tests/integration/test_dlq_replay.py`
  - **Scope:** `POST /api/v1/integrations/orders` (routes malformed payloads to `integration_dlq` + creates `INC-03` incident) and atomic `POST /api/v1/dlq/{id}/replay` preventing duplicate order creation.
  - **Verify:** `make test-int -k test_dlq_replay`

- [x] **T1.4 — Incident Service, Dual-Sink Log Emitter & Dashboard Summary**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/schemas/incident.py`, `backend/app/services/incident_service.py`, `backend/app/api/v1/incidents.py`, `backend/app/api/v1/dashboard.py`
  - **Scope:** `emit_incident_log()` (redacts -> stdout structlog -> `incident_logs` table), SLA countdown fields, `/api/v1/dashboard/summary` KPI endpoint.
  - **Verify:** `make lint-backend && make typecheck-backend`

---

## Phase 2 — Chaos Fault Injection Lab (Days 7–9)

- [x] **T2.1 — Chaos Lab Router & Scenarios `INC-02`, `INC-03`, `INC-05` + Reset**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/services/chaos_service.py`, `backend/app/api/v1/chaos.py`, `backend/tests/integration/test_chaos_toggle.py`
  - **Scope:** Conditional router mount (`ENABLE_CHAOS_LAB`), `/chaos/reset`, and injectors for Negative ATP (`INC-02`), Malformed EDI (`INC-03`), and Chennai Stockout + Expedited SLA risk (`INC-05`).
  - **Verify:** `make test-int -k test_chaos_toggle`

- [x] **T2.2 — Async Row-Lock Simulator (`INC-01`) & Slow Batch Timeout (`INC-04`)**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/services/chaos_locks.py`, updates to `backend/app/services/chaos_service.py`, `backend/tests/integration/test_chaos_locks.py`
  - **Scope:** Dedicated managed asyncpg lock-holder registry with automatic 120s rollback/release + clean manual release handle for `RELEASE_STALE_LOCK_AND_REQUEUE` & `/chaos/reset`, plus `INC-04` slow-query timeout injector.
  - **Verify:** `make test-int -k test_chaos_locks`

---

## Phase 3 — Hybrid Runbook RAG & 5-Node LangGraph Triage Copilot (Days 10–14)

- [x] **T3.1 — Local Embeddings (`fastembed`), SOP Indexer & Hybrid Search**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/copilot/embeddings.py`, `backend/app/scripts/index_runbooks.py`, `backend/app/copilot/retriever.py`, `backend/app/api/v1/runbooks.py`, `backend/tests/integration/test_runbook_search.py`
  - **Scope:** `local_fastembed` (`BAAI/bge-small-en-v1.5`, 384-dim) + `mock` embedder; upsert script; hybrid FTS + cosine similarity + exact error-code boost retriever (zero-division safe).
  - **Verify:** `make index-runbooks && make test-int -k test_runbook_search`

- [x] **T3.2 — Pluggable LLM Client (`groq`/`mock`) & Pydantic Retry Wrapper**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/schemas/triage.py`, `backend/app/copilot/llm_client.py`, `backend/tests/unit/test_schemas.py`
  - **Scope:** Async `LLMClient` with strict JSON validation, 1 automatic Pydantic error-feedback retry, graceful fallback to `MANUAL_ESCALATION_ONLY`, and deterministic mock fixtures for all 5 scenarios.
  - **Verify:** `make test-unit -k test_schemas`

- [x] **T3.3 — Read-Only Diagnostic Toolkit & Blast Radius Calculator**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/copilot/diagnostics.py`, `backend/tests/integration/test_db_roles.py`
  - **Scope:** Executes whitelisted SQL templates via `sql_guard` + `readonly_engine` and calculates `BlastRadius`.
  - **Verify:** `make test-int -k test_db_roles`

- [x] **T3.4 — 5-Node LangGraph Workflow & Deterministic Safety Critic**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/copilot/nodes.py`, `backend/app/copilot/graph.py`, `backend/app/api/v1/triage.py`, `backend/tests/unit/test_triage_graph_mock.py`
  - **Scope:** Wire `collect_context -> run_readonly_diagnostics -> retrieve_runbooks -> synthesize_triage_plan -> safety_critic_gate`, persist `triage_runs`, expose `POST /api/v1/incidents/{id}/triage` with rate limit.
  - **Verify:** `make test-unit -k test_triage_graph_mock`

---

## Phase 4 — Transactional Dry-Run, Safe Patch Commit & RCA Export (Days 15–17)

- [x] **T4.1 - Parameterized Remediation Handlers & `SAVEPOINT` Dry-Run Engine**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/services/remediation_handlers.py`, `backend/app/services/patch_executor.py`, `backend/tests/integration/test_dry_run_rollback.py`
  - **Scope:** Typed handlers for all 5 remediation actions; `SAVEPOINT` dry-run returning `before_snapshot`, `after_snapshot`, `rows_affected`, and HMAC `approval_token` with guaranteed rollback.
  - **Verify:** `make test-int -k test_dry_run_rollback`

- [x] **T4.2 - Approved Patch Execution, Audit Log & RCA Markdown Exporter**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/api/v1/patches.py`, `backend/app/api/v1/audit.py`, `backend/app/services/rca_exporter.py`, `backend/tests/integration/test_apply_patch.py`
  - **Scope:** Token verification, atomic commit + `patch_audit_log` write + incident resolution, `/api/v1/incidents/{id}/rca` Markdown download, `/api/v1/audit-logs`.
  - **Verify:** `make test-int` (entire backend integration suite green).

- [x] **T4.3 - Transactional Dry-Run HTTP Endpoint**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `backend/app/api/v1/dry_run.py`, `backend/app/main.py`, `backend/tests/unit/test_dry_run_api.py`, `backend/tests/integration/test_dry_run_api.py`
  - **Scope:** Expose `POST /api/v1/incidents/{id}/dry-run` over the T4.1 `SAVEPOINT` engine, returning the rolled-back before/after diff, affected row count, and a 10-minute HMAC `approval_token` bound to the incident, triage run, action, targets, and parameters.
  - **Verify:** `pytest -q tests/unit tests/integration/test_dry_run_api.py`

---

## Phase 5 — Operations Control Tower UI & Demo Polish (Days 18–24)

- [x] **T5.1 — Frontend Scaffold, Strict API Types & NOC Layout Shell**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `frontend/vite.config.ts`, `frontend/tailwind.config.js`, `frontend/src/types/api.ts`, `frontend/src/api/client.ts`, `frontend/src/components/Layout.tsx`
  - **Scope:** Dark-theme NOC sidebar navigation, TanStack Query provider, typed fetch client propagating `X-Correlation-ID` and parsing backend error envelopes.
  - **Verify:** `make lint-frontend && make typecheck-frontend`

- [x] **T5.2 — Control Tower Dashboard & Chaos Lab Pages**
  - **Model:** OpenCode (`DeepSeek V4`)
  - **Files:** `frontend/src/pages/ControlTower.tsx`, `frontend/src/pages/ChaosLab.tsx`, `frontend/src/components/IncidentQueue.tsx`, `frontend/src/components/InventoryTable.tsx`, `frontend/src/components/__tests__/IncidentQueue.test.tsx`, `frontend/src/pages/__tests__/ChaosLab.test.tsx`
  - **Scope:** KPI cards, live SLA countdown badges, Warehouse ATP table with negative/low-stock highlights, 5 Chaos Lab trigger cards + Reset Sandbox button.
  - **Verify:** `make test-frontend && make typecheck-frontend`

- [x] **T5.3 — Triage Console, Dry-Run Diff Viewer & RCA Export Drawer**
  - **Model:** OpenCode (`DeepSeek V4`) -> Visual audit with **Nemotron 3.5 Super VL**
  - **Files:** `frontend/src/pages/TriageConsole.tsx`, `frontend/src/components/DryRunDiffViewer.tsx`, `frontend/src/components/LogViewer.tsx`, `frontend/src/components/RcaDrawer.tsx`, `frontend/src/components/__tests__/DryRunDiffViewer.test.tsx`
  - **Scope:** Split-pane console: 5-node progress stepper, filterable JSON log timeline, SQL diagnostic tables, Blast Radius card, cited SOP accordion, side-by-side Before/After Dry-Run diff table, disabled-until-dryrun **Approve & Apply** button, Copy/Download RCA Markdown drawer.
  - **Verify:** `make test-frontend` + screenshot audit via Nemotron 3.5 Super VL.

- [x] **T5.4 — DLQ Inspector, Runbooks Browser, Audit Log & Executive `README.md`**
  - **Model:** OpenCode (`DeepSeek V4`) -> Final visual & doc audit with **Nemotron 3.5 Super VL**
  - **Files:** `frontend/src/pages/DlqInspector.tsx`, `frontend/src/pages/Runbooks.tsx`, `frontend/src/pages/AuditLog.tsx`, `README.md`
  - **Scope:** JSON payload patch editor + Replay action for DLQ, live hybrid search UI for SOP runbooks, immutable Audit Log viewer, and portfolio-ready `README.md` with architecture diagram, setup steps, and 5-minute demo walkthrough.
  - **Verify:** `make check` + clean `docker compose up --build` end-to-end smoke test.
