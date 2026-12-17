PYTHON ?= python3
PY = $(PYTHON) -I -B
.PHONY: all install check check-fast check-generated build rule guide score test size test-rules test-repair compare-repair

# The checkout already contains the generated skills. Exercise a clean install.
all:
	@test -s guide.html || { echo 'Отсутствует guide.html'; exit 1; }
	@set -eu; workspace=$$(mktemp -d); \
		trap 'rm -rf -- "$$workspace"' EXIT; \
		HOME="$$workspace" CODEX_HOME="$$workspace/.codex" sh install.sh >/dev/null; \
		diff -qr skills "$$workspace/.agents/skills"
	@echo 'Комплект проверен. Для установки в Codex запусти make install. Справочник — guide.html.'

install:
	@sh install.sh

check: all check-generated check-try01 check-try03 check-try04 check-try05 check-quality
	$(PY) tests/repair/experiment.py check
	$(PY) -m unittest discover -s tests
	$(PY) integrations/codex/test_hooks.py
	$(PY) bench/experiment.py score
	$(PY) tools/privacy.py --local-ide

.PHONY: check-try01
check-try01: check-python
	$(PY) -m unittest discover -s benchmark/try01

.PHONY: check-try03
check-try03: check-python
	$(PY) -m unittest discover -s benchmark/try03

.PHONY: check-try04
check-try04: check-python
	$(PY) -m unittest discover -s benchmark/try04

.PHONY: check-try05
check-try05: check-python
	$(PY) -m unittest discover -s benchmark/try05

.PHONY: check-quality
check-quality: check-python
	$(PY) -m unittest discover -s tests/quality/behavior
	$(PY) -m unittest discover -s benchmark/quality_resume
	$(PY) -m unittest discover -s benchmark/quality_scoring

# Quick feedback during rule edits. The complete gate remains make check.
check-fast: check-generated
	$(PY) -m unittest discover -s tests -p test_practice.py
	$(PY) -m unittest discover -s tests -p test_guide_localization.py
	$(PY) -m unittest discover -s tests -p test_commentary.py
	@echo 'Источники правил и справочник проверены. Перед коммитом запусти make check.'

check-generated: check-python
	$(PY) tools/build.py
	$(PY) tools/size.py

build:
	$(PY) tools/build.py --write

rule:
	$(PY) tools/build.py --rule "$(ID)"

guide:
	@test -n "$(OUT)" || { echo 'Укажи новый файл HTML через OUT'; exit 2; }
	$(PY) tools/build.py --guide "$(OUT)"

score:
	$(PY) bench/experiment.py score

test: check-quality
	$(PY) -m unittest discover -s tests
	$(PY) integrations/codex/test_hooks.py
	$(PY) tests/run_rules.py --all
	$(PY) tests/repair/experiment.py score
	$(PY) tests/repair/experiment.py score tests/repair/run207_initial
	$(PY) tests/repair/experiment.py score tests/repair/run207_middle
	$(PY) tests/repair/experiment.py score tests/repair/run207
	$(PY) tests/repair/experiment.py score tests/repair/focused
	$(PY) tests/repair/compare.py --intermediate
	$(PY) tests/repair/compare.py

size:
	$(PY) tools/size.py

test-rules:
	$(PY) tests/run_rules.py $(if $(ID),--id "$(ID)") $(if $(ANSWERS),--answers "$(ANSWERS)") $(if $(VERBOSE),-v)

test-repair:
	$(PY) tests/repair/experiment.py score $(if $(RUN),"$(RUN)",tests/repair/run207) $(if $(ID),--id "$(ID)") $(if $(filter 1,$(STRICT)),--require-full)

compare-repair:
	$(PY) tests/repair/compare.py $(if $(filter 1,$(INTERMEDIATE)),--intermediate) $(if $(filter 1,$(STRICT)),--check) $(if $(ID),--id "$(ID)")

# Only authoring commands use Python. Keep setup failures out of imports.
.PHONY: check-python
check build rule guide score test size test-rules test-repair compare-repair: check-python
check-python:
	@$(PY) -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null || { \
		echo 'Нужен Python 3.11+ (см. docs/authoring.md). Для установки достаточно sh install.sh.' >&2; \
		exit 1; \
	}
