# Testing & Verification Strategy (`docs/TESTING_STRATEGY.md`)

SupplyPatch enforces a **4-layer verification pyramid** so **OpenCode (DeepSeek V4 + Nemotron 3.5 Super VL)** and **Antigravity (Groq (fallback account) 4 Hydrogen)** can validate every change fast, deterministically, and without burning LLM API quotas.

---

## 1. Layer 1 — Fast Offline Unit Tests (`backend/tests/unit/`)
- **Command:** `make test-unit` (`LLM_PROVIDER=mock EMBEDDING_PROVIDER=mock`, target `< 5s`).
- **Required Test Suites:**
  1. `test_sql_guard.py`:
     - Accepts valid `SELECT` with joins, CTEs, bound params, and `LIMIT 20`.
     - Rejects `DROP`, `DELETE`, `UPDATE`, `INSERT`, `TRUNCATE`, `ALTER`, `SELECT ... FOR UPDATE`, writable CTE `WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d`, stacked `SELECT 1; DROP TABLE orders;`, `pg_sleep(5)`, `LIMIT 500`, and missing `LIMIT`.
  2. `test_redactor.py`:
     - Masks `gsk_...`, `AIza...`, `postgresql+asyncpg://user:pass@host/db`, emails, and 10-digit phone numbers recursively inside nested JSON dicts/lists.
  3. `test_approval_token.py`:
     - Round-trips valid token; rejects expired TTL, modified `incident_id`, modified `target_ids`, wrong secret, and malformed base64.
  4. `test_schemas.py`:
     - Confirms `TriagePlanOutput` rejects extra hallucinated keys (`extra="forbid"`), invalid `action_type`, empty `cited_runbook_codes`, and `confidence_score > 1.0`.
  5. `test_order_state.py`:
     - Tests every legal & illegal state transition (e.g., `SHIPPED -> CANCELLED` must raise `InvalidStateTransitionError`), ATP arithmetic, and reorder-point triggers.
  6. `test_triage_graph_mock.py` *(LangGraph Eval)*:
     - Runs all 5 nodes end-to-end with `LLM_PROVIDER=mock` for `INC-01`..`INC-05` fixtures.
     - Injects a hallucinated SOP citation (`SOP-FAKE-999`) -> asserts Node 5 Critic outputs `BLOCKED_UNSAFE`.
     - Injects invalid JSON on first LLM response -> asserts 1 automatic retry succeeds; injects invalid JSON twice -> asserts graceful fallback to `MANUAL_ESCALATION_ONLY`.

---

## 2. Layer 2 — Real PostgreSQL Integration Tests (`backend/tests/integration/`)
- **Command:** `make test-int` (runs against `make up-db` PostgreSQL 16 + `pgvector`).
- **Required Test Suites:**
  1. `test_db_roles.py`: Directly attempts `UPDATE warehouses SET is_active = false` on `readonly_engine` (bypassing `sqlglot`) and asserts PostgreSQL raises a read-only/permission error.
  2. `test_dry_run_rollback.py`: Triggers `INC-02` (negative ATP) -> calls `POST /api/v1/incidents/{id}/dry-run` -> asserts `after_snapshot` shows reconciled ATP -> queries PostgreSQL directly afterward and asserts **zero rows were modified**.
  3. `test_apply_patch.py`: Runs `/dry-run` then `/apply-patch` -> asserts inventory reconciled, `inventory_ledger` recorded `PATCH_RECONCILE`, `patch_audit_log` recorded before/after JSON, and incident became `RESOLVED`. Re-calling `/apply-patch` returns `409 Conflict`.
  4. `test_dlq_replay.py`: Posts malformed EDI (`quantity: "five"`) -> asserts `422` + `integration_dlq` row + `INC-03` incident -> calls `/dlq/{id}/replay` with patched JSON (`quantity: 5`) -> asserts order created -> calls replay again -> asserts `409 Conflict` and still exactly 1 order.
  5. `test_runbook_search.py`: Indexes all 5 SOPs and asserts each scenario's symptom query ranks its target SOP at **Rank #1**.
  6. `test_chaos_locks.py`: Triggers `INC-01` -> confirms blocking lock visible in diagnostic query -> applies `RELEASE_STALE_LOCK_AND_REQUEUE` (or `/chaos/reset`) -> asserts zero lingering locks in `pg_locks`.
  7. `test_chaos_toggle.py`: Instantiates FastAPI app with `ENABLE_CHAOS_LAB=false` and asserts `POST /api/v1/chaos/trigger/INC-01` returns `404`.

---

## 3. Layer 3 — Frontend Component Tests (`frontend/src/**/*.test.tsx`)
- **Command:** `make test-frontend` (Vitest + React Testing Library + JSDOM).
- **Required Test Suites:**
  - `IncidentQueue.test.tsx`: Verifies SLA urgency ordering and P1/P2 badge rendering.
  - `DryRunDiffViewer.test.tsx`: Verifies **Approve & Apply Patch** button is strictly disabled until Dry-Run returns an `approval_token`, and renders changed fields clearly.
  - `ChaosLab.test.tsx`: Verifies all 5 scenarios render and loading/error states work cleanly.

---

## 4. Layer 4 — Visual QA (Nemotron 3.5 Super VL) & Live Demo Gate
Before calling v1.0 done:
1. Run `docker compose up --build` and capture screenshots of Control Tower, Chaos Lab, Triage Console (with Dry-Run Diff open), and DLQ Inspector.
2. Feed screenshots to **OpenCode + Nemotron 3.5 Super VL** to catch text clipping, dark-theme contrast bugs, responsive table overflow, or confusing status badges.
3. Run the **5-Minute End-to-End Demo Flow**:
   - `Reset Sandbox` -> Trigger `INC-02` -> `Run Triage` -> Verify SQL proof + `SOP-INV-002` -> `Preview Dry-Run` -> `Approve & Apply Patch` -> Export RCA Markdown.
   - Trigger `INC-03` -> Open `DLQ Inspector` -> Fix `"five"` -> `5` -> `Replay` -> Verify order lands cleanly in Control Tower.

---

## 5. Definition of Done (Every Atomic Task)
A task in `docs/IMPLEMENTATION_PLAN.md` is complete ONLY when:
1. `make lint` and `make typecheck` exit `0`.
2. Task-specific unit/integration tests pass with zero warnings/skips.
3. Edge cases from `RULES.md §2` are explicitly covered.
