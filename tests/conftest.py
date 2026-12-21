"""Shared fixtures."""

from __future__ import annotations

import os
import uuid
from urllib.parse import quote

import pytest

from casefile.store import DATABASE_URL_ENV

DB_URL = os.environ.get(DATABASE_URL_ENV)


@pytest.fixture
def pg_url():
    """A Postgres URL scoped to a fresh schema, dropped after the test.

    Skipped without ``CASEFILE_DATABASE_URL`` (CI sets it; locally ``make db`` then
    ``make test-db``). Each test gets its own schema, so tests never see each other's rows.
    """
    if not DB_URL:
        pytest.skip(f"needs {DATABASE_URL_ENV} (run `make db`, then `make test-db`)")
    import psycopg

    schema = f"test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(DB_URL, autocommit=True) as admin:
        admin.execute(f"create schema {schema}")
        sep = "&" if "?" in DB_URL else "?"
        try:
            yield f"{DB_URL}{sep}options={quote(f'-c search_path={schema}')}"
        finally:
            admin.execute(f"drop schema {schema} cascade")
