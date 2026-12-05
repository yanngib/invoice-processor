.PHONY: secrets up down test eval data
secrets:
	python scripts/make_secrets.py
up: secrets
	docker compose up --build
down:
	docker compose down
test:
	docker compose --profile test run --rm tests
eval:
	docker compose --profile test run --rm evals
data:
	python scripts/generate_data.py
