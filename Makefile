.PHONY: install backend frontend test build

API_PORT ?= 8000

install:
	uv venv -p 3.12 .venv && uv pip install -p .venv/bin/python -r backend/requirements.txt
	cd frontend && npm install

backend:
	set -a; [ -f .env ] && . ./.env; set +a; .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port $(API_PORT)

frontend:
	cd frontend && API_PORT=$(API_PORT) npm run dev

test:
	.venv/bin/python -m pytest -q

build:
	cd frontend && npm run build
