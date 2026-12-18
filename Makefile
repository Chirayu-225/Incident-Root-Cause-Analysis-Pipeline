# Shortcuts. On Windows without make, run the commands after each target directly.
COMPOSE = docker compose --profile app --profile telemetry

.PHONY: setup test samples leakcheck eval-rules eval-notools eval-agent up down load record-one check-snapshot check-valid

ID   ?= slow_db_query_v1
SNAP ?= snapshots/recorded/$(ID).db

setup:
	python -m pip install -e ".[dev]"
	pre-commit install

test:
	ruff check .
	pytest -q

samples:
	python -m scripts.make_sample_snapshots

leakcheck:
	python -m rca.leakcheck snapshots

eval-rules:
	python -m rca.eval.runner --method rules

eval-notools:
	python -m rca.eval.runner --method llm_notools

eval-agent:
	python -m rca.eval.runner --method agent

# ----- needs Docker -----
up:
	$(COMPOSE) up -d --build --wait

down:
	$(COMPOSE) down -v

load:
	$(COMPOSE) --profile load run --rm k6

# Record one scenario, e.g. make record-one ID=queue_backlog_v1 (about 15 minutes; it resets the stack first)
record-one:
	python -m recorder.run_scenarios --only $(ID)

# Validity rule on every recorded snapshot (exit code 1 if one is invalid). Needs no Docker.
check-valid:
	python -m rca.validity snapshots/recorded

# Leak check, validity check and parity test on one recorded file. Run it right after record-one,
# before anything resets the stack.
check-snapshot:
	python -m rca.leakcheck $(SNAP)
	python -m rca.validity $(SNAP)
	RCA_PARITY_SNAPSHOT=$(SNAP) pytest -q tests/test_parity.py
