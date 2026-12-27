"""Rents: contracts per house, who paid which month, deposits, and who is late."""

from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.i18n import _
from wealth_engine.models import Account, AccountType, Lease, LeasePayment, LeaseRent, Transaction
from wealth_engine.models.leases import DEPOSIT, DEPOSIT_RETURN
from wealth_engine.money import MoneyError, parse_money
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services import backup, rents
from wealth_engine.services import categories as cats

router = APIRouter(prefix="/rents")


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _houses(session: Session) -> list[Account]:
    return session.scalars(
        select(Account).where(Account.type == AccountType.REAL_ESTATE).order_by(Account.name)
    ).all()


def _load(session: Session, lease_id: int) -> Lease:
    lease = session.scalar(
        select(Lease)
        .where(Lease.id == lease_id)
        .options(
            selectinload(Lease.links).selectinload(LeasePayment.transaction),
            selectinload(Lease.rents),
            selectinload(Lease.months),
        )
    )
    if lease is None:
        raise HTTPException(status_code=404)
    return lease


def grid_months(today: date) -> list[str]:
    """The last 12 months, ending with next month (rent paid ahead is due this month)."""
    key = rents.month_key(today)
    return [rents.add_months(key, i) for i in range(-10, 2)]


@router.get("", response_class=HTMLResponse)
def overview(request: Request):
    today = date.today()
    with request.app.state.session_factory() as session:
        statuses = rents.all_status(session, today)
        grid = grid_months(today)
        context = base_context(request, "rents") | {
            "statuses": statuses,
            "active": [s for s in statuses if s.active],
            "ended": [s for s in statuses if not s.active],
            "late": [s for s in statuses if s.late],
            "held": rents.held_deposits(statuses),
            "grid": grid,
            "houses": _houses(session),
            "today": today,
        }
        return templates.TemplateResponse(request, "rents/index.html", context)


def _form_values(form) -> tuple[dict, list[str]]:
    errors = []
    values = {
        "property_id": _int(form.get("property_id")),
        "tenant": " ".join(str(form.get("tenant", "")).split()),
        "start": _date(form.get("start")),
        "end": _date(form.get("end")),
        "first_payment": _date(form.get("first_payment")),
        "due_day": _int(form.get("due_day")) or 1,
        "grace_days": _int(form.get("grace_days")),
        "paid_ahead": form.get("paid_ahead") == "1",
        "payer_words": " ".join(str(form.get("payer_words", "")).split()) or None,
        "notes": str(form.get("notes", "")).strip() or None,
        "tenant_info": str(form.get("tenant_info", "")).replace("\r\n", "\n").strip() or None,
    }
    if values["grace_days"] is None:
        values["grace_days"] = 5
    if not values["tenant"]:
        errors.append(_("Give the tenant's name."))
    if values["start"] is None:
        errors.append(_("Give the start date."))
    if values["end"] and values["start"] and values["end"] < values["start"]:
        errors.append(_("The end date is before the start date."))
    if not 1 <= values["due_day"] <= 31:
        errors.append(_("The due day is a day of the month, 1 to 31."))
    for key, label in (("rent", _("rent")), ("deposit_amount", _("deposit"))):
        text = str(form.get(key, "")).strip()
        try:
            values[key] = parse_money(text) if text else 0
        except MoneyError:
            values[key] = 0
            errors.append(_("Check the %(what)s amount.", what=label))
    if values["rent"] <= 0:
        errors.append(_("Give the monthly rent."))
    return values, errors


@router.get("/new", response_class=HTMLResponse)
def new_lease(request: Request, house: int | None = None):
    with request.app.state.session_factory() as session:
        context = base_context(request, "rents") | {
            "lease": None,
            "houses": _houses(session),
            "house_id": house,
            "values": {},
            "errors": [],
        }
        return templates.TemplateResponse(request, "rents/form.html", context)


@router.post("")
async def create_lease(request: Request):
    form = await request.form()
    values, errors = _form_values(form)
    with request.app.state.session_factory() as session:
        house = session.get(Account, values["property_id"] or 0)
        if house is None or house.type != AccountType.REAL_ESTATE:
            errors.append(_("Pick the house."))
        if errors:
            context = base_context(request, "rents") | {
                "lease": None,
                "houses": _houses(session),
                "house_id": values["property_id"],
                "values": form,
                "errors": errors,
            }
            return templates.TemplateResponse(request, "rents/form.html", context, status_code=400)
        rent = values.pop("rent")
        lease = Lease(**values)
        lease.rents.append(LeaseRent(from_month=rents.month_key(lease.start), amount=rent))
        session.add(lease)
        session.flush()
        try:  # the matching may split rent lines (the deposit share): keep a copy first
            backup.make_backup(request.app.state.settings, backup.BEFORE_CHANGE)
        except backup.BackupError:
            pass
        rents.match(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}", status_code=303)


def _detail(request: Request, session: Session, lease: Lease, errors=None, status=200):
    st = rents.status(session, lease)
    linked = {p.transaction_id for p in lease.links}
    money_out = [t for t in rents.candidates(session, lease, money_in=False) if t.id not in linked]
    if not rents._words(lease):  # without payer words, the house's money out in Renda
        money_out = [t for t in money_out if t.property_id == lease.property_id]
    open_months = [m.month for m in st.months if m.state in (rents.DUE, rents.LATE)]
    context = base_context(request, "rents") | {
        "lease": lease,
        "st": st,
        "houses": _houses(session),
        "house_id": lease.property_id,
        "values": {},
        "errors": errors or [],
        "money_out": money_out,
        "open_months": open_months,
        "DEPOSIT": DEPOSIT,
        "DEPOSIT_RETURN": DEPOSIT_RETURN,
        "recent": _recent_payers(session, lease),
    }
    return templates.TemplateResponse(request, "rents/detail.html", context, status_code=status)


def _recent_payers(session: Session, lease: Lease) -> list[str]:
    """Bank texts of the house's recent rent lines, to pick the payer words from."""
    rent_ids = [cid for cid, r in cats.roles(session).items() if r == cats.RENT]
    if not rent_ids:
        return []
    rows = session.scalars(
        select(Transaction.description)
        .where(
            Transaction.property_id == lease.property_id,
            Transaction.category_id.in_(rent_ids),
            Transaction.amount > 0,
            Transaction.description.is_not(None),
        )
        .order_by(Transaction.date.desc())
        .limit(40)
    ).all()
    seen: list[str] = []
    for text in rows:
        if text not in seen:
            seen.append(text)
    return seen[:6]


@router.get("/{lease_id}", response_class=HTMLResponse)
def lease_page(request: Request, lease_id: int):
    with request.app.state.session_factory() as session:
        return _detail(request, session, _load(session, lease_id))


@router.post("/{lease_id}")
async def update_lease(request: Request, lease_id: int):
    form = await request.form()
    values, errors = _form_values(form)
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        house = session.get(Account, values["property_id"] or 0)
        if house is None or house.type != AccountType.REAL_ESTATE:
            errors.append(_("Pick the house."))
        if errors:
            return _detail(request, session, lease, errors, 400)
        rent = values.pop("rent")
        for key, value in values.items():
            setattr(lease, key, value)
        first = lease.rents[0] if lease.rents else None
        if first is None:
            lease.rents.append(LeaseRent(from_month=rents.month_key(lease.start), amount=rent))
        else:
            first.amount = rent
            first.from_month = rents.month_key(lease.start)
        session.flush()
        rents.match(session, lease)
        rents.apply_kept(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}", status_code=303)


@router.post("/{lease_id}/rent-change")
async def add_rent_change(request: Request, lease_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        month = str(form.get("from_month", ""))[:7]
        try:
            amount = parse_money(str(form.get("amount", "")))
        except MoneyError:
            amount = 0
        if len(month) != 7 or amount <= 0 or month <= rents.month_key(lease.start):
            return _detail(
                request, session, lease, [_("Give a month after the start and the new rent.")], 400
            )
        lease.rents = [r for r in lease.rents if r.from_month != month]
        lease.rents.append(LeaseRent(from_month=month, amount=amount))
        session.flush()
        rents.match(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}#rent-changes", status_code=303)


@router.post("/{lease_id}/rent-change/{rent_id}/delete")
def delete_rent_change(request: Request, lease_id: int, rent_id: int):
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        lease.rents = [r for r in lease.rents if r.id != rent_id or r is lease.rents[0]]
        session.flush()
        rents.match(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}#rent-changes", status_code=303)


@router.post("/{lease_id}/link")
async def link_line(request: Request, lease_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        tx = session.get(Transaction, _int(form.get("transaction_id")) or 0)
        slot = str(form.get("slot", ""))
        valid = slot in (DEPOSIT, DEPOSIT_RETURN) or (len(slot) == 7 and slot[4] == "-")
        if tx is None or not valid:
            return _detail(request, session, lease, [_("Pick a line and what it paid.")], 400)
        rents.link(session, lease, tx, slot)
        rents.match(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}#months", status_code=303)


@router.post("/{lease_id}/unlink/{payment_id}")
def unlink_line(request: Request, lease_id: int, payment_id: int):
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        payment = next((p for p in lease.links if p.id == payment_id), None)
        if payment is None:
            raise HTTPException(status_code=404)
        rents.unlink(session, lease, payment)
        rents.match(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}#months", status_code=303)


@router.post("/{lease_id}/again/{payment_id}")
def count_again(request: Request, lease_id: int, payment_id: int):
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        payment = next((p for p in lease.links if p.id == payment_id), None)
        if payment is None:
            raise HTTPException(status_code=404)
        rents.count_again(session, lease, payment)
        rents.match(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}#months", status_code=303)


@router.post("/{lease_id}/month")
async def mark_month(request: Request, lease_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        month = str(form.get("month", ""))[:7]
        kind = str(form.get("mark") or ("not_owed" if form.get("not_owed") == "1" else ""))
        rents.set_mark(session, lease, month, kind or None, str(form.get("note", "")).strip())
        rents.match(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}#months", status_code=303)


@router.post("/{lease_id}/paid-until")
async def mark_paid_until(request: Request, lease_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        last = str(form.get("month", ""))[:7]
        if len(last) != 7:
            return _detail(request, session, lease, [_("Pick a month.")], 400)
        rents.paid_until(session, lease, last, str(form.get("note", "")).strip() or None)
        rents.match(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}#months", status_code=303)


@router.post("/{lease_id}/deposit")
async def save_deposit(request: Request, lease_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        text = str(form.get("kept", "")).strip()
        try:
            kept = parse_money(text) if text else 0
        except MoneyError:
            return _detail(request, session, lease, [_("Check the amount kept.")], 400)
        lease.deposit_kept = max(kept, 0)
        lease.deposit_note = str(form.get("deposit_note", "")).strip() or None
        rents.apply_kept(session, lease)
        session.commit()
        return RedirectResponse(f"/rents/{lease.id}#deposit", status_code=303)


@router.post("/{lease_id}/delete")
def delete_lease(request: Request, lease_id: int):
    with request.app.state.session_factory() as session:
        lease = _load(session, lease_id)
        house_id = lease.property_id
        for p in list(lease.links):  # deposit lines go back to rent before the links go
            if p.slot in (DEPOSIT, DEPOSIT_RETURN):
                rents.unlink(session, lease, p)
        lease.deposit_kept = 0
        rents.apply_kept(session, lease)
        session.delete(lease)
        session.commit()
        return RedirectResponse(f"/accounts/{house_id}#contracts", status_code=303)
