import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_shifts.db")
os.environ.setdefault("OWNER_LOGIN", "owner")
os.environ.setdefault("OWNER_PASSWORD", "test-owner-pass")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("COOKIE_SECURE", "false")

import pytest
from fastapi.testclient import TestClient

from app.db import Base, engine, SessionLocal
from app.main import app
from app.models import Employee, Store
from app.security import hash_password

OWNER = {"login": "owner", "password": "test-owner-pass"}


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def seed():
    with SessionLocal() as db:
        s1 = Store(code="SHOP1", name="Первый", password_hash=hash_password("store-one"))
        s2 = Store(code="SHOP2", name="Второй", password_hash=hash_password("store-two"))
        db.add_all([s1, s2])
        db.flush()
        e1 = Employee(store_id=s1.id, full_name="Иванов", login="ivanov", password_hash=hash_password("employee-one"), role="cashier")
        e2 = Employee(store_id=s2.id, full_name="Петров", login="petrov", password_hash=hash_password("employee-two"), role="merchandiser")
        db.add_all([e1, e2])
        db.commit()
        return {"s1": s1.id, "s2": s2.id, "e1": e1.id, "e2": e2.id}


def make_client() -> TestClient:
    return TestClient(app)


def login(client: TestClient, login: str, password: str):
    return client.post("/login", data={"login": login, "password": password}, follow_redirects=False)


@pytest.fixture
def owner_client():
    c = make_client()
    assert login(c, OWNER["login"], OWNER["password"]).status_code == 200
    return c


@pytest.fixture
def store1_client(seed):
    c = make_client()
    assert login(c, "SHOP1", "store-one").status_code == 200
    return c


@pytest.fixture
def store2_client(seed):
    c = make_client()
    assert login(c, "SHOP2", "store-two").status_code == 200
    return c


@pytest.fixture
def anon_client():
    return make_client()
