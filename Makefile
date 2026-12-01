# Dev tasks. Lab operations are in scripts/lab (run "lab help").
SHELL := bash
export PATH := $(CURDIR)/.venv/bin:$(PATH)

.PHONY: lint test

lint:
	ansible-lint
	shellcheck bootstrap/*.sh scripts/*.sh
	tofu fmt -check -recursive tofu
	tofu -chdir=tofu validate

test:
	python -m unittest discover -s tests -t .
