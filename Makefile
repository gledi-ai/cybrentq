.DEFAULT_GOAL := help

SHELL := /bin/bash
MAKEFLAGS += --no-print-directory

PROJECTNAME := $(shell basename $(CURDIR))

BENCH_ARGS ?=
EVALS_ARGS ?=

PYTHON_VERSION ?= 3.13

UV := $(shell which uv 2>/dev/null || echo "uv")


.PHONY: help print-% debug
.SILENT: help debug

##@ Meta
help:  ## Show this help.
	echo ""
	echo "Manage $(PROJECTNAME). Usage:"
	awk 'BEGIN{FS=":.*##"} \
	     /^##@/{printf "\n\033[1m%s\033[0m\n",substr($$0,5);next} \
	     /^[a-zA-Z0-9_%\/.-]+([[:blank:]]+[a-zA-Z0-9_%\/.-]+)*:.*##/{targets=$$1;gsub(/[[:blank:]]+/," | ",targets);printf "  \033[36m%-20s\033[0m %s\n",targets,$$2}' $(MAKEFILE_LIST)
	echo ""

print-%:  ## Print the value of a variable (e.g. make print-PYTHON_VERSION).
	@echo $* = $($*)

debug:  ## Print key Makefile variables.
	echo "PROJECTNAME    = $(PROJECTNAME)"
	echo "UV             = $(UV)"
	echo "PYTHON_VERSION = $(PYTHON_VERSION)"


.PHONY: venv sync
.SILENT: venv sync

##@ Environment
venv:  ## Create the project virtualenv via uv (PYTHON_VERSION=3.13); skips if .venv exists.
	if [ -d .venv ]; then \
		echo "Virtual environment already exists"; \
	else \
		$(UV) venv --seed --link-mode=copy --prompt=cybrentq --python $(PYTHON_VERSION); \
	fi

sync:  ## Sync the venv with uv.lock (All groups and extras).
	$(UV) sync --locked --all-extras --all-groups --link-mode=copy --refresh


.PHONY: lock relock outdated outdated/all outdated/full outdated/no-cooldown dev dev/up
.SILENT: lock relock outdated outdated/all outdated/full outdated/no-cooldown dev dev/up

##@ Dependencies
lock:  ## Resolve and write uv.lock (WARNING: upgrades all dependencies and rewrites uv.lock).
	$(UV) lock --upgrade --resolution=highest --refresh

relock:  ## Re-lock after pyproject.toml edits WITHOUT upgrading dependencies (uv lock).
	$(UV) lock

outdated:  ## Show the newest release past its cooldown of each outdated dependency; lockfile untouched
	$(UV) run --no-config --script scripts/outdated.py

outdated/all:  ## Same as outdated, also listing releases still in their cooldown and when uv lock can take them
	$(UV) run --no-config --script scripts/outdated.py --all

outdated/full:  ## Same as outdated/all, listing up to 5 newer releases per dependency
	$(UV) run --no-config --script scripts/outdated.py --full

outdated/no-cooldown:  ## List outdated dependencies, ignoring the uv cooldown (exclude-newer)
	$(UV) --no-config lock --upgrade --dry-run

dev: venv  ## Create the venv, re-lock without upgrades, then sync dependencies.
	$(MAKE) relock
	$(MAKE) sync

dev/up: venv  ## Create the venv, upgrade the lockfile, then sync dependencies.
	$(MAKE) lock
	$(MAKE) sync


.PHONY: test cov test/cov report cov/report smoke

##@ Test
test:  ## Run the test suite without coverage.
	$(UV) run --locked pytest --verbose

cov test/cov:  ## Recompile extension with line-tracing and run coverage (uses coverage.py, not pytest-cov).
	find src -name '*.c' -delete
	find src -name '*.so' -delete
	CYTHON_TRACE=1 $(UV) sync --locked --all-groups --link-mode=copy --reinstall-package cybrentq
	$(UV) run --locked coverage erase
	$(UV) run --locked coverage run -m pytest --verbose

report cov/report:  ## Print the coverage report from the last test-cov run.
	$(UV) run --locked coverage report

smoke:  ## Run the import-and-solve smoke test against the installed package.
	$(UV) run --locked python scripts/smoke.py


.PHONY: bench evals

##@ Benchmarks
bench:  ## Run the benchmark suite (override args via BENCH_ARGS).
	$(UV) run --locked python benchmarks/bench_brentq.py $(BENCH_ARGS)

evals:  ## Count f evaluations, Brent vs modab, over generated problems (override args via EVALS_ARGS).
	$(UV) run --locked python benchmarks/evals_sweep.py $(EVALS_ARGS)


.PHONY: lint lint/check lint/fix fmt fmt/check fmt/fix typecheck check
.SILENT: lint lint/check lint/fix fmt fmt/check fmt/fix typecheck check

##@ Lint, format & types
lint lint/check:  ## Run ruff linter in check-only mode.
	$(UV) run --locked ruff check .

lint/fix:  ## WARNING: rewrites files on disk. Runs ruff linter with --fix.
	$(UV) run --locked ruff check --fix .

fmt fmt/check:  ## Run ruff formatter in check-only mode.
	$(UV) run --locked ruff format --check .

fmt/fix:  ## WARNING: rewrites files on disk. Runs ruff formatter in place.
	$(UV) run --locked ruff format .

typecheck:  ## Run the pyrefly type checker over the project.
	$(UV) run --locked pyrefly check --min-severity warn
	$(UV) run --locked pyrefly check --min-severity warn --python-version 3.14 scripts/outdated.py

check: lint/check fmt/check typecheck  ## Run lint/check, fmt/check and typecheck.


.PHONY: scan scan/all scan/audit scan/leaks scan/zizmor
.SILENT: scan scan/all scan/audit scan/leaks scan/zizmor

GITLEAKS_IMAGE ?= zricethezav/gitleaks:v8.30.1
ZIZMOR_VERSION ?= 1.33.1

SCANS ?= scan/audit scan/leaks scan/zizmor

##@ Security
scan scan/all:  ## Run all security scans, reporting failure if any scan fails
	rc=0; i=0; n=$(words $(SCANS)); summary=; \
	w=$$(tput cols 2>/dev/null || echo 80); rule=$$(printf '━%.0s' $$(seq $$w)); \
	banner() { printf '\n\n\033[1;36m%s\033[0m\n\033[1;30;46m  %s\033[K\033[0m\n\033[1;36m%s\033[0m\n\n' "$$rule" "$$1" "$$rule"; }; \
	for target in $(SCANS); do \
		i=$$((i + 1)); \
		desc=$$(awk -F'## ' -v t="$$target" 'index($$0, t ":") == 1 { print $$2; exit }' $(firstword $(MAKEFILE_LIST))); \
		banner "[$$i/$$n]  $$target  ·  $$desc"; \
		start=$$SECONDS; \
		if $(MAKE) --no-print-directory $$target; then \
			line=$$(printf '\033[1;30;42m PASS \033[0m  %-14s %4ss' "$$target" $$((SECONDS - start))); \
		else \
			rc=1; line=$$(printf '\033[1;97;41m FAIL \033[0m  %-14s %4ss' "$$target" $$((SECONDS - start))); \
		fi; \
		printf '\n%s\n' "$$line"; summary="$$summary$$line"$$'\n'; \
	done; \
	banner "SUMMARY"; \
	printf '%s' "$$summary"; \
	if [ $$rc -eq 0 ]; then printf '\n\033[1;32mAll %d scans passed.\033[0m\n' $$n; \
	else printf '\n\033[1;31mSome scans failed.\033[0m\n'; fi; \
	exit $$rc

scan/audit:  ## Audit uv.lock dependencies for known vulnerabilities with uv audit.
	$(UV) --preview-features=audit-command audit --locked

scan/leaks:  ## Scan Git history for leaked secrets with gitleaks.
	docker run --rm -v "$(CURDIR):/src:ro" -w /src $(GITLEAKS_IMAGE) git --redact --log-opts="--all" .

scan/zizmor:  ## Audit GitHub Actions workflows and actions with zizmor.
	$(UV) tool run zizmor@$(ZIZMOR_VERSION) .github


.PHONY: build dist clean
.SILENT: build dist clean

##@ Build & clean
build dist:  ## Build the sdist and wheel into dist/.
	$(UV) build --clear

clean:  ## Remove build artifacts and coverage data.
	rm -rf build dist *.egg-info src/*.egg-info .coverage coverage.xml htmlcov
	find src -name '*.c' -delete
	find src -name '*.so' -delete
	find . -type d -name __pycache__ -exec rm -rf {} +


.PHONY: release release/notes
.SILENT: release release/notes

##@ Release
release/notes:  ## Print release notes: unreleased changes, or for TAG=vX.Y.Z / TAG=vX.Y.ZrcN.
	UV=$(UV) scripts/release_notes.sh $(TAG)

release:  ## Create annotated tag vVERSION on a clean, pushed main (VERSION=X.Y.Z or X.Y.ZrcN); does not push.
	set -e; \
	echo "$(VERSION)" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+(rc[0-9]+)?$$' \
		|| { echo "usage: make release VERSION=X.Y.Z (or X.Y.ZrcN for a release candidate)"; exit 1; }; \
	[ "$$(git branch --show-current)" = main ] || { echo "release tags are cut from main"; exit 1; }; \
	[ -z "$$(git status --porcelain)" ] || { echo "working tree is not clean"; exit 1; }; \
	git fetch --quiet --tags origin main; \
	[ "$$(git rev-parse HEAD)" = "$$(git rev-parse origin/main)" ] \
		|| { echo "main differs from origin/main: push or pull first"; exit 1; }; \
	if git rev-parse -q --verify "refs/tags/v$(VERSION)" >/dev/null; then echo "tag v$(VERSION) already exists"; exit 1; fi; \
	git tag -a "v$(VERSION)" -m "cybrentq v$(VERSION)"; \
	echo "Created annotated tag v$(VERSION). Publish it with: git push origin v$(VERSION)"
