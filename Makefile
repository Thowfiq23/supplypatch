.PHONY: help up up-db down logs ps \
        install-backend install-frontend install \
        dev-backend dev-frontend \
        migrate migrate-new seed index-runbooks reset-db \
        lint-backend format-backend lint-frontend lint \
        typecheck-backend typecheck-frontend typecheck \
        test-unit test-int test-backend test-frontend test \
        check clean

SHELL := /bin/bash
BACKEND_DIR := backend
FRONTEND_DIR := frontend

help: ## Show available SupplyPatch commands
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-22s\033[0m %s\n", $$1, $$2}'

# --- Infrastructure ---
# NOTE: Docker is not installed on this Windows machine. Use Supabase Free Tier PostgreSQL instead.
# See docs/SCHEMA.md for Supabase SQL to run in Supabase SQL Editor.
up: ## Start full stack (PostgreSQL + Backend + Frontend)
	docker compose up -d --build

up-db: ## Start PostgreSQL 16 + pgvector (requires Docker) OR use Supabase Free Tier
	docker compose up -d postgres

down: ## Stop containers (preserves DB volume)
	docker compose down

logs: ## Tail container logs
	docker compose logs -f --tail=100

ps: ## Show running container status
	docker compose ps

# --- Setup ---
install-backend: ## Create Python 3.12 venv and install backend dependencies
	cd $(BACKEND_DIR) && python3 -m venv .venv && .venv/bin/pip install --upgrade pip && .venv/bin/pip install -e ".[dev]"

install-frontend: ## Install frontend Node dependencies
	cd $(FRONTEND_DIR) && (npm ci || npm install)

install: install-backend install-frontend ## Install all backend & frontend dependencies

# --- Local Dev Servers ---
dev-backend: ## Run FastAPI backend with auto-reload on :8000
	cd $(BACKEND_DIR) && .venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

dev-frontend: ## Run Vite React dev server on :5173
	cd $(FRONTEND_DIR) && npm run dev

# --- Database & Knowledge Base ---
migrate: ## Apply all Alembic migrations
	cd $(BACKEND_DIR) && .venv/bin/alembic upgrade head

migrate-new: ## Create Alembic revision (usage: make migrate-new MSG="add_sla_col")
	cd $(BACKEND_DIR) && .venv/bin/alembic revision --autogenerate -m "$(MSG)"

seed: ## Seed deterministic WMS/OMS baseline dataset (idempotent)
	cd $(BACKEND_DIR) && .venv/bin/python -m app.scripts.seed_db

index-runbooks: ## Index runbooks/*.md into PostgreSQL FTS + pgvector
	cd $(BACKEND_DIR) && .venv/bin/python -m app.scripts.index_runbooks

reset-db: ## Reset local dev schema (Supabase SQL Editor), re-migrate, re-seed, and re-index SOPs
	@echo "Run the following SQL in Supabase SQL Editor:"
	@echo "  1. DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
	@echo "  2. CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS vector;"
	@echo "  3. Run docker/init-db.sql content (adapted for Supabase - see docs/SCHEMA.md)"
	@echo "  4. Then: \$(MAKE) migrate \$(MAKE) seed \$(MAKE) index-runbooks"

reset-db-docker: ## Reset local dev schema (Docker) re-migrate, re-seed, and re-index SOPs
	docker compose exec -T postgres psql -U postgres -d supplypatch -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public; CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS vector;"
	docker compose exec -T postgres psql -U postgres -d supplypatch -f /docker-entrypoint-initdb.d/init-db.sql
	$(MAKE) migrate
	$(MAKE) seed
	$(MAKE) index-runbooks

# --- Linting & Formatting ---
lint-backend: ## Run Ruff lint and format verification
	cd $(BACKEND_DIR) && .venv/bin/ruff check app tests && .venv/bin/ruff format --check app tests

format-backend: ## Auto-fix lint issues and format backend Python code
	cd $(BACKEND_DIR) && .venv/bin/ruff check --fix app tests && .venv/bin/ruff format app tests

lint-frontend: ## Run ESLint with zero warnings allowed
	cd $(FRONTEND_DIR) && npm run lint

lint: lint-backend lint-frontend ## Run all linters

# --- Type Checking ---
typecheck-backend: ## Run Mypy static type checker
	cd $(BACKEND_DIR) && .venv/bin/mypy app

typecheck-frontend: ## Run TypeScript strict compiler check
	cd $(FRONTEND_DIR) && npm run typecheck

typecheck: typecheck-backend typecheck-frontend ## Run all type checkers

# --- Testing ---
test-unit: ## Run offline unit tests (LLM_PROVIDER=mock, no DB needed)
	cd $(BACKEND_DIR) && LLM_PROVIDER=mock EMBEDDING_PROVIDER=mock .venv/bin/pytest tests/unit -q

test-int: ## Run PostgreSQL integration & rollback tests (requires make up-db)
	cd $(BACKEND_DIR) && LLM_PROVIDER=mock EMBEDDING_PROVIDER=mock .venv/bin/pytest tests/integration -q

test-backend: ## Run full backend test suite with coverage report
	cd $(BACKEND_DIR) && LLM_PROVIDER=mock EMBEDDING_PROVIDER=mock .venv/bin/pytest --cov=app --cov-report=term-missing -q

test-frontend: ## Run Vitest component & logic tests
	cd $(FRONTEND_DIR) && npm test

test: test-backend test-frontend ## Run complete test suite

# --- Master Verification Gate ---
check: lint typecheck test-unit test-frontend ## Run full offline CI gate (required before closing any task)
	@echo "ALL SUPPLYPATCH QUALITY GATES PASSED."

clean: ## Clean caches and build artifacts
	rm -rf $(BACKEND_DIR)/.pytest_cache $(BACKEND_DIR)/.mypy_cache $(BACKEND_DIR)/.ruff_cache $(FRONTEND_DIR)/dist
	find . -type d -name "__pycache__" -exec rm -rf {} +
