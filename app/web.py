from __future__ import annotations

from datetime import date, timedelta
from io import BytesIO
from typing import Optional
from pathlib import Path
from urllib.parse import quote_plus
from xml.sax.saxutils import escape

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .models import LEDGER_KINDS, ROLES, SLOTS, Employee, LedgerEntry, Shift, ShiftAssignment, Store
from .security import hash_password
from .services import assign_role, login_is_taken, validate_password, week_start, week_totals

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
SLOT_LABELS = {"day": "День 08:00–20:00", "night": "Ночь 20:00–08:00"}
ROLE_LABELS = {"cashier": "Кассир", "merchandiser": "Мерчендайзер"}


def render(request: Request, name: str, **ctx):
    return templates.TemplateResponse(request, name, {"request": request, **ctx})


def need_role(request: Request, role: str, db: Optional[Session] = None):
    if request.session.get("role") != role:
        return RedirectResponse("/", status_code=303)
    if db is not None and role == "store":
        store = db.get(Store, request.session.get("id"))
        if store is None or not store.is_active:
            request.session.clear()
            return RedirectResponse("/", status_code=303)
    if db is not None and role == "employee":
        employee = db.get(Employee, request.session.get("id"))
        if employee is None or not employee.is_active:
            request.session.clear()
            return RedirectResponse("/", status_code=303)


@router.get("/", response_class=HTMLResponse)
def login_page(request: Request):
    routes = {"owner": "/owner/stores", "store": "/store/shifts", "employee": "/employee/me"}
    if request.session.get("role") in routes:
        return RedirectResponse(routes[request.session["role"]], status_code=303)
    return render(request, "login.html", error=request.query_params.get("error"))


@router.post("/logout")
def logout_page(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@router.get("/owner/stores", response_class=HTMLResponse)
def owner_stores(request: Request, db: Session = Depends(get_db)):
    if (r := need_role(request, "owner")): return r
    return render(request, "owner/stores.html", stores=db.scalars(select(Store).order_by(Store.id)).all(), error=request.query_params.get("error"), success=request.query_params.get("success"))


@router.post("/owner/stores")
def owner_create_store(request: Request, code: str = Form(...), name: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    if (r := need_role(request, "owner")): return r
    code = code.strip()
    if login_is_taken(db, code):
        return RedirectResponse("/owner/stores?error=" + quote_plus("Этот логин уже занят"), status_code=303)
    try: validate_password(password)
    except ValueError as exc: return RedirectResponse("/owner/stores?error=" + quote_plus(str(exc)), status_code=303)
    db.add(Store(code=code, name=name.strip(), password_hash=hash_password(password))); db.commit()
    return RedirectResponse("/owner/stores", status_code=303)


@router.post("/owner/stores/{store_id}/toggle")
def owner_toggle_store(store_id: int, request: Request, db: Session = Depends(get_db)):
    if (r := need_role(request, "owner")): return r
    store = db.get(Store, store_id)
    if store is None:
        raise HTTPException(404, "Аккаунт администратора не найден")
    store.is_active = not store.is_active
    db.commit()
    message = "Аккаунт администратора восстановлен" if store.is_active else "Аккаунт администратора отключён"
    return RedirectResponse("/owner/stores?success=" + quote_plus(message), status_code=303)


@router.get("/owner/employees", response_class=HTMLResponse)
def owner_employees(request: Request, db: Session = Depends(get_db)):
    if (r := need_role(request, "owner")): return r
    stores = db.scalars(select(Store).order_by(Store.id)).all()
    employees = db.scalars(select(Employee).order_by(Employee.store_id, Employee.id)).all()
    return render(request, "owner/employees.html", stores=stores, employees=employees, store_names={s.id: s.name for s in stores}, roles=ROLE_LABELS, error=request.query_params.get("error"))


@router.post("/owner/employees")
def owner_create_employee(request: Request, store_id: int = Form(...), full_name: str = Form(...), login: str = Form(...), password: str = Form(...), role: str = Form(...), db: Session = Depends(get_db)):
    if (r := need_role(request, "owner")): return r
    login = login.strip()
    if role not in ROLES or db.get(Store, store_id) is None:
        return RedirectResponse("/owner/employees?error=Проверьте+данные", status_code=303)
    if login_is_taken(db, login):
        return RedirectResponse("/owner/employees?error=" + quote_plus("Этот логин уже занят"), status_code=303)
    try: validate_password(password)
    except ValueError as exc: return RedirectResponse("/owner/employees?error=" + quote_plus(str(exc)), status_code=303)
    db.add(Employee(store_id=store_id, full_name=full_name.strip(), login=login, password_hash=hash_password(password), role=role)); db.commit()
    return RedirectResponse("/owner/employees", status_code=303)


@router.post("/owner/employees/{employee_id}/deactivate")
def owner_deactivate_employee(employee_id: int, request: Request, db: Session = Depends(get_db)):
    if (r := need_role(request, "owner")): return r
    employee = db.get(Employee, employee_id)
    if employee is None: raise HTTPException(404, "Сотрудник не найден")
    employee.is_active = False; db.commit()
    return RedirectResponse("/owner/employees", status_code=303)


@router.get("/store/employees", response_class=HTMLResponse)
def store_employees(request: Request, db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    store_id = request.session["id"]
    employees = db.scalars(select(Employee).where(Employee.store_id == store_id).order_by(Employee.full_name, Employee.id)).all()
    return render(request, "store/employees.html", employees=employees, roles=ROLE_LABELS, error=request.query_params.get("error"), success=request.query_params.get("success"))


@router.post("/store/employees")
def store_create_employee(request: Request, full_name: str = Form(...), login: str = Form(...), password: str = Form(...), role: str = Form(...), db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    full_name, login = full_name.strip(), login.strip()
    if not full_name or not login or not password.strip() or role not in ROLES:
        return RedirectResponse("/store/employees?error=" + quote_plus("Проверьте заполненные данные"), status_code=303)
    if login_is_taken(db, login):
        return RedirectResponse("/store/employees?error=" + quote_plus("Этот логин уже занят"), status_code=303)
    try: validate_password(password)
    except ValueError as exc: return RedirectResponse("/store/employees?error=" + quote_plus(str(exc)), status_code=303)
    db.add(Employee(store_id=request.session["id"], full_name=full_name, login=login, password_hash=hash_password(password), role=role))
    db.commit()
    return RedirectResponse("/store/employees?success=" + quote_plus("Сотрудник добавлен"), status_code=303)


@router.post("/store/employees/{employee_id}/deactivate")
def store_deactivate_employee(employee_id: int, request: Request, db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    employee = db.get(Employee, employee_id)
    if employee is None or employee.store_id != request.session["id"]:
        raise HTTPException(404, "Сотрудник не найден в этом магазине")
    employee.is_active = False
    db.commit()
    return RedirectResponse("/store/employees?success=" + quote_plus("Сотрудник удалён из активного состава"), status_code=303)


@router.get("/store/payroll", response_class=HTMLResponse)
def store_payroll(request: Request, week: Optional[date] = None, rate: Optional[int] = None, db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    ws = week_start(week or date.today())
    store_id = request.session["id"]
    store = db.get(Store, store_id)
    rate = max(store.pay_rate if rate is None else rate, 0)
    employees = db.scalars(select(Employee).where(Employee.store_id == store_id, Employee.is_active.is_(True)).order_by(Employee.full_name)).all()
    shifts = db.scalars(select(ShiftAssignment).join(Shift, Shift.id == ShiftAssignment.shift_id).where(Shift.store_id == store_id, Shift.day >= ws, Shift.day <= ws + timedelta(days=6))).all()
    shift_counts = {}
    for assignment in shifts:
        shift_counts[assignment.employee_id] = shift_counts.get(assignment.employee_id, 0) + 1
    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.store_id == store_id, LedgerEntry.week_start == ws)).all()
    advances, debts = {}, {}
    for entry in entries:
        if entry.is_written_off:
            continue
        target = advances if entry.kind == "advance" else debts
        target[entry.employee_id] = target.get(entry.employee_id, 0) + entry.amount
    rows = []
    for employee in employees:
        count = shift_counts.get(employee.id, 0)
        advance = advances.get(employee.id, 0)
        debt = debts.get(employee.id, 0)
        gross = count * rate
        rows.append({"employee": employee, "shifts": count, "advance": advance, "debt": debt, "gross": gross, "payout": gross - advance - debt})
    return render(request, "store/payroll.html", rows=rows, week_start=ws, rate=rate, total=sum(row["payout"] for row in rows), prev_week=ws-timedelta(days=7), next_week=ws+timedelta(days=7), error=request.query_params.get("error"), success=request.query_params.get("success"))


@router.post("/store/payroll/rate")
def store_save_pay_rate(request: Request, rate: int = Form(...), week: Optional[date] = None, db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    if rate < 0:
        return RedirectResponse("/store/payroll?error=" + quote_plus("Тариф не может быть отрицательным"), status_code=303)
    store = db.get(Store, request.session["id"])
    store.pay_rate = rate
    db.commit()
    target_week = week_start(week or date.today())
    return RedirectResponse(f"/store/payroll?week={target_week.isoformat()}&success=" + quote_plus("Тариф сохранён в базе магазина"), status_code=303)


@router.get("/store/payroll/report.pdf")
def store_payroll_pdf(request: Request, week: Optional[date] = None, rate: Optional[int] = None, db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ws = week_start(week or date.today())
    store_id = request.session["id"]
    store = db.get(Store, store_id)
    rate = max(store.pay_rate if rate is None else rate, 0)
    employees = db.scalars(select(Employee).where(Employee.store_id == store_id, Employee.is_active.is_(True)).order_by(Employee.full_name)).all()
    assignments = db.execute(
        select(ShiftAssignment, Shift)
        .join(Shift, Shift.id == ShiftAssignment.shift_id)
        .where(Shift.store_id == store_id, Shift.day >= ws, Shift.day <= ws + timedelta(days=6))
        .order_by(Shift.day, Shift.slot, ShiftAssignment.role)
    ).all()
    shift_counts: dict[int, int] = {}
    assignment_by_cell = {}
    for assignment, shift in assignments:
        shift_counts[assignment.employee_id] = shift_counts.get(assignment.employee_id, 0) + 1
        assignment_by_cell[(shift.day, shift.slot, assignment.role)] = assignment.employee_id
    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.store_id == store_id, LedgerEntry.week_start == ws)).all()
    advances: dict[int, int] = {}
    debts: dict[int, int] = {}
    for entry in entries:
        if entry.is_written_off:
            continue
        target = advances if entry.kind == "advance" else debts
        target[entry.employee_id] = target.get(entry.employee_id, 0) + entry.amount

    project_font_dir = Path(__file__).parent / "static" / "fonts"
    font_pairs = [
        (project_font_dir / "DejaVuSans.ttf", project_font_dir / "DejaVuSans-Bold.ttf"),
        (Path("/System/Library/Fonts/Supplemental/Arial.ttf"), Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf")),
        (Path("/Library/Fonts/Arial.ttf"), Path("/Library/Fonts/Arial Bold.ttf")),
        (Path("/usr/share/fonts/truetype/msttcorefonts/Arial.ttf"), Path("/usr/share/fonts/truetype/msttcorefonts/Arial_Bold.ttf")),
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
    ]
    font_pair = next(((regular, bold) for regular, bold in font_pairs if regular.exists() and bold.exists()), None)
    if font_pair is None:
        raise HTTPException(500, "На сервере не найден шрифт с поддержкой русского языка")
    if "PayrollArial" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("PayrollArial", str(font_pair[0])))
        pdfmetrics.registerFont(TTFont("PayrollArial-Bold", str(font_pair[1])))

    rows = []
    for employee in employees:
        count = shift_counts.get(employee.id, 0)
        advance, debt = advances.get(employee.id, 0), debts.get(employee.id, 0)
        gross = count * rate
        rows.append((escape(employee.full_name), count, advance, debt, gross, gross - advance - debt))
    total_shifts = sum(row[1] for row in rows)
    total_advance = sum(row[2] for row in rows)
    total_debt = sum(row[3] for row in rows)
    total_gross = sum(row[4] for row in rows)
    total = sum(row[5] for row in rows)

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("PayrollTitle", parent=styles["Title"], fontName="PayrollArial-Bold", fontSize=15, leading=19, textColor=colors.black, alignment=TA_CENTER, spaceAfter=2*mm)
    meta_style = ParagraphStyle("PayrollMeta", parent=styles["Normal"], fontName="PayrollArial", fontSize=8.5, leading=11, textColor=colors.black)
    section_style = ParagraphStyle("PayrollSection", parent=styles["Normal"], fontName="PayrollArial-Bold", fontSize=9, leading=12, textColor=colors.black, spaceBefore=2*mm, spaceAfter=1.5*mm)
    header_style = ParagraphStyle("PayrollHeader", parent=styles["Normal"], fontName="PayrollArial-Bold", fontSize=6.7, leading=8, textColor=colors.black, alignment=TA_CENTER)
    cell_style = ParagraphStyle("PayrollCell", parent=styles["Normal"], fontName="PayrollArial", fontSize=7.4, leading=9)
    centered_style = ParagraphStyle("PayrollCentered", parent=cell_style, alignment=TA_CENTER)
    amount_style = ParagraphStyle("PayrollAmount", parent=cell_style, alignment=TA_RIGHT)
    total_style = ParagraphStyle("PayrollTotal", parent=cell_style, fontName="PayrollArial-Bold")
    weekday_names = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
    role_headers = {"cashier": "Касса", "merchandiser": "Работник торгового зала"}
    slot_names = {"day": "День", "night": "Ночь"}
    money = lambda value: f"{value:,}".replace(",", " ")

    buffer = BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=10*mm, leftMargin=10*mm, topMargin=10*mm, bottomMargin=13*mm, title="Отчёт о сменах и начислении заработной платы")
    content = [
        Paragraph("ТАБЕЛЬ СМЕН И РАСЧЁТ ЗАРАБОТНОЙ ПЛАТЫ", title_style),
        Paragraph(f"Магазин: {escape(store.name) if store else '-'}", meta_style),
        Paragraph(f"Отчётный период: {ws.strftime('%d.%m.%Y')} - {(ws + timedelta(days=6)).strftime('%d.%m.%Y')} &nbsp;&nbsp;&nbsp; Ставка за смену: {money(rate)} тг", meta_style),
        Spacer(1, 3*mm),
    ]
    content.append(Paragraph("1. График смен", section_style))
    schedule_data = [[Paragraph(text, header_style) for text in ("Число", "День недели", "Смена", "Касса", "Работник торгового зала", "Примечание")]]
    employee_names = {employee.id: escape(employee.full_name) for employee in employees}
    for day_offset in range(7):
        current_day = ws + timedelta(days=day_offset)
        for slot in SLOTS:
            row = [
                Paragraph(current_day.strftime("%d.%m.%Y"), centered_style),
                Paragraph(weekday_names[current_day.weekday()], centered_style),
                Paragraph(slot_names[slot], centered_style),
            ]
            for role in ROLES:
                employee_id = assignment_by_cell.get((current_day, slot, role))
                row.append(Paragraph(employee_names.get(employee_id, ""), cell_style))
            row.append("")
            schedule_data.append(row)
    schedule_table = Table(schedule_data, colWidths=[20*mm, 27*mm, 16*mm, 34*mm, 43*mm, 40*mm], repeatRows=1, hAlign="LEFT")
    schedule_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5e5e5")),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#888888")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 2.3), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.3),
    ]))
    content.extend([schedule_table, Spacer(1, 3*mm), Paragraph("2. Расчёт заработной платы", section_style)])

    headings = ["№ п/п", "Сотрудник", "Количество отработанных смен", "Аванс, тг", "Долг, тг", "Начислено за неделю, тг", "К выплате, тг", "Примечание"]
    payroll_data = [[Paragraph(label, header_style) for label in headings]]
    for index, (name, count, advance, debt, gross, payout) in enumerate(rows, 1):
        payroll_data.append([
            Paragraph(str(index), centered_style), Paragraph(name, cell_style),
            Paragraph(str(count), centered_style), Paragraph(money(advance), amount_style),
            Paragraph(money(debt), amount_style), Paragraph(money(gross), amount_style),
            Paragraph(money(payout), amount_style), "",
        ])
    empty_payroll_row = None
    if not rows:
        empty_payroll_row = len(payroll_data)
        payroll_data.append([Paragraph("За эту неделю сотрудников нет", cell_style), "", "", "", "", "", "", ""])
    payroll_data.append([
        Paragraph("Итого за неделю", total_style), "", Paragraph(str(total_shifts), centered_style),
        Paragraph(money(total_advance), amount_style), Paragraph(money(total_debt), amount_style),
        Paragraph(money(total_gross), amount_style), Paragraph(money(total), total_style), "",
    ])
    payroll_table = Table(payroll_data, colWidths=[10*mm, 34*mm, 25*mm, 22*mm, 20*mm, 31*mm, 25*mm, 13*mm], repeatRows=1, hAlign="LEFT")
    payroll_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5e5e5")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f1f1f1")),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#888888")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("SPAN", (0, -1), (1, -1)),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    if empty_payroll_row is not None:
        payroll_table.setStyle(TableStyle([("SPAN", (0, empty_payroll_row), (-1, empty_payroll_row))]))
    content.extend([
        payroll_table, Spacer(1, 2*mm),
        Paragraph("К выплате = количество смен × ставка - аванс - долг", meta_style),
        Spacer(1, 4*mm),
        Table([[Paragraph("Подпись оплачиваемого лица:", meta_style), "____________________________"]], colWidths=[55*mm, 65*mm], hAlign="LEFT"),
    ])
    document.build(content)
    filename = f"payroll-{ws.isoformat()}.pdf"
    return Response(buffer.getvalue(), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/store/shifts", response_class=HTMLResponse)
def store_shifts_page(request: Request, start: Optional[date] = None, db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    start = week_start(start or date.today()); days = [start + timedelta(days=i) for i in range(7)]
    shifts = db.scalars(select(Shift).where(Shift.store_id == request.session["id"], Shift.day >= days[0], Shift.day <= days[-1])).all()
    shift_ids = [s.id for s in shifts]
    by_id = {s.id: s for s in shifts}
    assigned = {}
    if shift_ids:
        for assignment in db.scalars(select(ShiftAssignment).where(ShiftAssignment.shift_id.in_(shift_ids))).all():
            shift = by_id[assignment.shift_id]
            assigned[(shift.day, shift.slot, assignment.role)] = assignment.employee_id
    employees = db.scalars(select(Employee).where(Employee.store_id == request.session["id"], Employee.is_active.is_(True)).order_by(Employee.full_name)).all()
    return render(request, "store/shifts.html", days=days, slots=SLOTS, slot_labels=SLOT_LABELS, role_labels=ROLE_LABELS, roles=ROLES, assigned=assigned, employees=employees, start=start, prev_start=start-timedelta(days=7), next_start=start+timedelta(days=7), today=date.today(), error=request.query_params.get("error"))


@router.post("/store/shifts")
def store_set_shift(request: Request, day: date = Form(...), slot: str = Form(...), role: str = Form(...), employee_id: str = Form(""), start: str = Form(""), db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    back = f"/store/shifts?start={start or day.isoformat()}"
    if slot not in SLOTS or role not in ROLES: return RedirectResponse(back + "&error=Неверные+данные", status_code=303)
    emp_id = int(employee_id) if employee_id else None
    if emp_id is not None:
        e = db.get(Employee, emp_id)
        if e is None or e.store_id != request.session["id"] or not e.is_active: return RedirectResponse(back + "&error=Сотрудник+не+найден", status_code=303)
    try:
        assign_role(db, request.session["id"], day, slot, role, emp_id)
    except ValueError as exc:
        return RedirectResponse(back + "&error=" + quote_plus(str(exc)), status_code=303)
    return RedirectResponse(back, status_code=303)


@router.get("/store/ledger", response_class=HTMLResponse)
def store_ledger_page(request: Request, week: Optional[date] = None, db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    ws = week_start(week or date.today()); sid = request.session["id"]
    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.store_id == sid, LedgerEntry.week_start == ws).order_by(LedgerEntry.entry_date, LedgerEntry.id)).all()
    all_employees = db.scalars(select(Employee).where(Employee.store_id == sid).order_by(Employee.full_name)).all()
    active_employees = [employee for employee in all_employees if employee.is_active]
    return render(request, "store/ledger.html", week_start=ws, entries=entries, names={e.id:e.full_name for e in all_employees}, employees=active_employees, deductions=week_totals(entries), kinds=LEDGER_KINDS, prev_week=ws-timedelta(days=7), next_week=ws+timedelta(days=7), error=request.query_params.get("error"), success=request.query_params.get("success"))


@router.post("/store/ledger")
def store_add_ledger(request: Request, employee_id: int = Form(...), entry_date: date = Form(...), kind: str = Form(...), amount: int = Form(...), comment: str = Form(""), db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    e = db.get(Employee, employee_id)
    if kind not in LEDGER_KINDS or amount <= 0 or e is None or e.store_id != request.session["id"]:
        return RedirectResponse("/store/ledger?error=Проверьте+данные", status_code=303)
    db.add(LedgerEntry(store_id=request.session["id"], employee_id=employee_id, entry_date=entry_date, week_start=week_start(entry_date), kind=kind, amount=amount, comment=comment.strip())); db.commit()
    return RedirectResponse(f"/store/ledger?week={week_start(entry_date).isoformat()}", status_code=303)


@router.post("/store/ledger/{entry_id}/write-off")
def store_toggle_write_off(entry_id: int, request: Request, week: Optional[date] = None, db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    entry = db.get(LedgerEntry, entry_id)
    if entry is None or entry.store_id != request.session["id"]:
        raise HTTPException(404, "Запись не найдена в этом магазине")
    entry.is_written_off = not entry.is_written_off
    db.commit()
    message = "Запись возвращена в расчёт" if not entry.is_written_off else "Запись списана и исключена из расчёта зарплаты"
    return RedirectResponse("/store/ledger?week=" + (week or entry.week_start).isoformat() + "&success=" + quote_plus(message), status_code=303)


@router.post("/store/ledger/{entry_id}/delete")
def store_delete_ledger_entry(entry_id: int, request: Request, week: Optional[date] = None, db: Session = Depends(get_db)):
    if (r := need_role(request, "store", db)): return r
    entry = db.get(LedgerEntry, entry_id)
    if entry is None or entry.store_id != request.session["id"]:
        raise HTTPException(404, "Запись не найдена в этом магазине")
    target_week = week or entry.week_start
    db.delete(entry)
    db.commit()
    return RedirectResponse("/store/ledger?week=" + target_week.isoformat() + "&success=" + quote_plus("Запись удалена"), status_code=303)


@router.get("/employee/me", response_class=HTMLResponse)
def employee_page(request: Request, db: Session = Depends(get_db)):
    if (r := need_role(request, "employee", db)): return r
    employee = db.get(Employee, request.session["id"]); today = date.today(); ws = week_start(today)
    shifts = db.execute(
        select(Shift, ShiftAssignment.role)
        .join(ShiftAssignment, ShiftAssignment.shift_id == Shift.id)
        .where(ShiftAssignment.employee_id == employee.id, Shift.day >= today, Shift.day <= today + timedelta(days=13))
        .order_by(Shift.day, Shift.slot)
    ).all()
    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.employee_id == employee.id, LedgerEntry.week_start == ws).order_by(LedgerEntry.entry_date)).all()
    return render(request, "employee/me.html", employee=employee, role_label=ROLE_LABELS.get(employee.role, employee.role), role_labels=ROLE_LABELS, shifts=shifts, slot_labels=SLOT_LABELS, entries=entries, week_start=ws, deduction=week_totals(entries).get(employee.id, 0))


@router.get("/employee/schedule", response_class=HTMLResponse)
def employee_schedule_page(request: Request, start: Optional[date] = None, db: Session = Depends(get_db)):
    if (r := need_role(request, "employee", db)): return r
    employee = db.get(Employee, request.session["id"])
    start = week_start(start or date.today())
    days = [start + timedelta(days=i) for i in range(7)]
    assignments = db.execute(
        select(Shift.day, Shift.slot, ShiftAssignment.role, ShiftAssignment.employee_id, Employee.full_name)
        .join(ShiftAssignment, ShiftAssignment.shift_id == Shift.id)
        .join(Employee, Employee.id == ShiftAssignment.employee_id)
        .where(Shift.store_id == employee.store_id, Shift.day >= start, Shift.day <= start + timedelta(days=6))
        .order_by(Shift.day, Shift.slot, ShiftAssignment.role)
    ).all()
    assigned = {(day, slot, role): {"employee_id": employee_id, "full_name": full_name} for day, slot, role, employee_id, full_name in assignments}
    columns = [(slot, role) for slot in SLOTS for role in ROLES]
    return render(request, "employee/schedule.html", employee=employee, days=days, columns=columns, assigned=assigned, slot_labels=SLOT_LABELS, role_labels=ROLE_LABELS, start=start, prev_start=start - timedelta(days=7), next_start=start + timedelta(days=7), today=date.today())
