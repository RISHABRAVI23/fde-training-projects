# One image, two jobs: the API (default command) and the worker (command overridden in compose).

# ---- stage 1: build the virtualenv (pip, build tools and caches stay behind in this stage) ----
FROM python:3.14-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
COPY requirements.txt /tmp/requirements.txt
# requirements.txt also lists the test and lint tools; the running app does not need them
RUN grep -vE '^(pytest|ruff|mypy)==' /tmp/requirements.txt > /tmp/runtime.txt \
 && /opt/venv/bin/pip install -r /tmp/runtime.txt

# ---- stage 2: what actually runs ----
FROM python:3.14-slim-bookworm
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# a fixed, non-root user: a bug in the app must not mean root inside the container
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir /exports && chown app /exports
COPY --from=build /opt/venv /opt/venv
WORKDIR /srv/app
COPY alembic.ini ./
COPY migrations ./migrations
COPY notes_api ./notes_api
USER app
EXPOSE 8000
# slim has no curl, so the check uses Python. It asks /health/live: "is the process up?".
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2).status == 200 else 1)"]
# exec form (a JSON list): uvicorn is PID 1 and receives SIGTERM itself, so it can shut down gracefully
CMD ["uvicorn", "notes_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
