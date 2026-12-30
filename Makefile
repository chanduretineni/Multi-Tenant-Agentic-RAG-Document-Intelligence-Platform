.PHONY: install lint typecheck test-unit test-int test-all smoke up infra down migrate logs \
	dev-api dev-worker dev-beat seed eval-t1 eval-t2 bench-api loadtest-mock loadtest-live

PY ?= python
CACHE ?= on
SCENARIO ?= s0
LOADTEST_COMPOSE = docker compose -f docker-compose.yml -f docker-compose.loadtest.yml

install:
	$(PY) -m pip install --index-url https://download.pytorch.org/whl/cpu -r requirements/torch-cpu.txt
	$(PY) -m pip install -e ".[dev]"

lint:
	ruff check .
	ruff format --check .

typecheck:
	mypy app

test-unit:
	pytest -m unit -q

test-int:
	pytest -m "integration and not slow" -q

test-all: test-unit test-int

smoke:
	PY=$(PY) bash scripts/smoke_phase1.sh

up:
	docker compose up -d --build

infra:
	docker compose up -d postgres redis minio minio-init

down:
	docker compose down

migrate:
	alembic upgrade head

logs:
	docker compose logs -f --tail=100

# Host processes against the compose infra (published ports). Run `make infra` first, not `make up`:
# the api container publishes the same port 8000.
dev-api:
	uvicorn app.main:app --reload --port 8000

dev-worker:
	celery -A app.worker.celery_app worker -Q ingestion -c 1 --loglevel=INFO

dev-beat:
	celery -A app.worker.celery_app beat --loglevel=INFO

seed:
	docker compose up -d && $(PY) scripts/seed_demo.py --mode mock

eval-t1:
	pytest -m tier1_eval -q

eval-t2:
	$(PY) -m evals.runner tier2

# Recreate the api with the load-test override; CACHE=on|off toggles CACHE_ENABLED.
bench-api:
	CACHE_ENABLED=$(if $(filter off,$(CACHE)),false,true) $(LOADTEST_COMPOSE) up -d --force-recreate --no-deps api

# SCENARIO names the CSV prefix (s0/s1/s2); the stack must run via docker-compose.loadtest.yml.
loadtest-mock:
	mkdir -p evals/reports/load
	locust -f loadtests/locustfile.py --headless -u 50 -r 10 -t 2m --host http://localhost:8000 --csv evals/reports/load/$(SCENARIO) --only-summary

loadtest-live:
	mkdir -p evals/reports/load
	LOADTEST_MODE=live locust -f loadtests/locustfile.py --headless -u 10 -r 2 -t 3m --host http://localhost:8000 --csv evals/reports/load/live_u10
