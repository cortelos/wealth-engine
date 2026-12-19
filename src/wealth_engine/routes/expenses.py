from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased, selectinload

from wealth_engine.models import Account, Category, Transaction
from wealth_engine.money import parse_money
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services.properties import load_rules, match_property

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
    category: str = "",
    month: str = "",
    property: str = "",
    year: str = "",
    q: str = "",
    page: str = "1",
):
    # Filters come from a form where "All" is an empty value, so parse them leniently.
    no_property = property == "none"
    account, group, category, property, year = (
        _int(v) for v in (account, group, category, property, year)
    )
    page = max(_int(page) or 1, 1)
    parent = aliased(Category)
    with request.app.state.session_factory() as session:
        filters = []
        if account:
            filters.append(Transaction.account_id == account)
        if group:
            filters.append(or_(Category.id == group, Category.parent_id == group))
        if category:
            filters.append(Category.id == category)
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
            )
            .order_by(Transaction.date.desc(), Transaction.id.desc())
            .limit(PAGE_SIZE)
            .offset((page - 1) * PAGE_SIZE)
        ).all()

        accounts = session.scalars(select(Account).order_by(Account.name)).all()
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
            "count": count,
            "money_in": money_in,
            "money_out": money_out,
            "accounts": accounts,
            "groups": groups,
            "properties": properties,
            "filters": {
                "account": account,
                "group": group,
                "category": category,
                "month": month,
                "q": q,
                "property": "none" if no_property else property,
                "year": year,
            },
            "page": page,
            "pages": pages,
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
        )
    )
    if tx is None:
        raise HTTPException(status_code=404)
    return tx


def _row(request: Request, tx: Transaction):
    return templates.TemplateResponse(request, "expenses/_row.html", {"t": tx})


@router.get("/transactions/{tx_id}/row", response_class=HTMLResponse)
def transaction_row(request: Request, tx_id: int):
    with request.app.state.session_factory() as session:
        return _row(request, _load_tx(session, tx_id))


@router.get("/transactions/{tx_id}/edit", response_class=HTMLResponse)
def edit_transaction(request: Request, tx_id: int):
    with request.app.state.session_factory() as session:
        tx = _load_tx(session, tx_id)
        categories = session.scalars(select(Category).options(selectinload(Category.parent))).all()
        categories = sorted(categories, key=lambda c: c.full_name.lower())
        properties = session.scalars(
            select(Account).where(Account.type == "real_estate").order_by(Account.name)
        ).all()
        context = {
            "t": tx,
            "categories": categories,
            "properties": properties,
            "manual_none": False,
        }
        return templates.TemplateResponse(request, "expenses/_edit_row.html", context)


@router.post("/transactions/{tx_id}", response_class=HTMLResponse)
async def save_transaction(request: Request, tx_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        tx = _load_tx(session, tx_id)
        tx.notes = (form.get("notes") or "").strip() or None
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
        session.commit()
        session.expire_all()  # reload category/property relationships after the change
        return _row(request, _load_tx(session, tx_id))
