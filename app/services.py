from __future__ import annotations

import os
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ROLES, Employee, LedgerEntry, Shift, ShiftAssignment, Store


def login_is_taken(db: Session, login: str) -> bool:
    owner_login = os.getenv("OWNER_LOGIN", "owner")
    return login == owner_login or db.scalar(select(Employee).where(Employee.login == login)) is not None or db.scalar(select(Store).where(Store.code == login)) is not None


def validate_password(password: str) -> None:
    if len(password) < 8:
        raise ValueError("Пароль должен быть не короче 8 символов")


def week_start(value: date) -> date:
    return value - timedelta(days=value.weekday())


def get_or_create_shift(db: Session, store_id: int, day: date, slot: str) -> Shift:
    shift = db.scalar(select(Shift).where(Shift.store_id == store_id, Shift.day == day, Shift.slot == slot))
    if shift is None:
        shift = Shift(store_id=store_id, day=day, slot=slot)
        db.add(shift)
        db.flush()
    return shift


def assign_role(db: Session, store_id: int, day: date, slot: str, role: str, employee_id: int | None) -> None:
    if role not in ROLES:
        raise ValueError(f"Неизвестная роль: {role}")
    shift = get_or_create_shift(db, store_id, day, slot)
    existing = db.scalar(select(ShiftAssignment).where(ShiftAssignment.shift_id == shift.id, ShiftAssignment.role == role))
    if employee_id is None:
        if existing is not None:
            db.delete(existing)
    else:
        employee = db.get(Employee, employee_id)
        if employee is None or employee.store_id != store_id:
            raise ValueError("Сотрудник не найден в этом магазине")
        duplicate = db.scalar(select(ShiftAssignment).where(ShiftAssignment.shift_id == shift.id, ShiftAssignment.employee_id == employee_id, ShiftAssignment.role != role))
        if duplicate is not None:
            raise ValueError("Сотрудник уже назначен в эту смену на другую роль")
        if existing is None:
            db.add(ShiftAssignment(shift_id=shift.id, role=role, employee_id=employee_id))
        else:
            existing.employee_id = employee_id
    db.commit()


def week_totals(entries: list[LedgerEntry]) -> dict[int, int]:
    totals: dict[int, int] = {}
    for entry in entries:
        if entry.is_written_off:
            continue
        totals[entry.employee_id] = totals.get(entry.employee_id, 0) - entry.amount
    return totals
