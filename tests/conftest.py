"""Tests run against the real database, as the role production uses.

Start it with `scripts/db up` in the database repository. Each run works on its own
copy, so nothing you have locally is touched.
"""

import os
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from muevete_api.app import create_app
from muevete_api.settings import Settings

ADMIN = os.environ.get("TEST_DATABASE_URL", "postgresql://muevete:local@127.0.0.1:54329/muevete")
COPY = f"muevete_test_{os.getpid()}"


def admin(database: str) -> psycopg.Connection:
    return psycopg.connect(ADMIN, dbname=database, autocommit=True)


@pytest.fixture(scope="session")
def database() -> Iterator[str]:
    with admin("postgres") as conn:
        conn.execute(f"create database {COPY} template muevete")
        try:
            yield COPY
        finally:
            conn.execute(f"drop database {COPY} with (force)")


@pytest.fixture
def settings(database: str) -> Iterator[Settings]:
    url = psycopg.conninfo.make_conninfo(ADMIN, dbname=database, options="-c role=muevete_api")
    yield Settings(_env_file=None, database_url=url, contributor_secret="t" * 32)
    with admin(database) as conn:
        conn.execute("truncate live.report, live.ride, live.alert")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as c:
        yield c
