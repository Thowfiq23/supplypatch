# System Architecture â€” SupplyPatch (`docs/ARCHITECTURE.md`)

**Architecture Pattern:** Modular Monolith Backend (FastAPI + LangGraph) + SPA Operations Control Tower (React 19 + TypeScript + TanStack Query) + Dual-Role PostgreSQL 16 (`pgvector` + FTS).

---

## 1. System Topology

```text
â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”
â”‚                 React 19 + TypeScript + Tailwind Control Tower               â”‚
â”‚  [Control Tower]  [Chaos Lab]  [Triage Console & Diff]  [DLQ]  [Runbooks]    â”‚
â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¬â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜
                                   â”‚ JSON REST (/api/v1/*) + X-Correlation-ID
â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â–¼â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”
â”‚                         FastAPI Application (Python 3.12)                    â”‚
â”‚  Middleware: CorrelationIdMiddleware + ErrorEnvelopeHandler + RateLimiter    â”‚
â”‚                                                                              â”‚
â”‚  â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”  â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”  â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”  â”‚
â”‚  â”‚  WMS/OMS Simulator  â”‚  â”‚   Chaos Fault Lab    â”‚  â”‚   Triage Copilot    â”‚  â”‚
â”‚  â”‚  - Orders & Ledger  â”‚  â”‚ (ENABLE_CHAOS_LAB)   â”‚  â”‚ (5-Node LangGraph)  â”‚  â”‚
â”‚  â”‚  - EDI Ingest + DLQ â”‚  â”‚ - INC-01..INC-05     â”‚  â”‚ - Hybrid RAG + LLM  â”‚  â”‚
â”‚  â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¬â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜  â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¬â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜  â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¬â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜  â”‚
â”‚             â”‚                        â”‚                         â–¼             â”‚
â”‚             â”‚   structlog JSON â”€â”€â”€â”€â”€â”€â”¼â”€â”€â”€â”€â–¶ incident_logs â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â” â”‚
â”‚             â”‚                        â”‚                    â”‚ Safety Gateway â”‚ â”‚
â”‚             â”‚                        â”‚                    â”‚ - sqlglot AST  â”‚ â”‚
â”‚             â”‚                        â”‚                    â”‚ - PII Redactor â”‚ â”‚
â”‚             â”‚                        â”‚                    â”‚ - Savepoint    â”‚ â”‚
â”‚             â”‚                        â”‚                    â”‚ - HMAC Token   â”‚ â”‚
â”‚             â”‚                        â”‚                    â””â”€â”€â”€â”€â”€â”€â”€â”€â”¬â”€â”€â”€â”€â”€â”€â”€â”˜ â”‚
â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¼â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¼â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”¼â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜
              â”‚                        â”‚                             â”‚
     [supplypatch_app pool]   [supplypatch_app pool]     [supplypatch_readonly]
     (R/W + Audit Commits)    (Chaos + Lock Registry)    (READ-ONLY, 3s timeout)
              â”‚                        â”‚                             â”‚
              â–¼                        â–¼                             â–¼
â”Œâ”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”
â”‚                     PostgreSQL 16 + pgvector + pgcrypto                      â”‚
â”‚  WMS/OMS:   warehouses, skus, inventory, inventory_ledger, orders,           â”‚
â”‚             order_items, integration_dlq                                     â”‚
â”‚  Support:   incidents, incident_logs, triage_runs, patch_audit_log           â”‚
â”‚  Knowledge: sop_runbooks (GIN tsvector + HNSW vector(384))                   â”‚
â””â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”˜
              â”‚
              â–¼ (via LLMClient interface)
   [Groq Llama 3.3 70B (Account 1)]  |  [Groq Llama 3.3 70B (Account 2 — Fallback)]  |  [Deterministic Mock Engine]
```

---

## 2. Five-Node LangGraph Triage Pipeline (`backend/app/copilot/`)

Every triage run executes an explicit, inspectable **LangGraph `StateGraph`** (`TriageGraphState`):

1. **`collect_context` (Deterministic):**
* Loads `incidents` row, computes `sla_remaining_seconds`, fetches latest 25 correlated `incident_logs`.
* Passes all log messages and `context_json` through `redactor.redact_payload()` so zero secrets/PII ever reach an LLM.


2. **`run_readonly_diagnostics` (Deterministic + Read-Only DB):**
* Selects whitelisted diagnostic SQL templates based on `incident.error_code` / `scenario_code` (always includes baseline stuck-orders + ATP-drift checks as fallback).
* Validates every query via `sql_guard.validate_select(sql)` BEFORE opening a session on `readonly_engine`.
* Executes with `3000ms` timeout and calculates a typed `BlastRadius` object (affected orders, warehouses, SKUs, impacted units, `sla_breach_imminent`).


3. **`retrieve_runbooks` (Deterministic Hybrid RAG):**
* Combines `incident.title`, `incident.error_code`, and top log `event` names into a search query.
* Runs hybrid PostgreSQL retrieval over `sop_runbooks`:
* Keyword score: `ts_rank_cd(search_vector, plainto_tsquery('english', :q))` (normalized safely; `0.0` if max is `0`).
* Semantic score: `1 - (embedding <=> :query_embedding)` (cosine similarity via `fastembed` 384-dim vector).
* Exact error-code boost: `+0.20` if `:error_code = ANY(error_codes)`.
* Combined score = `0.45 * fts_norm + 0.45 * vec_score + exact_boost`.


* Returns Top-3 runbooks with `runbook_code`, `title`, `score`, and `content_markdown`.


4. **`synthesize_triage_plan` (Schema-Locked LLM Call):**
* Wraps logs/evidence inside `<untrusted_evidence>...</untrusted_evidence>` XML tags to mitigate prompt injection.
* Instructs LLM to output ONLY valid JSON matching `TriagePlanOutput.model_json_schema()`.
* Validates with `TriagePlanOutput.model_validate_json(raw)`. On `ValidationError`, retries **once** appending the exact Pydantic error message. If retry also fails, falls back safely to `action_type="MANUAL_ESCALATION_ONLY"` with `confidence_score=0.0` instead of crashing.


5. **`safety_critic_gate` (100% Deterministic Python Guardrail):**
* Verifies `remediation.action_type` is in the strict allowlist and compatible with the incident context.
* Verifies every `cited_runbook_codes` entry actually exists in the retrieved SOPs (catches hallucinated SOP citations!).
* Verifies `remediation.target_ids` are non-empty valid UUIDs/codes present in diagnostic evidence.
* Outputs `critic_status = "APPROVED_FOR_DRYRUN"` or `"BLOCKED_UNSAFE"` + human-readable `critic_notes`.
* Persists full execution trace to `triage_runs` and updates `incidents.status = 'PATCH_READY'` (if approved).



---

## 3. Canonical Pydantic v2 Contracts (`backend/app/schemas/triage.py`)

```python
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


ActionType = Literal[
    "RELEASE_STALE_LOCK_AND_REQUEUE",
    "RECONCILE_ALLOCATED_INVENTORY",
    "PATCH_AND_REPLAY_DLQ",
    "REROUTE_ORDER_WAREHOUSE",
    "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
    "MANUAL_ESCALATION_ONLY",
]


class BlastRadius(BaseModel):
    model_config = ConfigDict(extra="forbid")

    affected_order_ids: list[str] = Field(default_factory=list)
    affected_warehouses: list[str] = Field(default_factory=list)
    affected_skus: list[str] = Field(default_factory=list)
    impacted_units: int = Field(default=0, ge=0)
    sla_breach_imminent: bool = False


class ProposedRemediation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_type: ActionType
    target_ids: list[str] = Field(min_length=1)
    parameters: dict[str, str | int | float | bool] = Field(default_factory=dict)
    explanation: str = Field(min_length=10)
    rollback_strategy: str = Field(min_length=10)


class TriagePlanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_cause: str = Field(min_length=15)
    contributing_factors: list[str] = Field(default_factory=list)
    cited_runbook_codes: list[str] = Field(min_length=1)
    confidence_score: float = Field(ge=0.0, le=1.0)
    remediation: ProposedRemediation
    customer_rca_markdown: str = Field(min_length=30)
```

---

## 4. Transactional Savepoint Dry-Run & Patch Commit Protocol

```text
1. POST /api/v1/incidents/{id}/dry-run
   â”œâ”€â”€ Load latest APPROVED_FOR_DRYRUN triage_run for incident
   â”œâ”€â”€ Verify incident.status != 'RESOLVED' (else 409)
   â”œâ”€â”€ Open transaction on `app_engine` (`async with session.begin()`)
   â”‚    â”œâ”€â”€ Capture BEFORE snapshot of target rows (JSON-serializable dict)
   â”‚    â”œâ”€â”€ Begin nested SAVEPOINT (`async with session.begin_nested() as sp`)
   â”‚    â”‚    â”œâ”€â”€ Run typed remediation handler in dry_run=True mode
   â”‚    â”‚    â”œâ”€â”€ Capture AFTER snapshot + rows_affected + sql_summary
   â”‚    â”‚    â””â”€â”€ Explicitly call `await sp.rollback()`
   â”‚    â””â”€â”€ Explicitly rollback outer transaction (ZERO committed changes)
   â”œâ”€â”€ Generate HMAC-SHA256 `approval_token` binding:
   â”‚      (incident_id, triage_run_id, action_type, sha256(target_ids + params), exp)
   â””â”€â”€ Return DryRunResponse { before_snapshot, after_snapshot, rows_affected,
                               sql_summary, approval_token, expires_at }

2. POST /api/v1/incidents/{id}/apply-patch { approval_token, operator_note }
   â”œâ”€â”€ Verify HMAC signature, expiration, incident_id, and payload hash (403 on failure)
   â”œâ”€â”€ Open atomic transaction on `app_engine`
   â”‚    â”œâ”€â”€ Lock incident row (`SELECT ... FOR UPDATE`), confirm status != 'RESOLVED' (else 409)
   â”‚    â”œâ”€â”€ Capture fresh BEFORE snapshot
   â”‚    â”œâ”€â”€ Execute typed remediation handler in dry_run=False mode
   â”‚    â”œâ”€â”€ Capture AFTER snapshot
   â”‚    â”œâ”€â”€ Insert immutable `patch_audit_log` row
   â”‚    â”œâ”€â”€ Update `incidents.status = 'RESOLVED'`, `resolved_at = NOW()`
   â”‚    â””â”€â”€ COMMIT
   â””â”€â”€ Return PatchApplyResponse { audit_id, status: "RESOLVED", after_snapshot }
```

*(Note for `INC-01` lock release: during `dry_run=True`, the handler inspects the active lock registry and reports the blocking PID and orders to re-queue WITHOUT terminating the lock; during `dry_run=False`, it terminates/rolls back the registered lock holder first, then re-allocates stuck orders atomically.)*

---

## 5. REST API Contract (`/api/v1`)

| Domain | Method & Path | Response / Behavior |
| --- | --- | --- |
| **Health** | `GET /api/v1/health` | Verifies API, `app_engine`, `readonly_engine`, and `llm_provider` config |
| **Dashboard** | `GET /api/v1/dashboard/summary` | Open P1/P2/P3 counts, SLA `<30m` count, low-ATP count, DLQ failed count |
| **WMS/OMS** | `GET /api/v1/warehouses`, `GET /api/v1/inventory`, `GET /api/v1/orders` | Live operational tables with computed `available_to_promise` |
| **WMS/OMS** | `POST /api/v1/orders` | Create + allocate an order cleanly using deterministic row locking |
| **Integrations** | `POST /api/v1/integrations/orders` | External partner ingestion (`Idempotency-Key`); invalid payloads route to DLQ + raise `INC-03` |
| **DLQ** | `GET /api/v1/dlq`, `POST /api/v1/dlq/{id}/replay` | List DLQ entries; validate patched JSON & replay once idempotently |
| **Chaos Lab** | `POST /api/v1/chaos/trigger/{scenario_id}` | Inject `INC-01`..`INC-05` (`404` when `ENABLE_CHAOS_LAB=false`) |
| **Chaos Lab** | `POST /api/v1/chaos/reset` | Release simulated locks, restore seed inventory, clear chaos state |
| **Incidents** | `GET /api/v1/incidents`, `GET /api/v1/incidents/{id}` | List SLA-ordered incidents; detail view with logs & latest triage run |
| **Copilot** | `POST /api/v1/incidents/{id}/triage` | Execute 5-node LangGraph workflow; returns persisted `TriageRun` |
| **Safe Patch** | `POST /api/v1/incidents/{id}/dry-run` | Transactional `SAVEPOINT` diff preview + signed `approval_token` |
| **Safe Patch** | `POST /api/v1/incidents/{id}/apply-patch` | Verify token, apply patch atomically, log audit record, resolve incident |
| **RCA** | `GET /api/v1/incidents/{id}/rca` | Download/view audit-ready Markdown RCA report |
| **Runbooks** | `GET /api/v1/runbooks`, `GET /api/v1/runbooks/search?q=...` | Browse all SOPs & test hybrid FTS + `pgvector` search |
| **Audit** | `GET /api/v1/audit-logs` | Immutable chronological list of all applied patches |

### Standardized Error Envelope (All 4xx / 5xx Responses)

```json
{
  "error_code": "SQL_GUARD_VIOLATION",
  "message": "Diagnostic query rejected: non-SELECT statement detected.",
  "details": {},
  "correlation_id": "req_01JXYZ..."
}
```

