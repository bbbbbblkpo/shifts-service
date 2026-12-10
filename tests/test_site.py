from datetime import date
from pathlib import Path

import pytest

from sqlalchemy import select

from app.db import SessionLocal
from app.main import app
from app.models import LedgerEntry, Shift


def test_payroll_pdf_uses_project_fonts(store1_client):
    fonts_dir = Path(__file__).parents[1] / "app" / "static" / "fonts"
    if not all((fonts_dir / name).is_file() for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf")):
        pytest.skip("проектные шрифты DejaVu не найдены")
    response = store1_client.get("/store/payroll/report.pdf")
    assert response.status_code == 200
    assert response.content.startswith(b"%PDF")


def test_wrong_password_rejected(anon_client, seed):
    assert anon_client.post("/login", data={"login": "SHOP1", "password": "wrong-pass"}).status_code == 401


def test_cyrillic_login_returns_json_401(anon_client):
    response = anon_client.post("/login", data={"login": "Айгерим", "password": "any-pass"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Неверный логин или пароль"


def test_owner_login_returns_owner_redirect(anon_client):
    r = anon_client.post("/login", data={"login": "owner", "password": "test-owner-pass"})
    assert r.status_code == 200 and r.json()["role"] == "owner"


def test_store_login_by_code(anon_client, seed):
    assert anon_client.post("/login", data={"login": "SHOP1", "password": "store-one"}).json()["role"] == "store"


def test_employee_login_by_personal_login(anon_client, seed):
    assert anon_client.post("/login", data={"login": "ivanov", "password": "employee-one"}).json()["role"] == "employee"


def test_deactivated_employee_cannot_login(anon_client, seed, owner_client):
    owner_client.post(f"/api/owner/employees/{seed['e1']}/deactivate")
    assert anon_client.post("/login", data={"login": "ivanov", "password": "employee-one"}).status_code == 401


def test_anonymous_cannot_open_owner_pages(anon_client):
    r = anon_client.get("/owner/stores", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_store_cannot_open_owner_api(store1_client):
    assert store1_client.get("/api/owner/stores").status_code == 403


def test_owner_cannot_open_store_page(owner_client):
    assert owner_client.get("/store/shifts", follow_redirects=False).status_code == 303


def test_store_cannot_see_other_store_employees(store1_client, seed):
    ids = {e["id"] for e in store1_client.get("/api/store/employees").json()}
    assert seed["e1"] in ids and seed["e2"] not in ids


def test_store_cannot_assign_employee_from_other_store(store1_client, seed):
    r = store1_client.put("/api/store/shifts", json={"day": "2026-12-08", "slot": "day", "employee_id": seed["e2"]})
    assert r.status_code == 404


def test_store_cannot_add_ledger_for_other_store_employee(store1_client, seed):
    r = store1_client.post("/api/store/ledger", json={"employee_id": seed["e2"], "entry_date": "2026-12-08", "kind": "debt", "amount": 100, "comment": ""})
    assert r.status_code == 404
    with SessionLocal() as db:
        assert db.scalars(select(LedgerEntry)).all() == []


def test_store_shifts_do_not_leak_to_other_store(store1_client, store2_client, seed):
    store1_client.put("/api/store/shifts", json={"day": "2026-12-08", "slot": "day", "employee_id": seed["e1"]})
    assert store2_client.get("/api/store/shifts?start=2026-12-07&days=7").json() == []


def test_invalid_slot_rejected(store1_client):
    assert store1_client.put("/api/store/shifts", json={"day": "2026-12-08", "slot": "evening", "employee_id": None}).status_code == 422


def test_ledger_rejects_non_positive_amount(store1_client, seed):
    assert store1_client.post("/api/store/ledger", json={"employee_id": seed["e1"], "entry_date": "2026-12-08", "kind": "debt", "amount": 0, "comment": ""}).status_code == 422


def test_ledger_rejects_unknown_kind(store1_client, seed):
    assert store1_client.post("/api/store/ledger", json={"employee_id": seed["e1"], "entry_date": "2026-12-08", "kind": "bonus", "amount": 100, "comment": ""}).status_code == 422


def test_duplicate_store_code_rejected(owner_client, seed):
    r = owner_client.post("/api/owner/stores", json={"code": "SHOP1", "name": "Дубль", "password": "store-pass"})
    assert r.status_code == 409


def test_duplicate_employee_login_rejected(owner_client, seed):
    r = owner_client.post("/api/owner/employees", json={"store_id": seed["s1"], "full_name": "Копия", "login": "ivanov", "password": "employee-pass", "role": "cashier"})
    assert r.status_code == 409


def test_deactivate_unknown_employee_returns_404(owner_client):
    assert owner_client.post("/api/owner/employees/9999/deactivate").status_code == 404


def test_ledger_total_visible_to_store_matches_entries(store1_client, seed):
    for kind, amount in [("debt", 1500), ("advance", 5000)]:
        store1_client.post("/api/store/ledger", json={"employee_id": seed["e1"], "entry_date": "2026-12-08", "kind": kind, "amount": amount, "comment": ""})
    data = store1_client.get("/api/store/ledger?week=2026-12-08").json()
    assert data["deductions"][str(seed["e1"])] == -6500


def test_ledger_entries_outside_week_not_counted(store1_client, seed):
    store1_client.post("/api/store/ledger", json={"employee_id": seed["e1"], "entry_date": "2026-12-01", "kind": "debt", "amount": 900, "comment": ""})
    assert store1_client.get("/api/store/ledger?week=2026-12-08").json()["deductions"] == {}


def test_night_shift_stored_under_start_date(store1_client, seed):
    store1_client.put("/api/store/shifts", json={"day": "2026-12-08", "slot": "night", "employee_id": seed["e1"]})
    with SessionLocal() as db:
        shift = db.scalar(select(Shift).where(Shift.slot == "night"))
        assert shift.day == date(2026, 12, 8)


def test_employee_shift_page_uses_assignments(anon_client, store1_client, seed):
    tomorrow = date.today()
    r = store1_client.put("/api/store/shifts", json={"day": tomorrow.isoformat(), "slot": "day", "role": "cashier", "employee_id": seed["e1"]})
    assert r.status_code == 200
    assert anon_client.post("/login", data={"login": "ivanov", "password": "employee-one"}).status_code == 200
    page = anon_client.get("/employee/me")
    assert page.status_code == 200 and tomorrow.strftime("%d.%m.%Y") in page.text


def test_employee_schedule_shows_colleagues_same_store_and_not_other_store(anon_client, store1_client, store2_client, seed):
    created = store1_client.post("/store/employees", data={"full_name": "Коллега", "login": "colleague", "password": "colleague-pass", "role": "merchandiser"}, follow_redirects=False)
    assert created.status_code == 303
    with SessionLocal() as db:
        colleague = db.scalar(select(__import__("app.models", fromlist=["Employee"]).Employee).where(__import__("app.models", fromlist=["Employee"]).Employee.login == "colleague"))
    assert store1_client.put("/api/store/shifts", json={"day": "2026-12-08", "slot": "day", "role": "merchandiser", "employee_id": colleague.id}).status_code == 200
    assert store2_client.put("/api/store/shifts", json={"day": "2026-12-08", "slot": "day", "role": "merchandiser", "employee_id": seed["e2"]}).status_code == 200
    assert anon_client.post("/login", data={"login": "ivanov", "password": "employee-one"}).status_code == 200
    page = anon_client.get("/employee/schedule?start=2026-12-08")
    assert page.status_code == 200 and "Коллега" in page.text and "Петров" not in page.text


def test_anonymous_cannot_open_employee_schedule(anon_client):
    assert anon_client.get("/employee/schedule", follow_redirects=False).status_code == 303


def test_store_role_cannot_open_employee_schedule(store1_client):
    assert store1_client.get("/employee/schedule", follow_redirects=False).status_code == 303


def test_payroll_payout_equals_shifts_times_rate_minus_debts_and_advances(store1_client, seed):
    assert store1_client.post("/store/payroll/rate", data={"rate": 7000, "week": "2026-12-07"}, follow_redirects=False).status_code == 303
    assert store1_client.put("/api/store/shifts", json={"day": "2026-12-08", "slot": "day", "role": "cashier", "employee_id": seed["e1"]}).status_code == 200
    for kind, amount in (("advance", 1000), ("debt", 500)):
        assert store1_client.post("/api/store/ledger", json={"employee_id": seed["e1"], "entry_date": "2026-12-08", "kind": kind, "amount": amount, "comment": ""}).status_code == 201
    page = store1_client.get("/store/payroll?week=2026-12-08")
    assert "5500" in page.text


def test_written_off_entry_excluded_from_payroll_and_deductions(store1_client, seed):
    created = store1_client.post("/api/store/ledger", json={"employee_id": seed["e1"], "entry_date": "2026-12-08", "kind": "debt", "amount": 1000, "comment": ""}).json()
    store1_client.post(f"/store/ledger/{created['id']}/write-off?week=2026-12-08")
    assert store1_client.get("/api/store/ledger?week=2026-12-08").json()["deductions"] == {}


def test_write_off_can_be_reversed(store1_client, seed):
    created = store1_client.post("/api/store/ledger", json={"employee_id": seed["e1"], "entry_date": "2026-12-08", "kind": "debt", "amount": 1000, "comment": ""}).json()
    store1_client.post(f"/store/ledger/{created['id']}/write-off?week=2026-12-08")
    store1_client.post(f"/store/ledger/{created['id']}/write-off?week=2026-12-08")
    assert store1_client.get("/api/store/ledger?week=2026-12-08").json()["deductions"][str(seed["e1"])] == -1000


def test_delete_ledger_entry_removes_it_from_payroll(store1_client, seed):
    created = store1_client.post("/api/store/ledger", json={"employee_id": seed["e1"], "entry_date": "2026-12-08", "kind": "debt", "amount": 1000, "comment": ""}).json()
    store1_client.post(f"/store/ledger/{created['id']}/delete?week=2026-12-08")
    with SessionLocal() as db:
        assert db.scalar(select(LedgerEntry).where(LedgerEntry.id == created["id"])) is None
    assert store1_client.get("/api/store/ledger?week=2026-12-08").json()["deductions"] == {}


def test_disabled_store_account_cannot_login_or_access(owner_client, store1_client, anon_client, seed):
    owner_client.post(f"/owner/stores/{seed['s1']}/toggle")
    assert anon_client.post("/login", data={"login": "SHOP1", "password": "store-one"}).status_code == 401
    assert store1_client.get("/store/shifts", follow_redirects=False).status_code == 303


def test_disabled_store_account_can_be_reenabled(owner_client, anon_client, seed):
    owner_client.post(f"/owner/stores/{seed['s1']}/toggle")
    owner_client.post(f"/owner/stores/{seed['s1']}/toggle")
    assert anon_client.post("/login", data={"login": "SHOP1", "password": "store-one"}).status_code == 200


def test_store_can_create_own_employee_and_it_is_scoped_to_store(store1_client, store2_client, seed):
    response = store1_client.post("/store/employees", data={"full_name": "Новый", "login": "new-user", "password": "new-user-pass", "role": "cashier"}, follow_redirects=False)
    assert response.status_code == 303
    with SessionLocal() as db:
        created = db.scalar(select(__import__("app.models", fromlist=["Employee"]).Employee).where(__import__("app.models", fromlist=["Employee"]).Employee.login == "new-user"))
        assert created.store_id == seed["s1"]
    assert any(row["full_name"] == "Новый" for row in store1_client.get("/api/store/employees").json())
    assert all(row["full_name"] != "Новый" for row in store2_client.get("/api/store/employees").json())


def test_logins_are_unique_across_account_types(owner_client, store1_client, seed):
    assert owner_client.post("/api/owner/employees", json={"store_id": seed["s1"], "full_name": "X", "login": "SHOP1", "password": "employee-pass", "role": "cashier"}).status_code == 409
    assert owner_client.post("/api/owner/employees", json={"store_id": seed["s1"], "full_name": "X", "login": "owner", "password": "employee-pass", "role": "cashier"}).status_code == 409
    assert owner_client.post("/api/owner/stores", json={"code": "ivanov", "name": "X", "password": "store-pass"}).status_code == 409
    assert store1_client.post("/store/employees", data={"full_name": "X", "login": "ivanov", "password": "employee-pass", "role": "cashier"}, follow_redirects=False).status_code == 303


def test_short_passwords_rejected_for_owner_and_store(owner_client, store1_client, seed):
    assert owner_client.post("/api/owner/stores", json={"code": "NEW", "name": "X", "password": "short"}).status_code == 422
    assert owner_client.post("/api/owner/employees", json={"store_id": seed["s1"], "full_name": "X", "login": "new-login", "password": "short", "role": "cashier"}).status_code == 422
    response = store1_client.post("/store/employees", data={"full_name": "X", "login": "new-login-2", "password": "short", "role": "cashier"}, follow_redirects=False)
    assert response.status_code == 303 and "%D0%9F%D0%B0%D1%80%D0%BE%D0%BB%D1%8C" in response.headers["location"]


def test_owner_cannot_open_store_payroll(owner_client):
    assert owner_client.get("/store/payroll", follow_redirects=False).status_code == 303
    assert owner_client.get("/store/payroll/report.pdf", follow_redirects=False).status_code == 303


def test_logged_in_root_redirects_to_role(owner_client):
    response = owner_client.get("/", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/owner/stores"


def test_session_cookie_configuration():
    options = app.user_middleware[0].kwargs
    assert options["max_age"] == 7 * 24 * 60 * 60
    assert options["https_only"] is False
