# syntax=docker/dockerfile:1
# ---- runtime image: API (FastAPI + LangGraph pipeline) -------------------------------------
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src IG_DB_PATH=/var/lib/invoiceguard/invoiceguard.db IG_CHECKPOINT_PATH=/var/lib/invoiceguard/checkpoints.db
# non-root, no login shell
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p /var/lib/invoiceguard && chown app:app /var/lib/invoiceguard
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY src ./src
COPY config ./config
COPY data ./data

FROM base AS runtime
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"
CMD ["uvicorn", "invoiceguard.api.main:get_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

# ---- test image: pytest + console deps (used by `docker compose --profile test run tests`) ----
FROM base AS test
COPY requirements-console.txt requirements-dev.txt ./
RUN pip install -r requirements-dev.txt
COPY console ./console
COPY tests ./tests
COPY scripts ./scripts
COPY pytest.ini .
USER app
ENV IG_DB_PATH=/tmp/test.db IG_CHECKPOINT_PATH=/tmp/test-cp.db
CMD ["pytest"]
