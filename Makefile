.PHONY: help sync shell views views-check governance governance-no-suite ledger preferences entries-check controls lint test check tasks

.DEFAULT_GOAL := help

# --- Dev shell ---------------------------------------------------------------

help: ## Show this help message
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

sync: ## Sync uv dependencies
	uv sync

shell: ## Enter the Nix dev shell (direnv does this automatically)
	nix develop

# --- Governance --------------------------------------------------------------

views: ## Regenerate governance/views/RULES.md + registry.json
	uv run python governance/scripts/build_views.py

views-check: ## Fail if the generated files are stale or hand-edited
	uv run python governance/scripts/build_views.py --check

governance: ## Integrity + drift check (the linchpin), including the full control suite (check 9)
	uv run python governance/scripts/check_governance.py

governance-no-suite: ## Integrity + drift check without check 9; `check` runs the suite itself
	uv run python governance/scripts/check_governance.py --no-suite

# The ledger and the preferences are one file per entry (docs/ledger, docs/preferences); log_entries.py builds the views.
# REFS=origin also counts the entries on every fetched origin branch (fetch first); the views are never a gate.
REFS ?=

ledger: ## Build build/ledger.md from docs/ledger (REFS=origin counts every fetched branch)
	@case "$$REFS" in *[!A-Za-z0-9._/-]*) echo "REFS must be a remote name" >&2; exit 1;; esac
	uv run python governance/scripts/log_entries.py view $(if $(REFS),--refs $(REFS))

preferences: ## Build build/preferences.md from docs/preferences (REFS=origin adds every fetched branch); read it before deciding a fork
	@case "$$REFS" in *[!A-Za-z0-9._/-]*) echo "REFS must be a remote name" >&2; exit 1;; esac
	uv run python governance/scripts/log_entries.py view --kind preferences $(if $(REFS),--refs $(REFS))

entries-check: ## Validate docs/ledger and docs/preferences (file names, fields, no duplicate id, every id named has its file)
	uv run python governance/scripts/log_entries.py check
	uv run python governance/scripts/log_entries.py check --kind preferences

controls: lint ## Run every fitness control, then lint
	@for c in controls/fitness/*.py; do \
		echo "control: $$c"; \
		uv run python "$$c" || exit 1; \
	done

lint: ## Ruff lint + format check + ty type check
	uv run ruff check .
	uv run ruff format --check .
	uv run ty check

# Parallel workers (pytest-xdist). Capped locally so a run leaves the box's other cores free; CI passes auto.
TEST_WORKERS ?= 8

test: ## Run the test suite in parallel (TEST_WORKERS=8 by default; TEST_WORKERS=0 runs it serially)
	uv run pytest -q -n $(TEST_WORKERS)

check: ## The single gate: controls -> views --check -> governance -> ledger entries -> tests
	$(MAKE) controls
	$(MAKE) views-check
	$(MAKE) governance-no-suite
	$(MAKE) entries-check
	$(MAKE) test

PLAN ?=
EPIC ?=
tasks: ## Task status derived from PR state (make tasks PLAN=tasks/<slug> [EPIC=<branch>]; every plan if unset)
	@uv run python scripts/task-status.py $(PLAN) $(if $(EPIC),--epic $(EPIC))

.PHONY: demo demo-review demo-coverage demo-compare demo-feed
demo: ## Try the synthetic review demo
	@PYTHONPATH=src python3 -B scripts/demo.py demo
demo-review demo-coverage demo-compare demo-feed: ## Open a synthetic demo screen
	@PYTHONPATH=src python3 -B scripts/demo.py $(patsubst demo-%,%,$@)
