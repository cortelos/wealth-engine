from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from wealth_engine.dates import parse_date
from wealth_engine.i18n import L_, _
from wealth_engine.models import (
    ACCOUNT_TYPE_LABELS,
    FIXED_PURPOSE,
    NEGATIVE_TYPES,
    Account,
    AccountType,
    BalanceSnapshot,
    Category,
    Institution,
    PropertyDetails,
    PropertyRule,
    Purpose,
    TrackingMode,
    Trade,
    Transaction,
)
from wealth_engine.money import MoneyError, cents_to_input, parse_money
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services import categories as cats
from wealth_engine.services.accounts import balance_for, list_balances, totals
from wealth_engine.services.investments import INVESTMENT_TYPES, book
from wealth_engine.services.loans import NEW, UPDATE, WAITING, payments
from wealth_engine.services.loans import refresh as split_installments
from wealth_engine.services.properties import apply_rules
from wealth_engine.services.rents import all_status as rent_status

router = APIRouter(prefix="/accounts")

GROUPS = [
    ("daily", L_("Daily accounts"), L_("Where you spend and receive money.")),
    ("investment", L_("Investment accounts"), L_("Brokers, PPRs, crypto and metals.")),
    (
        "real_estate",
        L_("Real estate"),
        L_("Your properties at their latest value. Mortgages are under loans."),
    ),
    (
        "debt",
        L_("Loans and credit cards"),
        L_("What you owe. Counted as negative in your net worth."),
    ),
    (
        "held",
        L_("Held for others"),
        L_(
            "Money in your accounts that isn't yours (e.g. a condomínio's cash). It lowers your "
            "net worth and daily money, but isn't a debt. Just update the amount when it changes."
        ),
    ),
]


def _group_key(account: Account) -> str:
    if account.is_debt:
        return "debt"
    if account.type == AccountType.HELD:
        return "held"
    return "real_estate" if account.type == AccountType.REAL_ESTATE else account.purpose


def _get_account(session: Session, account_id: int) -> Account:
    account = session.get(Account, account_id)
    if account is None:
        raise HTTPException(status_code=404)
    return account


def _institution_names(session: Session) -> list[str]:
    return list(session.scalars(select(Institution.name).order_by(Institution.name)))


def _get_or_create_institution(session: Session, name: str) -> Institution | None:
    name = name.strip()
    if not name:
        return None
    existing = session.scalar(select(Institution).where(Institution.name == name))
    if existing:
        return existing
    institution = Institution(name=name)
    session.add(institution)
    return institution


def _signed(account_type: str, cents: int) -> int:
    """Debts are stored as negative amounts whatever sign was typed."""
    return -abs(cents) if account_type in NEGATIVE_TYPES else cents


@router.get("", response_class=HTMLResponse)
def list_accounts(request: Request, archived: bool = False):
    with request.app.state.session_factory() as session:
        balances = list_balances(session, include_archived=True)
        active = [b for b in balances if not b.account.archived]
        groups = []
        for key, title, hint in GROUPS:
            rows = [b for b in active if _group_key(b.account) == key]
            groups.append(
                {
                    "key": key,
                    "title": title,
                    "hint": hint,
                    "rows": rows,
                    "total": sum(b.balance for b in rows),
                }
            )
        context = base_context(request, "accounts") | {
            "groups": groups,
            "totals": totals(active),
            "archived_rows": [b for b in balances if b.account.archived],
            "show_archived": archived,
        }
        return templates.TemplateResponse(request, "accounts/list.html", context)


def _form_context(
    request: Request, session: Session, account: Account | None, values: dict, errors: dict
) -> dict:
    return base_context(request, "accounts") | {
        "account": account,
        "values": values,
        "errors": errors,
        "type_labels": ACCOUNT_TYPE_LABELS,
        "fixed_purpose": {k.value: v.value for k, v in FIXED_PURPOSE.items()},
        "institutions": _institution_names(session),
        "holders": holder_names(session),
    }


def _clean_url(text: str) -> str | None:
    """'www.bank.pt' -> 'https://www.bank.pt'; only web addresses are kept."""
    text = (text or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "https://" + text
    return text if text.lower().startswith(("https://", "http://")) else None


def holder_names(session: Session) -> list[str]:
    """Holders already typed on any account, for the field's suggestions."""
    rows = session.scalars(select(Account.holder).where(Account.holder.is_not(None)).distinct())
    return sorted({h for h in rows if h}, key=str.lower)


def _blank_values() -> dict:
    return {
        "name": "",
        "institution": "",
        "type": AccountType.CURRENT.value,
        "purpose": Purpose.DAILY.value,
        "tracking_mode": TrackingMode.DETAILED.value,
        "opened_on": date.today().isoformat(),
        "opening_balance": "0.00",
        "notes": "",
        "loan_ref": "",
        "account_number": "",
        "holder": "",
        "url": "",
        "inactive": "",
        "checked_on": "",
    }


def _validate(form) -> tuple[dict, dict]:
    values = {key: (form.get(key) or "").strip() for key in _blank_values()}
    errors: dict[str, str] = {}
    if not values["name"]:
        errors["name"] = _("Give the account a name.")
    try:
        account_type = AccountType(values["type"])
    except ValueError:
        errors["type"] = _("Choose a type.")
        account_type = AccountType.CURRENT
    if account_type in FIXED_PURPOSE:
        values["purpose"] = FIXED_PURPOSE[account_type].value
    elif values["purpose"] not in {p.value for p in Purpose}:
        errors["purpose"] = _("Choose daily or investment.")
    if values["purpose"] != Purpose.INVESTMENT:
        values["tracking_mode"] = TrackingMode.DETAILED.value
    elif values["tracking_mode"] not in {m.value for m in TrackingMode}:
        errors["tracking_mode"] = _("Choose a tracking mode.")
    try:
        values["opening_cents"] = _signed(account_type, parse_money(values["opening_balance"]))
    except MoneyError as exc:
        errors["opening_balance"] = str(exc)
    try:
        values["opened_date"] = parse_date(values["opened_on"]) if values["opened_on"] else None
    except ValueError:
        errors["opened_on"] = _("Enter a valid date.")
    try:
        values["checked_date"] = parse_date(values["checked_on"]) if values["checked_on"] else None
    except ValueError:
        errors["checked_on"] = _("Enter a valid date.")
    return values, errors


def _apply(session: Session, account: Account, values: dict) -> None:
    account.name = values["name"]
    account.institution = _get_or_create_institution(session, values["institution"])
    account.type = values["type"]
    account.purpose = values["purpose"]
    account.tracking_mode = values["tracking_mode"]
    account.opened_on = values["opened_date"]
    account.opening_balance = values["opening_cents"]
    account.notes = values["notes"] or None
    account.account_number = values["account_number"] or None
    account.holder = values["holder"] or None
    account.url = _clean_url(values["url"])
    account.inactive = bool(values["inactive"])
    account.checked_on = values["checked_date"]
    account.loan_ref = (values["loan_ref"] or None) if values["type"] == AccountType.LOAN else None


@router.get("/new", response_class=HTMLResponse)
def new_account(request: Request, type: str | None = None):
    values = _blank_values()
    if type in {t.value for t in AccountType}:
        values["type"] = type
    with request.app.state.session_factory() as session:
        context = _form_context(request, session, None, values, {})
        return templates.TemplateResponse(request, "accounts/form.html", context)


@router.post("/new", response_class=HTMLResponse)
async def create_account(request: Request):
    form = await request.form()
    with request.app.state.session_factory() as session:
        values, errors = _validate(form)
        if errors:
            context = _form_context(request, session, None, values, errors)
            return templates.TemplateResponse(
                request, "accounts/form.html", context, status_code=422
            )
        account = Account(currency=request.app.state.settings.currency)
        _apply(session, account, values)
        session.add(account)
        session.commit()
        return RedirectResponse(f"/accounts/{account.id}", status_code=303)


@router.get("/{account_id}", response_class=HTMLResponse)
def account_detail(
    request: Request, account_id: int, details_error: str = "", details_saved: str = ""
):
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        context = (
            base_context(request, "accounts")
            | {
                "account": account,
                "summary": balance_for(session, account),
                "today": date.today().isoformat(),
                "snapshot_error": None,
                "tx_count": account.transactions.count(),
                "details_error": details_error,
                "details_saved": bool(details_saved),
                "loan_payments": _loan_payments(session, account),
            }
            | _property_context(session, account)
            | _investment_context(session, account)
        )
        return templates.TemplateResponse(request, "accounts/detail.html", context)


def _loan_payments(session: Session, account: Account) -> dict | None:
    if account.type != AccountType.LOAN:
        return None
    rows = sorted(payments(session, account.id), key=lambda p: p.tx.date, reverse=True)
    year = date.today().year
    this_year = [p for p in rows if p.tx.date.year == year and p.split]
    return {
        "rows": rows[:24],
        "count": len(rows),
        "year": year,
        "interest": sum(p.interest or 0 for p in this_year),
        "capital": sum(p.capital or 0 for p in this_year),
        "pending": sum(1 for p in rows if p.state in (NEW, UPDATE, WAITING)),
    }


def _investment_context(session: Session, account: Account) -> dict:
    trades = session.scalars(
        select(Trade)
        .where(Trade.account_id == account.id)
        .options(selectinload(Trade.asset), selectinload(Trade.transaction))
        .order_by(Trade.date.desc(), Trade.id.desc())
    ).all()
    can_trade = (
        account.purpose == Purpose.INVESTMENT
        and account.tracking_mode == TrackingMode.DETAILED
        and account.type in INVESTMENT_TYPES
    )
    return {
        "trades": trades,
        "trade_count": len(trades),
        "holdings": book(session).for_account(account.id) if trades else [],
        "can_trade": can_trade,
    }


def _property_context(session: Session, account: Account, message: str | None = None) -> dict:
    if account.type != AccountType.REAL_ESTATE:
        return {"is_property": False}
    loans = session.scalars(
        select(Account).where(Account.type == AccountType.LOAN).order_by(Account.name)
    ).all()
    rules = session.scalars(
        select(PropertyRule)
        .where(PropertyRule.property_id == account.id)
        .order_by(PropertyRule.keyword)
    ).all()
    by_year = session.execute(
        select(
            func.strftime("%Y", Transaction.date).label("year"),
            func.coalesce(func.sum(func.max(Transaction.amount, 0)), 0),
            func.coalesce(func.sum(func.min(Transaction.amount, 0)), 0),
            func.count(Transaction.id),
        )
        .where(Transaction.property_id == account.id)
        .group_by("year")
        .order_by(func.strftime("%Y", Transaction.date).desc())
    ).all()
    return {
        "is_property": True,
        "rules": rules,
        "property_years": by_year,
        "property_total": (
            sum(r[1] for r in by_year),
            sum(r[2] for r in by_year),
            sum(r[3] for r in by_year),
        ),
        "rules_message": message,
        "details": account.property_details,
        "loans": loans,
        "contracts": [st for st in rent_status(session) if st.lease.property_id == account.id],
        **_money_put_in(session, account),
    }


def _money_put_in(session: Session, account: Account) -> dict:
    """Investimento and Manutenção lines tagged to the house, newest first, for the house page.
    Display only: Portfolio counts the same lines in the house's cost."""
    ids = cats.with_role(session, cats.INVESTMENT) | cats.with_role(session, cats.IMPROVEMENT)
    lines = session.scalars(
        select(Transaction)
        .where(
            Transaction.property_id == account.id,
            Transaction.category_id.in_(ids or {-1}),
            Transaction.transfer_id.is_(None),
        )
        .options(selectinload(Transaction.category).selectinload(Category.parent))
        .order_by(Transaction.date.desc(), Transaction.id.desc())
    ).all()
    d = account.property_details
    put_in = -sum(t.amount for t in lines)
    cost = None
    if d and d.purchase_price is not None:
        cost = d.purchase_price + (d.purchase_costs or 0) + put_in
    return {"put_in_lines": lines, "put_in_total": put_in, "house_cost": cost}


def _rules_response(request: Request, session: Session, account: Account, message=None):
    context = {"account": account} | _property_context(session, account, message)
    return templates.TemplateResponse(request, "accounts/_property.html", context)


@router.post("/{account_id}/rules", response_class=HTMLResponse)
async def add_rule(request: Request, account_id: int):
    form = await request.form()
    keyword = (form.get("keyword") or "").strip()
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        message = None
        if keyword:
            exists = session.scalar(
                select(PropertyRule).where(
                    PropertyRule.property_id == account.id, PropertyRule.keyword == keyword
                )
            )
            if not exists:
                session.add(PropertyRule(property_id=account.id, keyword=keyword))
                session.commit()
                tagged = apply_rules(session)
                message = _(
                    "Added “%(keyword)s”. %(n)s transactions tagged.", keyword=keyword, n=tagged
                )
        return _rules_response(request, session, account, message)


@router.post("/{account_id}/rules/{rule_id}/delete", response_class=HTMLResponse)
def delete_rule(request: Request, account_id: int, rule_id: int):
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        rule = session.get(PropertyRule, rule_id)
        if rule is None or rule.property_id != account.id:
            raise HTTPException(status_code=404)
        session.delete(rule)
        session.commit()
        message = _(
            "Removed “%(keyword)s”. Transactions already tagged keep their tag; "
            "use Re-tag all to recalculate.",
            keyword=rule.keyword,
        )
        return _rules_response(request, session, account, message)


@router.post("/{account_id}/rules/apply", response_class=HTMLResponse)
def reapply_rules(request: Request, account_id: int):
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        session.execute(Transaction.__table__.update().values(property_id=None))
        tagged = apply_rules(session, only_untagged=False)
        return _rules_response(
            request,
            session,
            account,
            _("Re-tagged all transactions: %(n)s matched a property.", n=tagged),
        )


@router.get("/{account_id}/edit", response_class=HTMLResponse)
def edit_account(request: Request, account_id: int):
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        values = {
            "name": account.name,
            "institution": account.institution.name if account.institution else "",
            "type": account.type,
            "purpose": account.purpose,
            "tracking_mode": account.tracking_mode,
            "opened_on": account.opened_on.isoformat() if account.opened_on else "",
            "opening_balance": cents_to_input(
                abs(account.opening_balance) if account.is_negative else account.opening_balance
            ),
            "notes": account.notes or "",
            "loan_ref": account.loan_ref or "",
            "account_number": account.account_number or "",
            "holder": account.holder or "",
            "url": account.url or "",
            "inactive": "1" if account.inactive else "",
            "checked_on": account.checked_on.isoformat() if account.checked_on else "",
        }
        context = _form_context(request, session, account, values, {})
        return templates.TemplateResponse(request, "accounts/form.html", context)


@router.post("/{account_id}/edit", response_class=HTMLResponse)
async def update_account(request: Request, account_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        values, errors = _validate(form)
        if errors:
            context = _form_context(request, session, account, values, errors)
            return templates.TemplateResponse(
                request, "accounts/form.html", context, status_code=422
            )
        _apply(session, account, values)
        session.flush()
        split_installments(session)  # a new contract number can place more installments
        session.commit()
        return RedirectResponse(f"/accounts/{account.id}", status_code=303)


@router.post("/{account_id}/checked")
def mark_checked(request: Request, account_id: int):
    """ "Checked today": the account counts as up to date in "Due for update" from today."""
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        account.checked_on = date.today()
        session.commit()
    return RedirectResponse(f"/accounts/{account_id}", status_code=303)


@router.post("/{account_id}/archive")
def toggle_archive(request: Request, account_id: int):
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        account.archived = not account.archived
        session.commit()
    return RedirectResponse(f"/accounts/{account_id}", status_code=303)


def _snapshots_response(
    request: Request, session: Session, account: Account, error: str | None, status_code: int = 200
):
    session.refresh(account)
    context = {
        "account": account,
        "summary": balance_for(session, account),
        "today": date.today().isoformat(),
        "snapshot_error": error,
    }
    return templates.TemplateResponse(
        request, "accounts/_balances.html", context, status_code=status_code
    )


@router.post("/{account_id}/balances", response_class=HTMLResponse)
async def add_snapshot(request: Request, account_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        try:
            value = _signed(account.type, parse_money(form.get("value") or ""))
            snap_date = parse_date(form.get("date") or "")
        except MoneyError as exc:
            return _snapshots_response(request, session, account, str(exc), 422)
        except ValueError:
            return _snapshots_response(request, session, account, _("Enter a valid date."), 422)
        existing = session.scalar(
            select(BalanceSnapshot).where(
                BalanceSnapshot.account_id == account.id, BalanceSnapshot.date == snap_date
            )
        )
        if existing:  # one value per day: entering the same date again corrects it
            existing.value = value
        else:
            session.add(BalanceSnapshot(account_id=account.id, date=snap_date, value=value))
        try:
            session.flush()
            split_installments(session)  # that month's installment, if it was waiting
            session.commit()
        except IntegrityError:  # pragma: no cover - guarded above
            session.rollback()
            return _snapshots_response(request, session, account, _("Could not save."), 422)
        return _snapshots_response(request, session, account, None)


@router.post("/{account_id}/balances/{snapshot_id}/delete", response_class=HTMLResponse)
def delete_snapshot(request: Request, account_id: int, snapshot_id: int):
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        snap = session.get(BalanceSnapshot, snapshot_id)
        if snap is None or snap.account_id != account.id:
            raise HTTPException(status_code=404)
        session.delete(snap)
        session.flush()
        split_installments(session)
        session.commit()
        return _snapshots_response(request, session, account, None)


@router.post("/{account_id}/property-details", response_class=HTMLResponse)
async def save_property_details(request: Request, account_id: int):
    """Purchase price and costs, linked mortgage and sale of a property (for its P/L)."""
    form = await request.form()
    with request.app.state.session_factory() as session:
        account = _get_account(session, account_id)
        if account.type != AccountType.REAL_ESTATE:
            raise HTTPException(status_code=400)
        details = account.property_details or PropertyDetails(account_id=account.id)
        errors = []

        def money(name: str) -> int | None:
            text = (form.get(name) or "").strip()
            if not text:
                return None
            try:
                return abs(parse_money(text))
            except MoneyError:
                errors.append(f"“{text}” is not a valid amount.")
                return None

        def day(name: str):
            text = (form.get(name) or "").strip()
            if not text:
                return None
            try:
                return parse_date(text)
            except ValueError:
                errors.append(_("Enter valid dates."))
                return None

        details.purchase_date = day("purchase_date")
        details.purchase_price = money("purchase_price")
        details.purchase_costs = money("purchase_costs") or 0
        details.sold_on = day("sold_on")
        details.sale_price = money("sale_price")
        details.sale_costs = money("sale_costs") or 0
        details.own_home = form.get("own_home") == "1"
        loan_id = form.get("mortgage_account_id") or ""
        loan = session.get(Account, int(loan_id)) if loan_id.isdigit() else None
        details.mortgage_account_id = loan.id if loan and loan.type == AccountType.LOAN else None
        if details.sold_on and details.sale_price is None:
            errors.append(_("Enter the sale price, or clear the sale date."))
        if errors:
            session.rollback()
            return RedirectResponse(
                f"/accounts/{account_id}?details_error={errors[0]}#details", status_code=303
            )
        session.add(details)
        session.commit()
    return RedirectResponse(f"/accounts/{account_id}?details_saved=1#details", status_code=303)
