"""Fixtures wiring the fake connection into domain and API tests."""
from types import SimpleNamespace

import pytest

from core.passwords import encode_password
from domain.seed import seed
from fakedb import FakeConn, connect, fake_transaction


@pytest.fixture()
def connection():
    db = connect()
    yield db
    db.close()


@pytest.fixture()
def conn(connection):
    return FakeConn(connection)


@pytest.fixture()
def seeded(conn):
    for role in ("admin", "operator", "viewer"):
        conn.execute(
            "INSERT INTO users(username,password,role) VALUES (%s,%s,%s)",
            (role, encode_password(f"{role}-wangxu-demo"), role),
        )
    seed(conn)
    return conn


@pytest.fixture()
def api(connection, seeded, monkeypatch):
    from core import access, audit, auth_routes, jobs
    from domain import catalog_routes, release_routes, review_routes, training_routes

    def transaction():
        return fake_transaction(connection)

    for module in (access, audit, auth_routes, jobs, catalog_routes,
                   release_routes, review_routes, training_routes):
        monkeypatch.setattr(module, "transaction", transaction)

    from fastapi.testclient import TestClient
    from main import app
    return SimpleNamespace(http=TestClient(app), conn=seeded)
