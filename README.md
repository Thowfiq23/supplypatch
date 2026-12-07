# SupplyPatch

**A supply-chain incident triage copilot and replay sandbox — from noisy partner payload to an audited, human-approved fix.**

SupplyPatch simulates the operational reality of a warehouse management system: orders get stuck, inventory drifts, partner EDI payloads arrive malformed, and support engineers have minutes — not hours — to find the root cause. It turns that pressure into a guided, inspectable workflow:

1. **Inject** a deterministic failure in the Chaos Lab.
2. **Triage** it with a five-node LangGraph copilot that gathers evidence, runs read-only SQL, retrieves SOPs, and proposes a typed remediation.
3. **Preview** the exact database diff inside a rolled-back `SAVEPOINT`.
4. **Approve and apply** with a signed, expiring token — then download the RCA.
5. **Audit** every mutation and replay malformed partner payloads once, idempotently.

The stack is deliberately **$0 to run**: Groq's free tier is the only runtime LLM, embeddings run locally with `fastembed`, and PostgreSQL provides both full-text and vector search.

---

## Why this project exists

Most “AI for ops” demos stop at a chat response. SupplyPatch is built around the harder questions:

- Can the model’s output be **schema-locked** and prevented from executing arbitrary SQL?
- Can an operator see **exactly what will change** before anything is committed?
- Can a repeated click or duplicate partner reference **never create a duplicate order**?
- Can every action leave an **immutable audit trail** with a rollback strategy?
- Can the whole system run on a **free tier** without sending SOPs to a paid embedding API?

The result is a control tower that treats the LLM as an untrusted planner and keeps every mutation behind deterministic Python guardrails.

---

## What you can do

| Surface | What it demonstrates |
| --- | --- |
| **Control Tower** (`/`) | Live KPI pressure, SLA-ordered incident queue, warehouse ATP matrix with negative-stock highlighting. |
| **Chaos Lab** (`/chaos`) | Five repeatable incidents: lock contention, negative ATP drift, malformed EDI, slow-query timeout, and stockout/SLA risk. One-click reset. |
| **Triage Console** (`/incidents/:id`) | Five-node progress stepper, correlated JSON logs, read-only SQL evidence, blast radius, cited SOPs, schema-locked plan, safety-critic verdict. |
| **Dry-Run & Apply** | Side-by-side before/after diff from a rolled-back transaction, 10-minute HMAC approval token, guarded apply, RCA Markdown export. |
| **DLQ Inspector** (`/dlq`) | Inspect partner validation errors, edit the JSON payload in place, and replay it atomically into the order pipeline. |
| **Runbooks** (`/runbooks`) | Browse the SOP knowledge base and run live hybrid search (PostgreSQL FTS + local 384-dim embeddings + error-code boost). |
| **Patch Audit** (`/audit`) | Append-only ledger of applied patches with before/after snapshots, operator notes, and rollback strategy. |

---

## Architecture

```mermaid
flowchart LR
    UI["React 19 + TypeScript<br/>Operations Control Tower"]

    API["FastAPI /api/v1<br/>correlation IDs · error envelopes · rate limits"]

    subgraph Copilot["Triage Copilot (LangGraph)"]
        CTX["1. Collect context<br/>redact PII"]
        DIAG["2. Read-only diagnostics<br/>SQL guard + blast radius"]
        RAG["3. Hybrid SOP retrieval<br/>FTS + pgvector"]
        PLAN["4. Schema-locked plan<br/>Groq Llama 3.3 70B"]
        CRITIC["5. Safety critic<br/>deterministic allowlist"]
        CTX --> DIAG --> RAG --> PLAN --> CRITIC
    end

    subgraph Safety["Mutation safety"]
        DRY["SAVEPOINT dry-run<br/>guaranteed rollback"]
        TOKEN["HMAC approval token<br/>10 min · payload-bound"]
        APPLY["Atomic apply<br/>+ audit log"]
        REPLAY["DLQ replay<br/>row lock + unique external ref"]
    end

    GROQ["Groq free tier<br/>primary + fallback key"]
    EMBED["fastembed<br/>BAAI/bge-small-en-v1.5 · 384d"]
    DB[("PostgreSQL 16 + pgvector<br/>WMS · incidents · SOPs · audit")]
    RO[("Read-only role<br/>3s statement timeout")]
    RW[("App role<br/>read/write")]

    UI -->|"JSON REST<br/>X-Correlation-ID"| API
    API --> Copilot
    API --> Safety
    PLAN --> GROQ
    RAG --> EMBED
    DIAG --> RO
    Safety --> RW
    RO --> DB
    RW --> DB
```

### The five-node triage pipeline

| Node | Type | Responsibility |
| --- | --- | --- |
| `collect_context` | Deterministic | Loads the incident and correlated logs, redacts secrets/PII, computes SLA pressure. |
| `run_readonly_diagnostics` | Deterministic | Selects whitelisted SQL templates, validates them with `sqlglot`, runs them on the read-only role, and calculates blast radius. |
| `retrieve_runbooks` | Deterministic | Hybrid retrieval over `sop_runbooks`: `ts_rank_cd` + cosine similarity + exact error-code boost. |
| `synthesize_triage_plan` | LLM, schema-locked | Groq returns JSON validated by Pydantic. One automatic retry with the validation error; then a safe `MANUAL_ESCALATION_ONLY` fallback. |
| `safety_critic_gate` | Deterministic | Verifies the action is allowlisted, every cited SOP exists, and target IDs are present in evidence. |

The LLM never emits SQL that is executed. It selects a **typed `action_type`**, and the backend compiles parameterized handlers for that action.

---

## Safety model

SupplyPatch uses defense in depth rather than trusting model output.

### 1. Read-only SQL, three layers deep

- **Database permission:** diagnostic queries run on `supplypatch_readonly` with `default_transaction_read_only = on` and a `3000ms` statement timeout.
- **AST validation:** every query passes `sqlglot` inspection that rejects non-`SELECT` statements, stacked queries, locking clauses, forbidden PostgreSQL functions, and missing or excessive `LIMIT`.
- **Human approval:** mutations are typed handlers, previewed in a rolled-back savepoint, and committed only after an explicit operator action with a valid token.

### 2. Transactional dry-run and signed apply

```text
POST /incidents/{id}/dry-run
  → capture BEFORE snapshot
  → run handler inside SAVEPOINT
  → capture AFTER snapshot + rows affected
  → roll back everything
  → return diff + HMAC token bound to incident, triage run,
    action, targets, parameters, and expiry

POST /incidents/{id}/apply-patch
  → verify signature, TTL, incident, and payload hash
  → lock incident row, re-check status
  → apply atomically + write patch_audit_log
  → mark incident RESOLVED
```

### 3. Idempotent DLQ replay

`POST /api/v1/dlq/{id}/replay`:

- validates the edited partner payload with Pydantic (`extra="forbid"`);
- locks the DLQ row `FOR UPDATE`;
- rejects any row that is not `FAILED` with `409 Conflict`;
- rejects an existing `external_order_ref` with `409 Conflict`;
- creates the order, allocation, and ledger rows through one session-scoped transaction helper;
- flips the DLQ row to `REPLAYED`, links `replayed_order_id`, and commits once.

A second replay, a double-click, or a duplicate partner reference cannot create a second order.

### 4. Auditability

Every applied patch writes an immutable `patch_audit_log` row with before/after snapshots, the executed change summary, rollback strategy, operator note, and timestamp. The Audit Log UI is read-only by design.

---

## Stack

| Layer | Technology |
| --- | --- |
| Frontend | React 19, TypeScript (strict), Vite, Tailwind CSS 3, TanStack Query v5, React Router 7, Recharts, Lucide |
| Backend | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 async, Alembic |
| AI orchestration | LangGraph, Groq `openai/gpt-oss-120b`, Pydantic schema validation |
| Retrieval | PostgreSQL full-text search + `pgvector` HNSW, `fastembed` `BAAI/bge-small-en-v1.5` (384 dimensions) |
| Database | PostgreSQL 16+ with `pgvector` and `pgcrypto` |
| Testing | Vitest + Testing Library, pytest, Ruff, mypy, ESLint, strict `tsc` |

No paid LLM calls or hosted embedding APIs are required at runtime.

---

## Repository layout

```text
SupplyPatch/
├── backend/
│   ├── app/
│   │   ├── api/v1/          # health, dashboard, incidents, triage, patches,
│   │   │                    # dry-run, WMS, DLQ, runbooks, audit, chaos
│   │   ├── copilot/         # LangGraph nodes, LLM client, embeddings, retrieval
│   │   ├── models/          # SQLAlchemy WMS, support, and knowledge models
│   │   ├── safety/          # SQL guard, PII redactor, HMAC approval tokens
│   │   ├── schemas/         # Pydantic contracts
│   │   ├── services/        # WMS, chaos, patch executor, DLQ replay, RCA
│   │   └── scripts/         # seed + runbook indexer
│   ├── alembic/             # initial schema and migrations
│   └── tests/               # unit + PostgreSQL integration suites
├── frontend/
│   └── src/
│       ├── api/             # typed fetch client with correlation IDs
│       ├── components/      # NOC shell, queues, diff viewer, log viewer, RCA
│       ├── pages/           # Control Tower, Chaos Lab, Triage, DLQ,
│       │                    # Runbooks, Audit
│       └── test/            # fixtures and provider-aware render helpers
├── runbooks/                # five seeded SOP Markdown files
├── docs/                    # PRD, schema, architecture, security, plan
├── docker/                  # PostgreSQL init script and role setup
├── docker-compose.yml
├── Makefile
└── .env.example
```

---

## Quickstart

### Prerequisites

- Python **3.12+**
- Node.js **20+** and npm
- PostgreSQL **16+** with the `vector` and `pgcrypto` extensions — either Docker Compose or a Supabase free-tier project
- A free [Groq API key](https://console.groq.com/) (a second key is optional for fallback)
- Docker + Make are optional; the app also runs directly on Windows, macOS, or Linux

### 1. Configure the environment

```bash
git clone <your-repository-url> SupplyPatch
cd SupplyPatch
cp .env.example .env
```

On Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set at minimum:

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | Application read/write connection string (`supplypatch_app` role). |
| `DATABASE_READONLY_URL` | Diagnostic connection string (`supplypatch_readonly` role). |
| `DIRECT_URL` | Migration-only direct connection. Falls back to `DATABASE_URL` if empty. |
| `GROQ_API_KEY` | Primary Groq key. |
| `GROQ_FALLBACK_API_KEY` | Optional second key for rate-limit failover. |
| `PATCH_APPROVAL_SECRET` | 64-hex-character HMAC secret. Generate with `python -c "import secrets; print(secrets.token_hex(32))"`. |
| `ENABLE_CHAOS_LAB` | Set to `true` to mount the `/api/v1/chaos/*` routes. |
| `VITE_API_BASE_URL` | Frontend API base, default `http://localhost:8000/api/v1`. |

Never commit `.env`. The repository only ships `.env.example`.

For Supabase, use the transaction pooler URLs and percent-encode special characters in passwords. The exact role/grant SQL is documented in [`docs/SCHEMA.md`](docs/SCHEMA.md).

### 2. Option A — Docker Compose

```bash
docker compose up -d --build

docker compose exec backend alembic upgrade head
docker compose exec backend python -m app.scripts.seed_db
docker compose exec backend python -m app.scripts.index_runbooks
```

Open:

- Control Tower: <http://localhost:5173>
- API docs: <http://localhost:8000/docs>
- Health: <http://localhost:8000/api/v1/health>

### 3. Option B — Run locally (recommended on Windows)

Backend:

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -e ".[dev]"

.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m app.scripts.seed_db
.\.venv\Scripts\python.exe -m app.scripts.index_runbooks
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000
```

Frontend, in a second terminal:

```powershell
cd frontend
npm ci
npm run dev
```

On macOS/Linux, the equivalent Make targets are:

```bash
make install
make migrate
make seed
make index-runbooks
make dev-backend    # terminal 1
make dev-frontend   # terminal 2
```

### 4. Verify the install

```bash
curl http://localhost:8000/api/v1/health
```

The frontend should show live KPI cards and the seeded incident queue. If the Chaos Lab navigation is missing, confirm `ENABLE_CHAOS_LAB=true` and restart the backend.

---

## Five-minute demo walkthrough

A complete story from fault injection to immutable audit — no database console required.

### 0:00 — Control Tower

Open <http://localhost:5173>. Point out:

- open P1/P2/P3 pressure and SLA-breaching-soon count;
- the incident queue sorted by urgency;
- warehouse ATP, including negative available-to-promise rows.

### 0:30 — Inject a failure

1. Open **Chaos Lab**.
2. Trigger **INC-01 — Inventory Allocation Lock Contention**.
3. Click **Open triage console**.

The injector opens a managed lock with a 120-second TTL and leaves orders stuck in `ALLOCATING`. The TTL ensures a forgotten demo click cannot wedge the database.

### 1:00 — Run the copilot

In the Triage Console, click **Run triage**. Walk through the five-node stepper as it completes:

- correlated logs and JSON context;
- read-only SQL evidence with row counts and duration;
- blast radius (orders, warehouses, SKUs, units, SLA risk);
- cited SOPs retrieved by hybrid search;
- the typed remediation and the deterministic safety-critic verdict.

### 2:00 — Preview the change

Click **Run dry-run**. The diff viewer shows the exact `BEFORE` and `AFTER` snapshots produced inside a rolled-back transaction. Nothing has been committed yet.

Point out that **Approve & Apply Patch** was disabled until a valid approval token existed.

### 2:30 — Apply and export

1. Add an operator note.
2. Click **Approve & Apply Patch**.
3. Confirm the incident becomes `RESOLVED`.
4. Open **Export RCA** and copy or download the Markdown incident report.

### 3:15 — Inspect the immutable audit

Open **Patch Audit**. The applied patch is now in the append-only ledger with:

- before/after snapshots and changed-field highlighting;
- executed-change summary;
- rollback strategy and operator note;
- applied timestamp.

### 3:45 — Explore the SOP knowledge base

Open **Runbooks**:

1. Browse the five SOPs.
2. Search for `lock contention` or `malformed EDI quantity`.
3. Add an error code such as `DB_LOCK_TIMEOUT` or `EDI_SCHEMA_VALIDATION_FAILED` to see the exact-match boost.
4. Open a ranked result and compare its score with the Markdown source the copilot cites.

### 4:15 — Replay a malformed partner payload

1. Return to **Chaos Lab** and trigger **INC-03 — Malformed Partner EDI Payload**.
2. Open **DLQ Inspector**.
3. Select the quantity-string entry and change `"five"` to `5`.
4. Click **Replay payload**.

The row flips to `REPLAYED` and links to the created order. Replaying it again returns a conflict — the unique external reference and conditional row update make the operation one-shot.

### 5:00 — Reset

Back in **Chaos Lab**, click **Reset sandbox** and confirm. Managed locks are released, chaos orders and DLQ rows are cleared, and baseline inventory is restored.

---

## API surface

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/health` | API, database pools, and LLM configuration health. |
| `GET` | `/api/v1/dashboard/summary` | KPI counts for the Control Tower. |
| `GET` | `/api/v1/incidents` | SLA-ordered incident queue. |
| `GET` | `/api/v1/incidents/{id}` | Incident detail with logs and latest triage run. |
| `POST` | `/api/v1/incidents/{id}/triage` | Run the five-node LangGraph workflow. |
| `POST` | `/api/v1/incidents/{id}/dry-run` | Rolled-back diff preview + HMAC approval token. |
| `POST` | `/api/v1/incidents/{id}/apply-patch` | Verify token, apply atomically, write audit row. |
| `GET` | `/api/v1/incidents/{id}/rca` | Download the Markdown RCA report. |
| `GET` | `/api/v1/warehouses`, `/inventory`, `/orders` | WMS/OMS read surfaces. |
| `POST` | `/api/v1/orders` | Create and allocate an order. |
| `POST` | `/api/v1/integrations/orders` | Partner EDI ingestion (`Idempotency-Key`); invalid payloads route to the DLQ and raise `INC-03`. |
| `GET` | `/api/v1/dlq` | List DLQ entries, optionally filtered by status. |
| `GET` | `/api/v1/dlq/{id}` | Inspect one DLQ entry. |
| `POST` | `/api/v1/dlq/{id}/replay` | Validate, replay once, and link the created order. |
| `GET` | `/api/v1/runbooks` | Browse the SOP catalog. |
| `GET` | `/api/v1/runbooks/search` | Hybrid FTS + vector search with error-code boost. |
| `GET` | `/api/v1/audit-logs` | Immutable applied-patch ledger. |
| `POST` | `/api/v1/chaos/trigger/{scenario_id}` | Inject `INC-01`–`INC-05` when the lab is enabled. |
| `POST` | `/api/v1/chaos/reset` | Restore the sandbox. |

Every request carries `X-Correlation-ID`; every error uses the same envelope:

```json
{
  "error_code": "CONFLICT",
  "message": "Only FAILED DLQ entries can be replayed.",
  "details": { "dlq_id": "…", "status": "REPLAYED" },
  "correlation_id": "req_01JXYZ…"
}
```

---

## Quality gates

### Frontend

```bash
cd frontend
npm run lint         # ESLint, zero warnings
npm run typecheck    # tsc --noEmit, strict mode
npm test             # Vitest + Testing Library
npm run build        # production build
```

### Backend

```bash
cd backend
.\.venv\Scripts\ruff.exe check app tests
.\.venv\Scripts\mypy.exe app
.\.venv\Scripts\python.exe -m pytest tests/unit -q
```

Integration tests require a migrated PostgreSQL instance:

```bash
LLM_PROVIDER=mock EMBEDDING_PROVIDER=mock pytest tests/integration -q
```

Offline tests force `LLM_PROVIDER=mock` and `EMBEDDING_PROVIDER=mock`, so CI never needs a Groq key or a model download.

### One-command gate (macOS/Linux/WSL)

```bash
make check
```

---

## Design decisions and trade-offs

**Typed actions instead of generated SQL.** The LLM’s useful output is a decision, not a query. Restricting it to an allowlist of remediation actions makes the system auditable and eliminates prompt-to-`UPDATE` injection paths.

**Savepoint previews instead of “trust the transaction.”** The dry-run executes the real handler against real rows, captures the diff, and explicitly rolls back. The operator sees what will change, not a hand-written estimate.

**A deterministic critic instead of model self-review.** The critic checks cited runbook codes against retrieval evidence and target IDs against diagnostics. Hallucinated citations are blocked before they reach the UI.

**Local embeddings instead of a hosted vector API.** `fastembed` keeps the runtime cost at zero and avoids shipping internal SOPs to a third party. PostgreSQL stores the 384-dim vectors alongside the FTS index.

**Dual database roles instead of query-string flags.** The read-only role is enforced by PostgreSQL permissions and `default_transaction_read_only`, not by application discipline alone.

**One-shot replay instead of best-effort retries.** A row lock plus a unique `external_order_ref` makes duplicate replay a `409`, not a duplicated order.

---

## Current status and next steps

Implemented and demoable today:

- all five Chaos Lab scenarios and one-click reset;
- the five-node triage pipeline with schema-locked Groq output;
- transactional dry-run, signed apply, RCA export, and immutable audit;
- the Control Tower, Triage Console, DLQ Inspector, Runbooks browser, and Audit Log UI;
- hybrid SOP search and atomic DLQ replay;
- partner EDI ingestion at `POST /api/v1/integrations/orders`, which validates payloads and routes malformed ones into the DLQ with an `INC-03` incident.

Docker Compose and the dual-role init scripts are included; the current development host runs against Supabase, where the app and strictly read-only roles were verified live.

---

## Documentation

| Document | Contents |
| --- | --- |
| [`docs/PRD.md`](docs/PRD.md) | Personas, failure scenarios, functional requirements, non-functional budgets. |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | System topology, LangGraph nodes, API contracts, dry-run protocol. |
| [`docs/SCHEMA.md`](docs/SCHEMA.md) | Tables, constraints, indexes, Supabase role setup. |
| [`docs/SECURITY_AND_PERF.md`](docs/SECURITY_AND_PERF.md) | Threat model, SQL guard, token binding, replay idempotency, performance budgets. |
| [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md) | Phased build plan and verification commands. |

---

Built as a portfolio project to show how LLM planning, deterministic safety, transactional databases, and an operations-grade UI fit together without a paid AI dependency.
