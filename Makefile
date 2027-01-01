PYTHON ?= python3
PY = $(PYTHON) -I -B
MODELS = $(patsubst tools/models/%.toml,%,$(wildcard tools/models/*.toml))
.PHONY: all install install-model check check-fast check-generated build rule guide score test size test-rules test-repair compare-repair benchmark leaderboard-transferia check-full

# The checkout already contains the generated skills. Exercise a clean install.
all:
	@test -s guide.html || { echo 'Отсутствует guide.html'; exit 1; }
	@set -eu; workspace=$$(mktemp -d); \
		trap 'rm -rf -- "$$workspace"' EXIT; \
		HOME="$$workspace" CODEX_HOME="$$workspace/.codex" SKILL_MODEL=codex sh install.sh >/dev/null; \
		diff -qr skills "$$workspace/.agents/skills"
	@echo 'Комплект проверен. Для установки в Codex запусти make install. Справочник — guide.html.'

install:
	@sh install.sh

install-model:
	@test -n "$(MODEL)" || { echo 'Укажи MODEL, например make install-model MODEL=deepseek'; exit 2; }
	@SKILL_MODEL="$(MODEL)" sh install.sh

check: all check-generated check-try01 check-try03 check-try04 check-try05 check-quality check-diagnostic check-full
	$(PY) tests/repair/experiment.py check
	$(PY) -m unittest discover -s tests
	$(PY) integrations/codex/test_hooks.py
	$(PYTHON) -B -m unittest discover -s integrations/codex -p 'test_gate_*.py'
	$(PY) -m unittest discover -s benchmark/codex_workflow
	$(PY) bench/experiment.py score
	$(PY) tools/privacy.py --local-ide

benchmark: check-python
	$(PYTHON) -B -m benchmark.full

.PHONY: transferia-image
transferia-image:
	docker build --network=none --build-arg GO_IMAGE="$${TIMMY_FULL_GO_IMAGE:-timmy-full-go:1.27.1}" \
		-t "$${TIMMY_TRANSFERIA_GO_IMAGE:-timmy-transferia-go:1.27.1-kafka-3.9.1}" benchmark/full/stand/kafka

leaderboard-transferia: export SKILLS ?= timmy ousterhout
leaderboard-transferia: check-python
	$(PYTHON) -B -m benchmark.full --transferia --skills "$$SKILLS"

.PHONY: pause-leaderboard-transferia
pause-leaderboard-transferia: check-python
	$(PYTHON) -B -m benchmark.full --transferia --pause

check-full: check-python
	$(PYTHON) -B -m unittest discover -s benchmark/full -t .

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

.PHONY: check-diagnostic
check-diagnostic: check-python
	cd benchmark/diagnostic && $(PYTHON) -B -m unittest -q \
		test_diagnostic test_compare test_compare_full test_diagnostic_results test_corpus test_regressions \
		test_review_eval test_review_adjudication test_design_compare test_sensitivity \
		test_diagnostic_judge_witnesses test_diagnostic_judge_host \
		test_diagnostic_judge_slop test_diagnostic_failed_slop test_diagnostic_failed_slop_group1 test_audit_index \
		test_repair_replay test_retry_delta test_environment test_preflight test_compare_preflight test_deep_slop_audit_a test_deep_slop_audit_b \
		test_merge_shards test_current_scb_loss_witnesses test_witness_repair \
		test_gate test_stand_check test_pilot_manifest test_frozen_clients \
		test_feedback_inputs test_feedback_report test_feedback_run \
		test_public_witness test_public_witness_bank test_public_feedback_metrics \
		test_model_based test_oracle_evidence test_self_test_feedback \
		test_clarified_bank test_clarified_run test_clarified_model_repair test_dynamic_v5 test_dynamic_v5_report test_profile_ablation test_dynamic_ablation \
		test_witness_methods_bank test_witness_methods_execution test_witness_methods_calibration \
		test_witness_methods_statistics test_witness_compare test_witness_pipeline \
		test_quality_gate test_strict_run test_leaderboard test_leaderboard_checks test_leaderboard_change test_leaderboard_resources test_public189 test_gate_history test_gate_metrics test_gate_inputs test_gate_archive test_gate_replay \
		test_gate_file_query test_gate_resume test_gate_calibration test_audit_assertions \
		test_gate_portfolio test_gate_carry test_gate_calibration_cases test_gate_state test_gate_formats test_gate_transform test_gate_sql \
		test_gate_sql_third test_gate_third_report test_gate_migration_transfer test_gate_merger_transfer test_gate_etl_transfer \
		test_gate_j_baseline test_gate_j_state test_gate_j_data test_gate_j_errors test_gate_j_transitions test_gate_j_inference test_gate_j_report \
		test_gate_k_commands test_gate_k_data test_gate_k_state test_gate_k_portfolio test_gate_k_carry \
		test_gate_l_commands test_gate_l_schedule test_gate_l_transform test_gate_l_state test_gate_l_values test_gate_l_portfolio \
		test_gate_m_commands test_gate_m_control test_gate_m_transform test_gate_m_state test_gate_m_values test_gate_m_modes test_gate_m_transfer test_gate_m_portfolio \
		test_slop_clarifications test_slop.SlopReportTest test_slop.NativePilotTest test_slop.SlopWriteFilesTest \
		test_slop.SlopInputTest.test_pinned_fixture_tree_rejects_unarchived_files \
		test_slop.SlopInputTest.test_replay_submission_paths_do_not_escape_or_overwrite \
		test_slop.SlopInputTest.test_only_the_separate_uid_grader_can_signal_candidate_children \
		test_slop.SlopInputTest.test_dag_fixture_temp_root_is_shared_without_disabling_uid_isolation
	$(PYTHON) -B -m unittest discover -s benchmark/diagnostic/host_audit -p 'test_*.py'
	cd benchmark/diagnostic && $(PYTHON) -B -m unittest discover -s v3_host_loss -p 'test_*.py'
	$(PYTHON) -B -m unittest discover -s benchmark/diagnostic/v3_slop_loss -p 'test_*.py'
	$(PYTHON) -B benchmark/diagnostic_holdout/test_fixtures.py
	$(PYTHON) -B -m unittest discover -s benchmark/diagnostic_hard_holdout -p 'test_*.py'
	$(PYTHON) -B -m unittest discover -s benchmark/diagnostic_preflight -p 'test_*.py'
	$(PYTHON) -B -m unittest discover -s benchmark/diagnostic_independent -p 'test_*.py'
	$(PYTHON) -B benchmark/diagnostic_independent/selection/verify.py
	$(PYTHON) -B benchmark/diagnostic_independent/confirmation/reference.py
	cd benchmark && $(PYTHON) -B -m unittest -q test_holdout_integrity

# Quick feedback during rule edits. The complete gate remains make check.
check-fast: check-generated
	$(PY) -m unittest discover -s tests -p test_practice.py
	$(PY) -m unittest discover -s tests -p test_guide_localization.py
	$(PY) -m unittest discover -s tests -p test_commentary.py
	@echo 'Источники правил и справочник проверены. Перед коммитом запусти make check.'

check-generated: check-python
	$(PY) tools/build.py
	$(PY) tools/size.py
	@set -eu; for m in $(MODELS); do $(PY) tools/size.py --model "$$m"; done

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
	$(PY) tools/size.py $(if $(MODEL),--model "$(MODEL)")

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
