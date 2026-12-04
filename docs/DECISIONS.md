# Architecture Decision Records (`docs/DECISIONS.md`)

Immutable record of architectural decisions for **SupplyPatch**. AI agents MUST respect these decisions rather than refactoring around them.

---

### ADR-001: Single PostgreSQL 16 Instance (`pgvector` + `tsvector`) Over Separate Vector Database
- **Status:** Accepted
- **Context:** SupplyPatch needs transactional relational storage (WMS/OMS), structured incident telemetry, AND semantic + keyword search over SOP runbooks.
- **Decision:** Standardize on PostgreSQL 16 with `pgvector` (HNSW) and generated `tsvector` (GIN) for hybrid retrieval.
- **Rationale:** Keeps Docker setup lightweight (1 database container), maps directly to free-tier Supabase/Postgres hosting, and builds genuine SQL/PostgreSQL DBA fluency directly transferable to enterprise application support.

### ADR-002: Typed Parameterized Remediation Handlers Instead of Raw LLM Write SQL
- **Status:** Accepted
- **Context:** Letting an LLM author arbitrary `UPDATE`/`DELETE` SQL introduces severe prompt-injection and inventory-corruption risks.
- **Decision:** Lock LLM output to a strict Pydantic v2 `ActionType` literal + `target_ids`/`parameters`; deterministic Python handlers compile all write SQL with bound parameters.
- **Rationale:** Eliminates SQL injection on writes, ensures predictable rollback instructions, and guarantees reproducible Dry-Run diffs.

### ADR-003: Dual PostgreSQL Roles (`supplypatch_app` + `supplypatch_readonly`) + `sqlglot` AST Guard
- **Status:** Accepted
- **Context:** System prompts alone cannot enforce read-only SQL diagnostics.
- **Decision:** Enforce read-only diagnostics independently in Python (`sqlglot` AST inspection) AND at the database engine level (`supplypatch_readonly` with `default_transaction_read_only = on` and `3000ms` timeout).
- **Rationale:** Defense in depth—even a hypothetical application bug cannot mutate or lock production tables via the diagnostic pool.

### ADR-004: Transactional `SAVEPOINT` Dry-Run Preview + Signed HMAC Approval Token
- **Status:** Accepted
- **Context:** Support engineers must inspect the exact row-level impact of any fix before mutating operational data.
- **Decision:** Run remediations inside a rolled-back `SAVEPOINT` first, return exact `before_snapshot` and `after_snapshot` JSON, and issue a 10-minute HMAC-SHA256 token bound to the exact incident, triage run, and target parameters.
- **Rationale:** Prevents blind fixes, showcases real transactional SQL mastery (`BEGIN`/`SAVEPOINT`/`ROLLBACK`), and stops tampered or replayed patch requests.

### ADR-005: Explicit 5-Node LangGraph `StateGraph` With Deterministic Safety Critic
- **Status:** Accepted
- **Context:** Support triage follows a strict diagnostic sequence: gather logs -> verify DB state -> check SOP -> reason -> validate safety.
- **Decision:** Model triage as a 5-node LangGraph graph where Nodes 1, 2, 3, and 5 are 100% deterministic Python and only Node 4 invokes an LLM.
- **Rationale:** Makes every triage stage inspectable in the UI, catches hallucinated SOP citations deterministically in Node 5, and simplifies unit testing.

### ADR-006: Pluggable Free-Tier LLM (`groq` / `gemini` / `mock`) & Offline `fastembed` Embeddings
- **Status:** Accepted
- **Context:** Project must run at zero cost locally and pass automated CI tests deterministically without API keys.
- **Decision:** Abstract LLM behind `LLMClient` (`groq` primary + `groq` fallback account, `mock` in tests) and use local `fastembed` (`BAAI/bge-small-en-v1.5`, 384-dim) for runbook embeddings.
- **Rationale:** Zero embedding API fees, zero LLM API fees (Groq Free Tier + mock), fast free-tier live demos, and 100% reliable offline `pytest` runs.

### ADR-007: FastAPI (Python 3.12) Backend + React 19 / Vite / TypeScript SPA
- **Status:** Accepted
- **Context:** Core logic (SQLAlchemy async, `sqlglot`, `fastembed`, LangGraph) is Python-native; UI is an internal real-time Control Tower dashboard (no SEO/SSR needed).
- **Decision:** Keep backend cleanly isolated in FastAPI and build the frontend as a strict TypeScript Vite SPA using TanStack Query.
- **Rationale:** Clean separation of concerns, simpler Docker Compose networking, and zero split-brain logic across Next.js route handlers.

### ADR-008: App-Level ATP Enforcement With Intentionally Permissive DB Check for `INC-02`
- **Status:** Accepted
- **Context:** A DB constraint `CHECK (allocated_qty <= on_hand_qty)` would block simulating orphaned-allocation negative ATP drift (`INC-02`).
- **Decision:** Enforce `on_hand_qty >= 0` and `allocated_qty >= 0` in PostgreSQL, enforce `allocated_qty <= on_hand_qty` in `wms_service.py` for all normal APIs, and allow `chaos_service.py` to inject drift (`INC-02`).
- **Rationale:** Real enterprise ERP-to-WMS integrations routinely experience cross-system allocation drift; this keeps the incident authentic without compromising normal order allocation logic.

### ADR-009: Unified `RULES.md` + `AGENTS.md` For OpenCode & Antigravity
- **Status:** Accepted
- **Context:** Code is built across OpenCode (DeepSeek V4 + Nemotron 3.5 Super VL) and Antigravity (Gemini 4 Hydrogen backup).
- **Decision:** Maintain one constitution in `RULES.md`, mirror it to root `AGENTS.md` (auto-loaded by both tools), and assign every task in `docs/IMPLEMENTATION_PLAN.md` a recommended model + verification gate.
- **Rationale:** Prevents rule drift or conflicting style choices when switching between OpenCode and Antigravity mid-build.

### ADR-010: `ENABLE_CHAOS_LAB` Environment Kill Switch (Default `false`)
- **Status:** Accepted
- **Context:** Chaos endpoints intentionally lock database rows and inject malformed payloads.
- **Decision:** Mount `/api/v1/chaos/*` routes ONLY when `ENABLE_CHAOS_LAB=true` (explicitly `false` by default in `Settings`).
- **Rationale:** Demonstrates production-grade safety habits expected of enterprise Support Engineers.
