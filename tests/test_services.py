from datetime import date

import pytest
from sqlalchemy import select

from app.db import Base, SessionLocal, engine, normalize_database_url
from app.models import LedgerEntry, Shift, ShiftAssignment
from app.security import hash_password, verify_password
from app.services import assign_role, week_start, week_totals


@pytest.fixture
def db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as session:
        yield session


def test_week_start_is_monday_for_every_weekday():
    monday = date(2026, 12, 7)
    for offset in range(7):
        assert week_start(date.fromordinal(monday.toordinal() + offset)) == monday


def test_week_totals_both_kinds_subtract_and_group_by_employee():
    entries = [LedgerEntry(employee_id=1, amount=1500, kind="debt"), LedgerEntry(employee_id=1, amount=5000, kind="advance"), LedgerEntry(employee_id=2, amount=700, kind="debt")]
    assert week_totals(entries) == {1: -6500, 2: -700}


def test_week_totals_empty_is_empty():
    assert week_totals([]) == {}


def test_password_hash_roundtrip_and_salt_differs():
    a = hash_password("secret")
    b = hash_password("secret")
    assert a != b
    assert verify_password("secret", a)
    assert not verify_password("wrong", a)


def test_verify_password_rejects_malformed_hash():
    assert not verify_password("x", "not-a-hash")
    assert not verify_password("x", "md5$1$aa$bb")


def test_assign_creates_then_updates_without_duplicates(db):
    from app.models import Employee, Store
    store = Store(code="T", name="T", password_hash="x")
    db.add(store); db.flush()
    emp = Employee(store_id=store.id, full_name="A", login="a", password_hash="x", role="cashier")
    db.add(emp); db.commit()
    assign_role(db, store.id, date(2026, 12, 8), "day", "cashier", emp.id)
    assign_role(db, store.id, date(2026, 12, 8), "day", "cashier", None)
    rows = db.scalars(select(Shift).where(Shift.store_id == store.id)).all()
    assert len(rows) == 1
    assert db.scalars(select(ShiftAssignment).where(ShiftAssignment.shift_id == rows[0].id)).all() == []


def test_same_employee_can_work_consecutive_shifts(db):
    from app.models import Employee, Store
    store = Store(code="T", name="T", password_hash="x")
    db.add(store); db.flush()
    emp = Employee(store_id=store.id, full_name="A", login="a", password_hash="x", role="cashier")
    db.add(emp); db.commit()
    assign_role(db, store.id, date(2026, 12, 8), "day", "cashier", emp.id)
    assign_role(db, store.id, date(2026, 12, 8), "night", "cashier", emp.id)
    assign_role(db, store.id, date(2026, 12, 9), "day", "cashier", emp.id)
    count = len(db.scalars(select(ShiftAssignment).where(ShiftAssignment.employee_id == emp.id)).all())
    assert count == 3


def test_assign_role_allows_employee_to_cover_another_role(db):
    from app.models import Employee, Store
    store = Store(code="ROLE", name="Role", password_hash="x")
    db.add(store); db.flush()
    emp = Employee(store_id=store.id, full_name="Мерч", login="merch", password_hash="x", role="merchandiser")
    db.add(emp); db.commit()
    assign_role(db, store.id, date(2026, 12, 8), "day", "cashier", emp.id)
    assert db.scalar(select(ShiftAssignment).where(ShiftAssignment.employee_id == emp.id)) is not None


def test_universal_employee_can_work_different_roles_on_different_days(db):
    from app.models import Employee, Store
    store = Store(code="UNIV", name="Universal", password_hash="x")
    db.add(store); db.flush()
    emp = Employee(store_id=store.id, full_name="Универсал", login="univ", password_hash="x", role="cashier")
    db.add(emp); db.commit()
    assign_role(db, store.id, date(2026, 12, 8), "day", "cashier", emp.id)
    assign_role(db, store.id, date(2026, 12, 9), "night", "merchandiser", emp.id)
    roles = db.scalars(select(ShiftAssignment).where(ShiftAssignment.employee_id == emp.id).order_by(ShiftAssignment.id)).all()
    assert [role.role for role in roles] == ["cashier", "merchandiser"]


def test_assign_role_rejects_same_employee_on_second_role(db):
    from app.models import Employee, Store
    store = Store(code="DUP", name="Dup", password_hash="x")
    db.add(store); db.flush()
    emp = Employee(store_id=store.id, full_name="Кассир", login="cash", password_hash="x", role="cashier")
    db.add(emp); db.commit()
    assign_role(db, store.id, date(2026, 12, 8), "day", "cashier", emp.id)
    with pytest.raises(ValueError, match="другую роль"):
        assign_role(db, store.id, date(2026, 12, 8), "day", "merchandiser", emp.id)


def test_assign_role_accepts_matching_role(db):
    from app.models import Employee, Store
    store = Store(code="OK", name="Ok", password_hash="x")
    db.add(store); db.flush()
    emp = Employee(store_id=store.id, full_name="Кассир", login="okcash", password_hash="x", role="cashier")
    db.add(emp); db.commit()
    assign_role(db, store.id, date(2026, 12, 8), "day", "cashier", emp.id)
    assert db.scalar(select(ShiftAssignment).where(ShiftAssignment.employee_id == emp.id)) is not None
def test_normalize_database_url():
    assert normalize_database_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("sqlite:///./shifts.db") == "sqlite:///./shifts.db"

