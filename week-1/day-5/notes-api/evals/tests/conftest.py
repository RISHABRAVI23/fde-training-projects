"""The database tests need Postgres and the migrated `notes_eval` database (evals/README.md).

They empty it, exactly as a real run does, so do not run them during an eval run.
"""

import os
from collections.abc import Iterator

import pytest
from notes_api.db import make_engine, make_session_factory
from sqlalchemy.orm import Session

# the local practice password from ../compose.yaml, as in tests/helpers.py
EVAL_DATABASE_URL = os.environ.get(
    "EVAL_DATABASE_URL",
    "postgresql+psycopg://app:app_dev_password@127.0.0.1:15432/notes_eval",
)


@pytest.fixture
def session() -> Iterator[Session]:
    engine = make_engine(EVAL_DATABASE_URL)
    with make_session_factory(engine)() as s:
        yield s
    engine.dispose()
