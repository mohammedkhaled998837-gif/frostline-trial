.PHONY: install test lint typecheck check coverage clean

install:
	python -m pip install -e ".[dev]"

test:
	python -m pytest

lint:
	ruff check src tests
	ruff format --check src tests

typecheck:
	mypy

coverage:
	python -m pytest --cov --cov-report=term-missing

check: lint typecheck coverage

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage
	find src tests -name __pycache__ -type d -prune -exec rm -rf {} +
