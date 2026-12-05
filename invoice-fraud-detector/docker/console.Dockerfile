# syntax=docker/dockerfile:1
# ---- Streamlit console: an API client only (no DB access, no secrets except the user's session token) ----
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp STREAMLIT_BROWSER_GATHER_USAGE_STATS=false STREAMLIT_SERVER_HEADLESS=true
RUN useradd --uid 10002 --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
COPY requirements-console.txt .
RUN pip install -r requirements-console.txt
COPY console ./console
WORKDIR /app/console
USER app
EXPOSE 8501
HEALTHCHECK --interval=15s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=2).status == 200 else 1)"
CMD ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0"]
