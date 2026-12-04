# SupplyPatch — Master Engineering & AI Agent Constitution (`RULES.md`)

> **Canonical Source of Truth** for all AI coding agents and human developers building **SupplyPatch** (Supply Chain Incident & Log Triage Copilot + Replay Sandbox).
>
> **Active AI Tooling & Model Routing:**
> - **Primary:** OpenCode CLI with **DeepSeek V4** (fast implementation, SQL/Alembic, Pydantic, FastAPI, React, tests) and **Nemotron 3.5 Super VL** (visual UI screenshot audits, diagram verification, deep SQL/async root-cause debugging).
> - **Backup / Escalation:** OpenCode + Nemotron 3.5 Super VL (visual QA, deep SQL/async debugging) — fallback when OpenCode fails verification twice.

---

## 1. Non-Negotiable Engineering Invariants

Every agent, regardless of model or IDE, **MUST** enforce these invariants without exception:

1. **Docs-First Contract Fidelity:** Never invent table names, column names, API routes, error codes, Pydantic fields, or env vars. Always read `docs/SCHEMA.md`, `docs/ARCHITECTURE.md`, and `docs/PRD.md` before writing code.
2. **Schema-Locked AI Outputs:** Every LLM call MUST return JSON validated via **Pydantic v2** (`model_validate_json`, `extra="forbid"`). Raw LLM text must NEVER trigger SQL execution, state mutation, or UI patch buttons.
3. **Three-Layer SQL Safety (Zero Exceptions):**
   - **Layer 1 (DB Permission):** All diagnostic queries execute strictly on `readonly_engine` (`supplypatch_readonly` PostgreSQL role with `default_transaction_read_only = on` and `3000ms` `statement_timeout`).
   - **Layer 2 (AST Validation):** Every diagnostic SQL string passes `sqlglot` AST inspection (`backend/app/safety/sql_guard.py`) rejecting non-`SELECT`, stacked queries (`;`), locking clauses (`FOR UPDATE`), forbidden PG functions (`pg_sleep`, `pg_terminate_backend`, etc.), and queries without `LIMIT <= 100`.
   - **Layer 3 (Transactional Dry-Run + Human Approval):** LLM NEVER generates raw `UPDATE`/`DELETE` SQL. It selects a typed `action_type` enum. Backend compiles parameterized SQL, previews exact `BEFORE`/`AFTER` rows inside a rolled-back `SAVEPOINT`, issues a 10-minute HMAC-SHA256 `approval_token`, and commits ONLY after explicit human confirmation.
4. **No Silent Mocks or Fake Passing Tests:** Never hardcode dummy data in production routes to pass tests. Offline/CI tests MUST explicitly use `LLM_PROVIDER=mock` and `EMBEDDING_PROVIDER=mock` via dependency injection.
5. **Strict Typing Everywhere:**
   - Python 3.12+: full type annotations, `from __future__ import annotations`, Ruff clean, Mypy clean.
   - TypeScript: `strict: true`, `noUncheckedIndexedAccess: true`, zero `any`, zero `@ts-ignore`, zero `@ts-expect-error`.
6. **Structured JSON Logging Only:** Zero bare `print()` in `backend/app/` (enforced by Ruff `T20`). Always use `structlog` with bound `correlation_id`, `incident_id`, `service`, and `event`.
7. **One-Way Architecture Dependency Flow:**
   `api -> services / copilot -> models / safety -> core`
   NEVER import `app.api` inside `app.services`, `app.copilot`, or `app.models`.
8. **Chaos Kill Switch:** `/api/v1/chaos/*` routes MUST NOT mount unless `ENABLE_CHAOS_LAB=true` (defaults to `false` in `Settings`).
9. **Atomic Verification Gate:** Work on **ONE task ID** from `docs/IMPLEMENTATION_PLAN.md` per turn. After edits, run the task's verification command (or `make check`). Never bypass errors with `--no-verify`, `# type: ignore`, or skipped assertions.

---

## 2. Senior Edge-Case Checklist (Verify Before Marking Any Task Done)

Before finishing any implementation, actively check these failure modes:

- **Concurrency & Deadlocks:** Lock multiple inventory rows in deterministic `(warehouse_id, sku_id)` order. Chaos `INC-01` lock holders MUST auto-release after `120s` TTL so a forgotten click never wedges PostgreSQL.
- **Transactional Atomicity:** Order allocation + `inventory_ledger` insert MUST share one transaction. Dry-run MUST roll back completely even if an exception occurs mid-handler (`try/finally` rollback).
- **Idempotency & Replay Safety:** `POST /api/v1/integrations/orders` and `POST /api/v1/dlq/{id}/replay` MUST handle duplicate `external_order_ref` / double-clicks cleanly (`409 Conflict`, never duplicate rows). `/apply-patch` MUST reject already-resolved incidents and expired/tampered HMAC tokens.
- **Timezone Consistency:** All datetimes in Python MUST be timezone-aware UTC (`datetime.now(UTC)`), stored as PostgreSQL `TIMESTAMPTZ`. Never mix naive and aware datetimes.
- **SQL & Parameter Safety:** Zero f-string SQL interpolation (`f"SELECT ... {x}"`). Use bound parameters (`:param`) or SQLAlchemy 2.0 typed expressions.
- **LLM & Retrieval Edge Cases:** Handle malformed JSON from LLM (1 automatic retry with Pydantic error trace; if still invalid, degrade cleanly to `MANUAL_ESCALATION_ONLY`). Handle zero runbook hits gracefully without division-by-zero in hybrid score normalization.
- **Frontend Resilience:** Disable **Approve & Apply Patch** until Dry-Run returns a valid `approval_token`; invalidate token in UI state if incident updates; prevent double-submit via TanStack Query `isPending`.

---

## 3. Multi-Model Routing & Handoff Protocol

| Tool & Model | Primary Responsibility | Guardrails |
|---|---|---|
| **OpenCode + DeepSeek V4** | All implementation: scaffolding, SQLAlchemy models, Alembic migrations, Pydantic schemas, FastAPI routers, seed scripts, unit/integration tests, React/Tailwind pages, security AST guard, async lock manager, 5-node LangGraph graph, transactional SAVEPOINT dry-run engine. | Feed **1 task ID** + exact target files. Require running `ruff`, `mypy`, `pytest` or `tsc` immediately. |
| **OpenCode + Nemotron 3.5 Super VL** | Visual QA from browser screenshots (dark-mode contrast, table overflow, diff readability), ER/architecture review, deep debugging of stubborn SQL plans (`EXPLAIN ANALYZE`) or async bugs. | Provide screenshots, exact stderr tracebacks, or query plans. Do not waste on trivial CRUD boilerplate. |

### Clean Handoff Checklist (OpenCode <-> OpenCode + Nemotron VL)
1. Run `git status` and `git diff --stat` (no half-edited scratch files).
2. Capture exact failing command + stderr if escalating to Nemotron 3.5 Super VL for visual/deep debugging.
3. Paste: **Task ID**, **exact error**, and **relevant doc section** (`docs/SCHEMA.md` / `docs/ARCHITECTURE.md`).
4. Only tick `[x]` in `docs/IMPLEMENTATION_PLAN.md` once verification commands exit `0`.

---

## 4. Forbidden Patterns & Shell Safety

- NEVER edit an already-applied Alembic migration; create a new revision.
- NEVER commit `.env`, API keys, or local DB dumps.
- NEVER run `rm -rf`, `docker volume rm`, `DROP DATABASE`, or `git reset --hard` without explicit human confirmation.
- Commit format: `feat(scope): ...`, `fix(scope): ...`, `test(scope): ...`, `docs(scope): ...`.
