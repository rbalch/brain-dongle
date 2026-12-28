.PHONY: help sync shell preferences preferences-check lint test check

.DEFAULT_GOAL := help

# --- Dev shell ---------------------------------------------------------------

help: ## Show this help message
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

sync: ## Sync uv dependencies
	uv sync

shell: ## Enter the Nix dev shell (direnv does this automatically)
	nix develop

preferences: ## Collect the project preferences in build/preferences.md
	uv run python scripts/preferences.py

preferences-check: ## Validate project preferences
	uv run python scripts/preferences.py --check

lint: ## Ruff lint + format check + ty type check
	uv run ruff check .
	uv run ruff format --check .
	uv run ty check

# Parallel workers (pytest-xdist). Capped locally so a run leaves the box's other cores free; CI passes auto.
TEST_WORKERS ?= 8

test: ## Run the test suite in parallel (TEST_WORKERS=8 by default; TEST_WORKERS=0 runs it serially)
	uv run pytest -q -n $(TEST_WORKERS)

check: ## Run the same checks as CI
	$(MAKE) lint
	$(MAKE) preferences-check
	$(MAKE) test

.PHONY: demo demo-review demo-long demo-coverage demo-compare demo-feed demo-dreamer
demo: ## Try the synthetic review demo
	@PYTHONPATH=src python3 -B scripts/demo.py demo
demo-review demo-long demo-coverage demo-compare demo-feed demo-dreamer: ## Open a synthetic demo screen
	@PYTHONPATH=src python3 -B scripts/demo.py $(patsubst demo-%,%,$@)

.PHONY: demo-console
demo-console: ## Try the offline multi-company agent console
	@PYTHONPATH=src python3 -B scripts/console_demo.py
