.PHONY: demo check
demo:
	docker compose up --build

check:
	python -m ruff check .
	python -m mypy
	python -m pytest
