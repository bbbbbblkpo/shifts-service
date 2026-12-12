from __future__ import annotations

import hmac
import os
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from .db import get_db, initialize_database
from .models import LEDGER_KINDS, ROLES, SLOTS, Employee, LedgerEntry, Shift, ShiftAssignment, Store
from .security import hash_password, verify_password
from .services import assign_role, login_is_taken, validate_password, week_start, week_totals

OWNER_LOGIN = os.getenv("OWNER_LOGIN", "owner")
OWNER_PASSWORD = os.getenv("OWNER_PASSWORD")
SECRET_KEY = os.getenv("SECRET_KEY")
if not OWNER_PASSWORD or not SECRET_KEY:
    raise RuntimeError("Задайте переменные окружения OWNER_PASSWORD и SECRET_KEY")


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    yield


app = FastAPI(title="Shifts service", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
cookie_secure = os.getenv("COOKIE_SECURE", "true").lower() not in {"false", "0"}
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, same_site="lax", https_only=cookie_secure, max_age=7 * 24 * 60 * 60)
ROUTE_BY_ROLE = {"owner": "/owner/stores", "store": "/store/shifts", "employee": "/employee/me"}


def authenticate(db: Session, login: str, password: str):
    if hmac.compare_digest(login.encode("utf-8"), OWNER_LOGIN.encode("utf-8")) and hmac.compare_digest(password.encode("utf-8"), OWNER_PASSWORD.encode("utf-8")):
        return "owner", 0
    store = db.scalar(select(Store).where(Store.code == login, Store.is_active.is_(True)))
    if store and verify_password(password, store.password_hash):
        return "store", store.id
    employee = db.scalar(select(Employee).where(Employee.login == login, Employee.is_active.is_(True)))
    if employee and verify_password(password, employee.password_hash):
        return "employee", employee.id
    return None


def require(role: str):
    def dependency(request: Request, db: Session = Depends(get_db)):
        if request.session.get("role") != role:
            raise HTTPException(status_code=403, detail="Недостаточно прав")
        if role == "store":
            store = db.get(Store, request.session.get("id"))
            if store is None or not store.is_active:
                request.session.clear()
                raise HTTPException(status_code=403, detail="Аккаунт администратора отключён")
        return request.session
    return dependency


@app.post("/login")
def login(request: Request, login: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    result = authenticate(db, login.strip(), password)
    if result is None:
        raise HTTPException(status_code=401, detail="Неверный логин или пароль")
    role, subject_id = result
    request.session.clear()
    request.session.update({"role": role, "id": subject_id})
    return {"role": role, "redirect": ROUTE_BY_ROLE[role]}


class StoreIn(BaseModel):
    code: str
    name: str
    password: str


class EmployeeIn(BaseModel):
    store_id: int
    full_name: str
    login: str
    password: str
    role: Optional[str] = "cashier"


@app.get("/api/owner/stores")
def api_list_stores(_=Depends(require("owner")), db: Session = Depends(get_db)):
    return [{"id": s.id, "code": s.code, "name": s.name, "is_active": s.is_active} for s in db.scalars(select(Store).order_by(Store.id)).all()]


@app.post("/api/owner/stores", status_code=201)
def api_create_store(data: StoreIn, _=Depends(require("owner")), db: Session = Depends(get_db)):
    code = data.code.strip()
    if login_is_taken(db, code): raise HTTPException(409, "Этот логин уже занят")
    try: validate_password(data.password)
    except ValueError as exc: raise HTTPException(422, str(exc)) from exc
    store = Store(code=code, name=data.name.strip(), password_hash=hash_password(data.password))
    db.add(store); db.commit(); db.refresh(store)
    return {"id": store.id, "code": store.code}


@app.post("/api/owner/employees", status_code=201)
def api_create_employee(data: EmployeeIn, _=Depends(require("owner")), db: Session = Depends(get_db)):
    if data.role not in ROLES: raise HTTPException(422, f"Роль должна быть одной из {ROLES}")
    if db.get(Store, data.store_id) is None: raise HTTPException(404, "Магазин не найден")
    login = data.login.strip()
    if login_is_taken(db, login): raise HTTPException(409, "Этот логин уже занят")
    try: validate_password(data.password)
    except ValueError as exc: raise HTTPException(422, str(exc)) from exc
    employee = Employee(store_id=data.store_id, full_name=data.full_name.strip(), login=login, password_hash=hash_password(data.password), role=data.role)
    db.add(employee); db.commit(); db.refresh(employee)
    return {"id": employee.id, "login": employee.login}


@app.post("/api/owner/employees/{employee_id}/deactivate")
def api_deactivate_employee(employee_id: int, _=Depends(require("owner")), db: Session = Depends(get_db)):
    employee = db.get(Employee, employee_id)
    if employee is None: raise HTTPException(404, "Сотрудник не найден")
    employee.is_active = False; db.commit()
    return {"id": employee.id, "is_active": False}


class ShiftAssignIn(BaseModel):
    day: date
    slot: str
    role: Optional[str] = "cashier"
    employee_id: Optional[int] = None


class LedgerIn(BaseModel):
    employee_id: int
    entry_date: date
    kind: str
    amount: int
    comment: str = ""


def store_employee(db: Session, store_id: int, employee_id: int):
    employee = db.get(Employee, employee_id)
    if employee is None or employee.store_id != store_id or not employee.is_active:
        raise HTTPException(404, "Сотрудник не найден в этом магазине")
    return employee


@app.get("/api/store/employees")
def api_store_employees(session=Depends(require("store")), db: Session = Depends(get_db)):
    return [{"id": e.id, "full_name": e.full_name, "role": e.role} for e in db.scalars(select(Employee).where(Employee.store_id == session["id"], Employee.is_active.is_(True))).all()]


@app.get("/api/store/shifts")
def api_store_shifts(start: Optional[date] = None, days: int = 7, session=Depends(require("store")), db: Session = Depends(get_db)):
    start = week_start(start or date.today()); end = start + timedelta(days=days - 1)
    shifts = db.scalars(select(Shift).where(Shift.store_id == session["id"], Shift.day >= start, Shift.day <= end).order_by(Shift.day, Shift.slot)).all()
    result = []
    for shift in shifts:
        assignments = db.scalars(select(ShiftAssignment).where(ShiftAssignment.shift_id == shift.id)).all()
        result.extend({"day": shift.day, "slot": shift.slot, "role": a.role, "employee_id": a.employee_id} for a in assignments)
    return result


@app.put("/api/store/shifts")
def api_set_shift(data: ShiftAssignIn, session=Depends(require("store")), db: Session = Depends(get_db)):
    if data.slot not in SLOTS: raise HTTPException(422, f"Слот должен быть одним из {SLOTS}")
    if data.role not in ROLES: raise HTTPException(422, f"Роль должна быть одной из {ROLES}")
    if data.employee_id is not None: store_employee(db, session["id"], data.employee_id)
    try:
        assign_role(db, session["id"], data.day, data.slot, data.role, data.employee_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"day": data.day, "slot": data.slot, "role": data.role, "employee_id": data.employee_id}


@app.get("/api/store/ledger")
def api_store_ledger(week: Optional[date] = None, session=Depends(require("store")), db: Session = Depends(get_db)):
    ws = week_start(week or date.today())
    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.store_id == session["id"], LedgerEntry.week_start == ws).order_by(LedgerEntry.entry_date)).all()
    return {"week_start": ws, "entries": [{"id": e.id, "employee_id": e.employee_id, "entry_date": e.entry_date, "kind": e.kind, "amount": e.amount, "comment": e.comment, "is_written_off": e.is_written_off} for e in entries], "deductions": week_totals(entries)}


@app.post("/api/store/ledger", status_code=201)
def api_add_ledger_entry(data: LedgerIn, session=Depends(require("store")), db: Session = Depends(get_db)):
    if data.kind not in LEDGER_KINDS: raise HTTPException(422, f"Тип должен быть одним из {LEDGER_KINDS}")
    if data.amount <= 0: raise HTTPException(422, "Сумма должна быть больше нуля")
    store_employee(db, session["id"], data.employee_id)
    entry = LedgerEntry(store_id=session["id"], employee_id=data.employee_id, entry_date=data.entry_date, week_start=week_start(data.entry_date), kind=data.kind, amount=data.amount, comment=data.comment)
    db.add(entry); db.commit(); db.refresh(entry)
    return {"id": entry.id, "week_start": entry.week_start}


from .web import router as web_router
app.include_router(web_router)
