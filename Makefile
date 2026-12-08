UV ?= uv
export UV_CACHE_DIR := $(CURDIR)/.cache/uv
PYTHON ?= $(UV) run --locked python
PYTHONPATH := src

.PHONY: sync check-dsp-runtime test check block-index environment-scan web desktop desktop-install desktop-assets frontend-check

sync:
	$(UV) venv --python /usr/bin/python3 --system-site-packages --allow-existing .venv
	$(UV) sync --locked

check-dsp-runtime:
	.venv/bin/python -B scripts/check_dsp_runtime.py

web:
	$(UV) run --locked gra-web

desktop: desktop-assets
	.venv/bin/python -m gnu_radio_web.desktop

desktop-install: desktop-assets
	.venv/bin/python -m gnu_radio_web.desktop --install-launcher

desktop-assets:
	@test -f frontend/dist/index.html && test -d frontend/dist/assets || pnpm --dir frontend build

frontend-check:
	cd frontend && pnpm test && pnpm build

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -v

check: test

block-index:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m gnu_radio_block_search build-index

environment-scan:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m gnu_radio_environment scan

OPENCODE ?= .cache/tools/opencode-v1.18.31/opencode
.PHONY: opencode
opencode:
	OPENCODE_ENABLE_QUESTION_TOOL=1 OPENCODE_ENABLE_EXA=1 XDG_DATA_HOME=$(CURDIR)/.cache/opencode-data XDG_STATE_HOME=$(CURDIR)/.cache/opencode-state XDG_CACHE_HOME=$(CURDIR)/.cache/opencode-cache $(OPENCODE) serve --hostname 127.0.0.1 --port 4096
