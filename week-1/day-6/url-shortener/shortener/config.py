"""Settings, read from environment variables so the same code runs locally, in tests and in Docker."""

import os

# Local development: the compose database, reached from this PC on port 15433.
# Inside Docker, compose.yaml sets DATABASE_URL to point at the `db` service instead.
DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://app:app_dev_password@127.0.0.1:15433/shortener"
)


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)


def base_url() -> str:
    """Where this shortener is reachable. Used to build short_url and to reject links to ourselves."""
    return os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")
