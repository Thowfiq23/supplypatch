# Product Requirements Document (PRD) — SupplyPatch

**Product Name:** SupplyPatch — Supply Chain Incident & Log Triage Copilot + Replay Sandbox  
**Version:** 1.0  
**Domain:** Enterprise SaaS Application Support (WMS / OMS / Supply Chain Execution)  
**Target Role Alignment:** Associate Support Engineer (L1/L2 Production Troubleshooting, SQL Diagnostics, EDI/API Debugging, SLA Management, RCA Communication).

---

## 1. Problem Statement

Enterprise supply chain execution suites (Warehouse Management Systems, Order Management Systems, Fulfillment Control Towers) process continuous streams of concurrent inventory allocations, partner ERP/EDI payloads, and batch dispatch jobs. When production glitches occur, Support Engineers hit four recurring pain points:

1. **Scattered Evidence:** Symptoms span structured JSON application logs, PostgreSQL lock views (`pg_stat_activity`/`pg_locks`), Dead-Letter Queues (DLQs), and order/inventory tables.
2. **High Blast-Radius Risk:** Running untested `UPDATE` statements against live inventory tables risks corrupting Available-to-Promise (ATP) quantities or creating duplicate shipments.
3. **Runbook Friction:** Standard Operating Procedures (SOPs) are buried in wikis; hunting for the right diagnostic SQL burns critical P1 SLA minutes.
4. **Slow Escalation & Customer Updates:** Writing factual Root Cause Analyses (RCAs) separating *root cause*, *contributing factors*, *blast radius*, and *preventive actions* takes manual synthesis under pressure.

**SupplyPatch** provides a complete local-first support engineering workbench: it **injects realistic supply chain incidents**, **runs isolated read-only SQL & log diagnostics**, **retrieves exact SOP runbooks via hybrid RAG**, **previews exact database diffs via transactional dry-runs**, and **exports audit-ready RCA reports**.

---

## 2. Target Users & Core Journeys

### Persona A — Associate Support Engineer (Operator)
1. Monitors active incidents ranked by **SLA urgency** (P1 = 30m, P2 = 2h, P3 = 8h).
2. Opens an incident and clicks **Run Triage Copilot**.
3. Reviews correlated JSON logs, read-only SQL diagnostic proof, Blast Radius metrics, and cited SOP steps.
4. Clicks **Preview Dry-Run** to inspect exact `BEFORE` vs `AFTER` database snapshots without mutating live data.
5. Clicks **Approve & Apply Patch**, verifies the incident transitions to `RESOLVED`, and downloads the **RCA Markdown**.

### Persona B — Support Manager / Technical Reviewer (Demo Evaluator)
1. Opens the **Chaos Lab** and triggers any of the 5 failure scenarios live.
2. Verifies 3-layer SQL guardrails block arbitrary writes and require human approval.
3. Inspects the immutable **Patch Audit Log** showing before/after snapshots, operator notes, and rollback strategies.

---

## 3. Core Failure Scenarios (Chaos Lab Specification)

SupplyPatch MUST support **5 deterministic, repeatable failure scenarios**:

| Scenario ID | Incident Title | Severity / SLA | Fault Injection Mechanism | Observable Logs & DB Symptoms | Verified Remediation Action |
|---|---|---|---|---|---|
| **`INC-01`** | **Inventory Allocation Lock Contention** | **P1 (30m)** | Opens a managed background DB session holding `SELECT ... FOR UPDATE` on `(WH-CHN-01, SKU-1001)` (auto-expires at 120s TTL), then triggers concurrent order allocations hitting `lock_timeout` and leaving orders stuck in `ALLOCATING`. | `DB_LOCK_TIMEOUT` JSON logs; `pg_stat_activity` + `pg_locks` show blocking PID; orders stuck in `ALLOCATING`. | `RELEASE_STALE_LOCK_AND_REQUEUE`: Safely release/rollback blocking session, re-allocate stuck orders idempotently. |
| **`INC-02`** | **Orphaned Allocation & Negative ATP Drift** | **P1 (30m)** | Simulates mid-transaction crash during cancellation: order moves to `CANCELLED`, but `inventory.allocated_qty` is NOT decremented, causing `available_to_promise = on_hand_qty - allocated_qty < 0`. | `ATP_INVARIANT_BREACH` log; `inventory.allocated_qty != SUM(active order_items.allocated_qty)`; downstream pick wave blocked. | `RECONCILE_ALLOCATED_INVENTORY`: Recompute `allocated_qty` from active `ALLOCATING`/`ALLOCATED` order items + append `PATCH_RECONCILE` ledger entry. |
| **`INC-03`** | **Malformed Partner EDI Payload (DLQ)** | **P2 (2h)** | Submits broken external ERP JSON payloads (`quantity: "five"`, invalid `sku_code: "SKU-9999"`, missing `ship_to_city`, or duplicate `external_order_ref`). | `EDI_SCHEMA_VALIDATION_FAILED` log; persisted in `integration_dlq` (`status='FAILED'`) with Pydantic error array. | `PATCH_AND_REPLAY_DLQ`: Inspect payload diff in DLQ Inspector, patch invalid fields, run **Idempotent Replay** into `orders`. |
| **`INC-04`** | **Slow Batch Query & Statement Timeout** | **P2 (2h)** | Triggers an unindexed wildcard scan / simulated slow batch job exceeding `DB_DIAGNOSTIC_STATEMENT_TIMEOUT_MS` (`3000ms`), stalling the batch dispatch monitor. | `QUERY_TIMEOUT_EXCEEDED` log; elevated p95 latency; `EXPLAIN` output flags `Seq Scan` over logs/ledger. | `CLEAR_STALLED_BATCH_AND_INDEX_ADVICE`: Mark stalled batch job clean/requeued and surface exact composite index + keyset pagination recommendation. |
| **`INC-05`** | **Primary Warehouse Stockout & SLA Risk** | **P2 (2h)** | Drops `WH-CHN-01` `on_hand_qty` below `safety_stock` as an `EXPEDITED` Chennai order arrives with `< 45m` SLA remaining. | `STOCKOUT_ALLOCATION_FAILED` log; order transitions to `BACKORDERED`; SLA breach warning active. | `REROUTE_ORDER_WAREHOUSE`: Query multi-echelon ATP across `WH-BLR-01` and `WH-MUM-01`, reroute `assigned_warehouse_id` to highest-ATP active hub, and allocate stock. |

---

## 4. Functional Requirements

### A. WMS / OMS Simulator
- **FR-01 Inventory & Immutable Ledger:** Track 3 warehouses (`WH-CHN-01`, `WH-BLR-01`, `WH-MUM-01`), 10 SKUs, `on_hand_qty`, `allocated_qty`, computed `available_to_promise`, `safety_stock`, and `reorder_point`. Every operational stock mutation writes an immutable `inventory_ledger` record in the same transaction.
- **FR-02 Strict Order State Machine:** Enforce legal transitions:
  - `CREATED -> ALLOCATING | CANCELLED`
  - `ALLOCATING -> ALLOCATED | BACKORDERED | FAILED | CANCELLED`
  - `BACKORDERED -> ALLOCATING | CANCELLED`
  - `ALLOCATED -> SHIPPED | CANCELLED`
  - `FAILED -> ALLOCATING | CANCELLED`
  - Terminal states: `SHIPPED`, `CANCELLED` (reject further mutations with `409 Conflict`).
- **FR-03 Idempotent Partner EDI Ingestion + DLQ:** `POST /api/v1/integrations/orders` validates incoming payloads; invalid payloads return `422` with DLQ ticket ID, persist to `integration_dlq`, and raise an incident. Duplicate `external_order_ref` returns `409 Conflict` without creating duplicate orders.
- **FR-04 Dual-Sink Correlated Telemetry:** Every failure emits structured JSON to stdout via `structlog` AND inserts a correlated row into `incident_logs` linked to `incident_id` and `correlation_id`.

### B. Chaos Lab
- **FR-05 Deterministic Injection:** `POST /api/v1/chaos/trigger/{scenario_id}` triggers `INC-01`..`INC-05` cleanly (only mounted when `ENABLE_CHAOS_LAB=true`).
- **FR-06 One-Click Reset:** `POST /api/v1/chaos/reset` releases active simulated locks, clears chaos incidents/DLQ/triage runs, and restores baseline seed inventory.

### C. Triage Copilot & Safe-Patch Engine
- **FR-07 5-Node LangGraph Triage Pipeline:** `POST /api/v1/incidents/{id}/triage` runs Context Collection -> Read-Only SQL Diagnostics + Blast Radius -> Hybrid SOP Retrieval -> Schema-Locked LLM Planning -> Deterministic Safety Critic.
- **FR-08 Transactional Dry-Run Preview:** `POST /api/v1/incidents/{id}/dry-run` runs the proposed remediation inside a `SAVEPOINT`, captures `before_snapshot` and `after_snapshot`, rolls back completely, and returns a signed `approval_token` (10m TTL).
- **FR-09 Human-Approved Patch Apply:** `POST /api/v1/incidents/{id}/apply-patch` verifies HMAC signature/TTL/incident match, applies patch atomically, writes `patch_audit_log`, and marks the incident `RESOLVED`.
- **FR-10 DLQ Edit & Replay:** `POST /api/v1/dlq/{id}/replay` validates edited JSON and replays once idempotently.
- **FR-11 Audit-Ready RCA Markdown Export:** `GET /api/v1/incidents/{id}/rca` exports formatted Markdown covering Summary, Timeline, Root Cause vs. Contributing Factors, Blast Radius, SQL Evidence, Cited SOP, Applied Patch Diff, and Follow-Up Actions.
- **FR-12 Runbook Knowledge Base Search:** `GET /api/v1/runbooks` and `GET /api/v1/runbooks/search?q=...` expose live hybrid FTS + `pgvector` SOP search.

---

## 5. Non-Functional Requirements

- **NFR-01 Offline Determinism:** Entire backend test suite runs offline with `LLM_PROVIDER=mock` and `EMBEDDING_PROVIDER=mock`.
- **NFR-02 Latency Budgets:** Core WMS APIs `< 150ms` p95; Read-only SQL diagnostics `< 500ms` p95 (hard DB cap `3000ms`); Full Triage `< 8s` p95.
- **NFR-03 Zero-Cost Local Run:** Runs via `docker compose up` using free-tier Groq + local `fastembed` (`BAAI/bge-small-en-v1.5`).
- **NFR-04 Auditability:** Every database mutation applied via SupplyPatch leaves an immutable trail in both `inventory_ledger` (if stock changed) and `patch_audit_log`.

---

## 6. UI Screens (Operations Control Tower)

1. **Control Tower (`/`):** KPI cards (Open P1/P2, SLA Breaching `< 30m`, Low-ATP SKUs, DLQ Backlog), SLA-sorted Incident Queue with live countdowns, Warehouse Inventory & ATP matrix.
2. **Triage Console (`/incidents/:id`):** Split-pane layout—Left: Correlated JSON log viewer, Read-Only SQL Diagnostic tables, Blast Radius badge; Right: 5-node LangGraph step trace, Root Cause vs. Contributing Factors, Cited SOP Viewer, **Dry-Run Diff Viewer** (`BEFORE` vs `AFTER`), **Approve & Apply Patch** button, and **Export RCA** drawer.
3. **Chaos Lab (`/chaos`):** 5 interactive scenario cards (`INC-01`–`INC-05`) with clear business explanations + **Reset Sandbox** control.
4. **DLQ Inspector (`/dlq`):** Failed partner payload queue, inline JSON editor with field-level error highlights, and **Validate & Replay** button.
5. **Runbooks (`/runbooks`) & Patch Audit Log (`/audit`):** Hybrid SOP search explorer + immutable history of applied patches.

---

## 7. Explicit Out-of-Scope (v1.0)

- Multi-tenant enterprise SSO/OAuth2 RBAC (single Support Operator workflow with HMAC approval tokens & audit logs is sufficient for v1.0).
- Live external Kafka/SAP/Oracle ERP connectors (simulated cleanly via PostgreSQL + REST DLQ).
- Fully autonomous self-healing without human approval (Human-in-the-Loop is an intentional safety invariant).
- Kubernetes/Helm manifests (`docker-compose.yml` is the canonical runtime).
