# The api image: Python + the app. The database runs in its own container (compose.yaml).
FROM python:3.14-slim

# Don't write .pyc files; print logs immediately instead of buffering them.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first: this layer is cached and only rebuilt when requirements.txt changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini .
COPY migrations ./migrations
COPY shortener ./shortener

# Don't run as root inside the container.
RUN useradd --create-home appuser
USER appuser

EXPOSE 8000

# Bring the schema up to date, then start the server. `exec` makes uvicorn the main process,
# so `docker compose stop` reaches it directly and it shuts down cleanly.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn shortener.main:app --host 0.0.0.0 --port 8000"]
