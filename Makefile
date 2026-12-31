PYTHON ?= $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3; fi)

.PHONY: help demo build test test-go test-py test-js test-ui lint eval

help:
	@echo "Qareen developer commands:"
	@echo "  make demo     Seed synthetic data, print admin token, and launch dashboard on :2846"
	@echo "  make build    Build the Go collector & CLI binary (./qareen)"
	@echo "  make test     Run Go (-race), Python (pytest), and Node extension tests"
	@echo "  make test-ui  Run Playwright headless Chromium dashboard smoke test"
	@echo "  make lint     Run go vet, ruff check/format, and JS syntax checks"
	@echo "  make eval     Run synthetic 10k scale + hybrid retrieval ablation benchmarks"

demo:
	$(PYTHON) scripts/run_demo.py

build:
	go build -trimpath -o qareen .

test-go:
	go test -race ./...

test-py:
	$(PYTHON) -m pytest -q

test-js:
	node --test extension/test_content.test.js

test: test-go test-py test-js

test-ui:
	QAREEN_TEST_PYTHON=$(PYTHON) npm run test:ui

lint:
	go vet ./...
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .
	node --check dashboard/app.js && node --check extension/content.js && node --check extension/background.js

eval:
	$(PYTHON) scripts/evaluate.py --events 10000
	$(PYTHON) scripts/evaluate.py --ablation
