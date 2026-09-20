PYTHON ?= /usr/bin/python3
PYTHONPATH := src

.PHONY: test check block-index environment-scan

test:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -v

check: test

block-index:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m gnu_radio_block_search build-index

environment-scan:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m gnu_radio_environment scan
