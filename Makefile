PYTHON ?= /usr/bin/python3
PYTHONPATH := src

.PHONY: catalog config test grcc check regenerate deepseek-live deepseek-suite block-index

catalog:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m gnu_radio_agent_stage0.cli validate-catalog catalog --schemas schemas

config:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m gnu_radio_agent_stage0.cli validate-config

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -v

grcc:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest tests.test_assets.AssetTests.test_reference_graphs_compile_with_local_grcc -v

check: catalog config test

regenerate:
	$(PYTHON) tools/generate_stage0_assets.py
	$(PYTHON) tools/generate_reference_grc.py

deepseek-live:
	PYTHONPATH=$(PYTHONPATH) RUN_DEEPSEEK_LIVE_TESTS=1 $(PYTHON) -m unittest tests.test_deepseek_live -v

deepseek-suite:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m gnu_radio_agent_stage0.cli agent-suite

block-index:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m gnu_radio_block_search build-index
