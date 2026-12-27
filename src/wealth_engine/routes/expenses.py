from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased, selectinload

from wealth_engine.i18n import _, format_date
from wealth_engine.models import Account, Car, Category, RowStatus, StagedRow, Transaction
from wealth_engine.money import format_money, parse_money
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services.investments import LINK_PREFIX, trades_by_transaction
from wealth_engine.services.loans import PREFIX as LOAN_PREFIX
from wealth_engine.services.loans import refresh as split_installments
from wealth_engine.services.properties import load_rules, match_property
from wealth_engine.services.rents import PREFIX as DEPOSIT_PREFIX
from wealth_engine.services.rents import refresh as match_rents
from wealth_engine.services.transfers import link, partner, partner_accounts, unlink

router = APIRouter()
PAGE_SIZE = 100


def _int(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _month_bounds(month: str) -> tuple[date, date] | None:
    try:
        year, mon = (int(p) for p in month.split("-"))
        start = date(year, mon, 1)
    except (ValueError, TypeError):
        return None
    end = date(year + 1, 1, 1) if mon == 12 else date(year, mon + 1, 1)
    return start, end


@router.get("/expenses")
def old_expenses_url(request: Request):
    """The page used to be called Expenses; keep old links and bookmarks working."""
    query = request.url.query
    return RedirectResponse("/transactions" + (f"?{query}" if query else ""), status_code=301)


@router.get("/transactions", response_class=HTMLResponse)
def transactions_page(
    request: Request,
    account: str = "",
    group: str = "",
    month: str = "",
    property: str = "",
    year: str = "",
    q: str = "",
    page: str = "1",
):
    # Filters come from a form where "All" is an empty value, so parse them leniently.
    no_property = property == "none"
    account, group, property, year = (_int(v) for v in (account, group, property, year))
    # Sub-categories: ?category=1&category=2 shows only those, ?not=3 shows all but those.
    params = request.query_params
    chosen = [i for i in (_int(v) for v in params.getlist("category")) if i]
    excluded = [i for i in (_int(v) for v in params.getlist("not")) if i]
    page = max(_int(page) or 1, 1)
    parent = aliased(Category)
    with request.app.state.session_factory() as session:
        filters = []
        if account:
            filters.append(Transaction.account_id == account)
        if group:
            filters.append(or_(Category.id == group, Category.parent_id == group))
        if "none" in params.getlist("category"):  # lines with no category (Settings links here)
            filters.append(Transaction.category_id.is_(None))
        elif chosen:
            filters.append(Category.id.in_(chosen))
        elif excluded:
            filters.append(
                or_(Transaction.category_id.is_(None), Transaction.category_id.not_in(excluded))
            )
        if no_property:
            filters.append(Transaction.property_id.is_(None))
        elif property:
            filters.append(Transaction.property_id == property)
        if year:
            filters.append(Transaction.date >= date(year, 1, 1))
            filters.append(Transaction.date < date(year + 1, 1, 1))
        bounds = _month_bounds(month) if month else None
        if bounds:
            filters.append(Transaction.date >= bounds[0])
            filters.append(Transaction.date < bounds[1])
        if q.strip():
            like = f"%{q.strip()}%"
            filters.append(
                or_(
                    Transaction.notes.ilike(like),
                    Transaction.description.ilike(like),
                    Category.name.ilike(like),
                    parent.name.ilike(like),
                )
            )

        base = (
            select(Transaction)
            .outerjoin(Category, Transaction.category_id == Category.id)
            .outerjoin(parent, Category.parent_id == parent.id)
            .where(*filters)
        )
        sub = base.with_only_columns(Transaction.amount).subquery()
        count, money_in, money_out = session.execute(
            select(
                func.count(),
                func.coalesce(func.sum(func.max(sub.c.amount, 0)), 0),
                func.coalesce(func.sum(func.min(sub.c.amount, 0)), 0),
            )
        ).one()
        rows = session.scalars(
            base.options(
                selectinload(Transaction.category).selectinload(Category.parent),
                selectinload(Transaction.account),
                selectinload(Transaction.property),
                selectinload(Transaction.car),
            )
            .order_by(Transaction.date.desc(), Transaction.id.desc())
            .limit(PAGE_SIZE)
            .offset((page - 1) * PAGE_SIZE)
        ).all()

        # open money accounts; an archived one only while it's the chosen filter
        accounts = [
            a
            for a in session.scalars(
                select(Account).where(Account.type != "real_estate").order_by(Account.name)
            )
            if not a.archived or a.id == account
        ]
        properties = session.scalars(
            select(Account).where(Account.type == "real_estate").order_by(Account.name)
        ).all()
        groups = session.scalars(
            select(Category)
            .where(Category.parent_id.is_(None))
            .options(selectinload(Category.children))
            .order_by(Category.name)
        ).all()
        pages = max((count + PAGE_SIZE - 1) // PAGE_SIZE, 1)
        context = base_context(request, "transactions") | {
            "rows": rows,
            "partners": partner_accounts(session, rows),
            "trades": trades_by_transaction(session, rows),
            "count": count,
            "money_in": money_in,
            "money_out": money_out,
            "accounts": accounts,
            "groups": groups,
            "properties": properties,
            "filters": {
                "account": account,
                "group": group,
                "categories": chosen,
                "excluded": excluded,
                "month": month,
                "q": q,
                "property": "none" if no_property else property,
                "year": year,
            },
            "page": page,
            "pages": pages,
            "qs": urlencode([(k, v) for k, v in params.multi_items() if k != "page"]),
        }
        return templates.TemplateResponse(request, "expenses/list.html", context)


def _load_tx(session, tx_id: int) -> Transaction:
    tx = session.scalar(
        select(Transaction)
        .where(Transaction.id == tx_id)
        .options(
            selectinload(Transaction.category).selectinload(Category.parent),
            selectinload(Transaction.account),
            selectinload(Transaction.property),
            selectinload(Transaction.car),
        )
    )
    if tx is None:
        raise HTTPException(status_code=404)
    return tx


def _row(request: Request, session, tx: Transaction, note: str | None = None):
    context = {
        "t": tx,
        "partners": partner_accounts(session, [tx]),
        "trades": trades_by_transaction(session, [tx]),
        "note": note,
    }
    return templates.TemplateResponse(request, "expenses/_row.html", context)


def _money_accounts(session) -> list[Account]:
    """Accounts money can sit in (houses are tagged on transactions, not moved into)."""
    return session.scalars(
        select(Account)
        .where(Account.type != "real_estate", Account.archived.is_(False))
        .order_by(Account.name)
    ).all()


def _categories(session) -> list[Category]:
    categories = session.scalars(select(Category).options(selectinload(Category.parent))).all()
    return sorted(categories, key=lambda c: c.full_name.lower())


@router.get("/transactions/{tx_id}/row", response_class=HTMLResponse)
def transaction_row(request: Request, tx_id: int):
    with request.app.state.session_factory() as session:
        return _row(request, session, _load_tx(session, tx_id))


@router.get("/transactions/new", response_class=HTMLResponse)
def new_transaction_form(request: Request, account: str = "", error: str = ""):
    with request.app.state.session_factory() as session:
        context = base_context(request, "transactions") | {
            "accounts": _money_accounts(session),
            "categories": _categories(session),
            "properties": session.scalars(
                select(Account).where(Account.type == "real_estate").order_by(Account.name)
            ).all(),
            "cars": session.scalars(select(Car).order_by(Car.name)).all(),
            "values": {"account": _int(account), "date": date.today().isoformat()},
            "error": error,
        }
        return templates.TemplateResponse(request, "expenses/new.html", context)


@router.post("/transactions/new")
async def create_transaction(request: Request):
    form = await request.form()
    with request.app.state.session_factory() as session:
        account = session.get(Account, _int(form.get("account_id") or "") or 0)
        values = {k: form.get(k) or "" for k in form.keys()}
        error = None
        try:
            amount = parse_money(form.get("amount") or "")
            day = date.fromisoformat(form.get("date") or "")
        except ValueError:
            error = _("Type a date and an amount, e.g. -12,50 for money out.")
        if account is None or account.type == "real_estate":
            error = _("Choose the account the money moved in.")
        elif not error and amount == 0:
            error = _("The amount can't be zero.")
        target = session.get(Account, _int(form.get("transfer_account_id") or "") or 0)
        if not error and target is not None and target.id == account.id:
            error = _("A transfer needs two different accounts.")
        if error:
            context = base_context(request, "transactions") | {
                "accounts": _money_accounts(session),
                "categories": _categories(session),
                "properties": session.scalars(
                    select(Account).where(Account.type == "real_estate").order_by(Account.name)
                ).all(),
                "cars": session.scalars(select(Car).order_by(Car.name)).all(),
                "values": values
                | {"account": account.id if account else None, "date": values.get("date")},
                "error": error,
            }
            return templates.TemplateResponse(
                request, "expenses/new.html", context, status_code=422
            )
        category_id = _int(form.get("category_id") or "")
        property_id = _int(form.get("property_id") or "")
        car_id = _int(form.get("car_id") or "")
        tx = Transaction(
            account_id=account.id,
            date=day,
            amount=amount,
            notes=(form.get("notes") or "").strip() or None,
            category_id=category_id if category_id and session.get(Category, category_id) else None,
            property_id=property_id if property_id and session.get(Account, property_id) else None,
            car_id=car_id if car_id and session.get(Car, car_id) else None,
            source="manual",
        )
        session.add(tx)
        session.flush()
        if target is not None:
            link(session, tx, target)
        split_installments(session)
        match_rents(session)
        session.commit()
    return RedirectResponse(f"/transactions?account={account.id}", status_code=303)


@router.post("/transactions/{tx_id}/delete", response_class=HTMLResponse)
def delete_transaction(request: Request, tx_id: int):
    """Delete a line. An imported one stays in its import as an ignored row, so a later
    import of the same bank file never brings it back. Lines split or linked by the app
    (mortgage interest/capital, rent deposit, trades) can't be deleted here."""
    with request.app.state.session_factory() as session:
        tx = _load_tx(session, tx_id)
        if not can_delete(tx):
            raise HTTPException(
                status_code=400, detail=_("This line is linked by the app and can't be deleted.")
            )
        for row in session.scalars(
            select(StagedRow).where(
                or_(StagedRow.transaction_id == tx.id, StagedRow.duplicate_of_id == tx.id)
            )
        ):
            row.transaction_id = row.duplicate_of_id = None
            row.status = RowStatus.IGNORED
            row.suggestion = "deleted"
        for car in session.scalars(select(Car).where(Car.purchase_tx_id == tx.id)):
            car.purchase_tx_id = None
        unlink(session, tx)
        session.delete(tx)
        session.flush()
        match_rents(session)
        session.commit()
        return HTMLResponse("")


def can_delete(tx: Transaction) -> bool:
    if tx.source in ("manual", "import"):
        return not (tx.transfer_id or "").startswith((LINK_PREFIX, LOAN_PREFIX, DEPOSIT_PREFIX))
    return False


@router.get("/transactions/{tx_id}/edit", response_class=HTMLResponse)
def edit_transaction(request: Request, tx_id: int):
    with request.app.state.session_factory() as session:
        tx = _load_tx(session, tx_id)
        categories = _categories(session)
        other = partner(session, tx)
        properties = session.scalars(
            select(Account).where(Account.type == "real_estate").order_by(Account.name)
        ).all()
        context = {
            "t": tx,
            "categories": categories,
            "properties": properties,
            "cars": session.scalars(select(Car).order_by(Car.name)).all(),
            "can_delete": can_delete(tx),
            "manual_none": False,
            "accounts": [a for a in _money_accounts(session) if a.id != tx.account_id],
            "transfer_account_id": other.account_id if other else None,
            "trade": trades_by_transaction(session, [tx]).get(tx.id),
        }
        return templates.TemplateResponse(request, "expenses/_edit_row.html", context)


@router.post("/transactions/{tx_id}", response_class=HTMLResponse)
async def save_transaction(request: Request, tx_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        tx = _load_tx(session, tx_id)
        tx.notes = (form.get("notes") or "").strip() or None
        try:
            tx.date = date.fromisoformat((form.get("date") or "").strip())
        except ValueError:
            pass  # keep the old date if it can't be read
        if (form.get("amount") or "").strip():
            try:
                tx.amount = parse_money(form.get("amount"))
            except ValueError:
                pass  # keep the old amount if it can't be read
        category_id = _int(form.get("category_id") or "")
        if category_id is None or session.get(Category, category_id):
            tx.category_id = category_id
        choice = form.get("property_id") or ""
        if choice == "auto":
            tx.property_id = match_property(load_rules(session), tx.notes, tx.description)
        else:
            property_id = _int(choice)
            prop = session.get(Account, property_id) if property_id else None
            tx.property_id = prop.id if prop and prop.type == "real_estate" else None
        if "car_id" in form:
            car_id = _int(form.get("car_id") or "")
            tx.car_id = car_id if car_id and session.get(Car, car_id) else None
        note = None
        own_link = (LINK_PREFIX, LOAN_PREFIX, DEPOSIT_PREFIX)  # set by trades, loans, rents
        if "transfer_account_id" in form and not (tx.transfer_id or "").startswith(own_link):
            target = session.get(Account, _int(form.get("transfer_account_id") or "") or 0)
            if target is not None and target.id != tx.account_id:
                session.flush()
                other, created = link(session, tx, target)
                note = (
                    _(
                        "Added %(amount)s to %(account)s.",
                        amount=format_money(other.amount),
                        account=target.name,
                    )
                    if created
                    else _(
                        "Linked to the matching line in %(account)s (%(date)s).",
                        account=target.name,
                        date=format_date(other.date, "%d %b"),
                    )
                )
            elif target is None and tx.transfer_id:
                unlink(session, tx)
                note = _("No longer a transfer.")
        session.flush()
        split_installments(session)  # e.g. a line just put under Prestação
        match_rents(session)  # e.g. a line just put under Renda
        session.commit()
        session.expire_all()  # reload category/property relationships after the change
        return _row(request, session, _load_tx(session, tx_id), note)
