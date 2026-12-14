# Developer commands. Everything runs inside the uv-managed .venv (`make install` first).
.DEFAULT_GOAL := help
.PHONY: help setup install lint format typecheck test check run once up down logs clean

UV  ?= uv
RUN := $(UV) run --frozen

# Build the collector image for the current user (see docker-compose.yml).
export HOST_UID ?= $(shell id -u)
export HOST_GID ?= $(shell id -g)

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

setup: ## First-time setup for Docker: .env, data folders (sudo), checks
	./scripts/setup.sh

install: ## Create .venv with runtime + dev dependencies from uv.lock
	$(UV) sync --frozen --extra dev

lint: ## Lint and check formatting (no changes)
	$(RUN) ruff check .
	$(RUN) ruff format --check .

format: ## Auto-fix lint issues and reformat
	$(RUN) ruff check --fix .
	$(RUN) ruff format .

typecheck: ## Type-check src and tests (strict for the package)
	$(RUN) mypy

test: ## Run the test suite
	$(RUN) pytest

check: lint typecheck test ## Lint, type-check and test (run before committing)

run: ## Run the collector loop locally (Ctrl+C to stop)
	$(RUN) python -m iot_project.main

once: ## Run a single collection locally
	$(RUN) python -m iot_project.main --once

up: ## Check the setup, then build and start ThingsBoard + collector
	./scripts/setup.sh --check
	docker compose up -d --build

down: ## Stop the Compose stack (data is kept)
	docker compose down

logs: ## Follow the collector logs
	docker compose logs -f collector

clean: ## Remove caches and build artefacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache build dist
	find . -name __pycache__ -type d -prune -not -path './.venv/*' -exec rm -rf {} +
