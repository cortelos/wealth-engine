from datetime import date, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from wealth_engine.i18n import _
from wealth_engine.models import Account, Category
from wealth_engine.models.accounts import ACCOUNT_TYPE_LABELS
from wealth_engine.models.settings import AppSettings
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services.categories import roles as category_roles
from wealth_engine.services.spending import (
    DAILY_TYPES,
    SpendingFilters,
    category_months,
    expense_slices,
    income_slices,
    rolling_twelve_months,
    spending_summary,
)

router = APIRouter()

FILTER_KEYS = ("type", "account", "group", "category", "not_group", "not", "property")


def _ints(values: list[str]) -> list[int]:
    out = []
    for v in values:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            pass
    return out


def _spending_from(session) -> str | None:
    prefs = session.scalar(select(AppSettings).limit(1))
    return prefs.spending_from if prefs else None


def _add_months(day: date, months: int) -> date:
    """First-of-month arithmetic: _add_months(date(2026, 12, 1), -11) == date(2026, 1, 1)."""
    total = day.year * 12 + day.month - 1 + months
    return date(total // 12, total % 12 + 1, 1)


def _filters(request: Request) -> tuple[SpendingFilters, bool]:
    params = request.query_params
    filtered = any(params.get(k) for k in FILTER_KEYS) or "applied" in params
    houses = params.getlist("property")
    return SpendingFilters(
        accounts=_ints(params.getlist("account")),
        account_types=[t for t in params.getlist("type") if t],
        groups=_ints(params.getlist("group")),
        categories=_ints(params.getlist("category")),
        not_groups=_ints(params.getlist("not_group")),
        not_categories=_ints(params.getlist("not")),
        properties=_ints(houses),
        no_property="none" in houses,
    ), filtered


@router.get("/spending/category/{category_id}")
def category_series(request: Request, category_id: int):
    """Monthly totals of one sub-category plus its 12-month average, for the popup chart."""
    f, filtered = _filters(request)
    with request.app.state.session_factory() as session:
        category = session.get(Category, category_id)
        if category is None:
            return JSONResponse({"error": "No such category"}, status_code=404)
        if not filtered:
            f.accounts = list(
                session.scalars(select(Account.id).where(Account.type.in_(DAILY_TYPES)))
            )
        data = category_months(session, f, category_id, date.today().strftime("%Y-%m"))
        start = _spending_from(session)
        if start:
            data["points"] = [p for p in data["points"] if p["month"] >= start]
        name = f"{category.parent.name} › {category.name}" if category.parent else category.name
        key = "category" if category.parent_id else "group"
        link = {key: category_id} | ({"account": f.accounts[0]} if len(f.accounts) == 1 else {})
        return data | {"name": name, "transactions": "/transactions?" + urlencode(link)}


@router.get("/spending", response_class=HTMLResponse)
def spending_page(request: Request):
    f, filtered = _filters(request)
    # the cards, pies and table cover the last 12 completed months
    today = date.today()
    period_end = today.replace(day=1) - timedelta(days=1)  # last day of last month
    period_start = _add_months(period_end.replace(day=1), -11)
    f.date_from, f.date_to = period_start, period_end
    with request.app.state.session_factory() as session:
        all_accounts = session.scalars(select(Account)).all()
        if not filtered:
            # default view: everyday accounts (current, cash, credit card)
            f.accounts = [a.id for a in all_accounts if a.type in DAILY_TYPES]
        accounts = session.scalars(
            select(Account).where(Account.type != "real_estate").order_by(Account.name)
        ).all()
        summary = spending_summary(session, f)
        roles = category_roles(session)
        # the same 12 months a year earlier, for the trend on the cards
        prev = SpendingFilters(**f.__dict__)
        prev.date_from = _add_months(period_start, -12)
        prev.date_to = _add_months(period_end.replace(day=1), -11) - timedelta(days=1)
        previous = spending_summary(session, prev)
        # each line's total a year earlier, for the change column
        prev_net = {f"g{g.category_id}": g.net for g in previous.groups} | {
            f"c{c.category_id}": c.net for g in previous.groups for c in g.children
        }
        # completed months only: the current month is left out until it's over
        this_month = date.today().strftime("%Y-%m")
        start = _spending_from(session) or ""
        series = [p for p in rolling_twelve_months(session, f) if start <= p["month"] < this_month]
        present_types = sorted(
            {a.type for a in accounts},
            key=lambda t: (t not in DAILY_TYPES, ACCOUNT_TYPE_LABELS.get(t, t)),
        )
        properties = session.scalars(
            select(Account).where(Account.type == "real_estate").order_by(Account.name)
        ).all()
        groups = session.scalars(
            select(Category)
            .where(Category.parent_id.is_(None))
            .options(selectinload(Category.children))
            .order_by(Category.name)
        ).all()

        # Links into Transactions for one category (that page takes one value per filter).
        base = {}
        if len(f.accounts) == 1:
            base["account"] = f.accounts[0]
        if f.no_property and not f.properties:
            base["property"] = "none"
        elif len(f.properties) == 1 and not f.no_property:
            base["property"] = f.properties[0]

        def tx_link(category_id: int | None, group: bool = False) -> str | None:
            if category_id is None:
                return None
            key = "group" if group else "category"
            return "/transactions?" + urlencode(base | {key: category_id})

        context = base_context(request, "spending") | {
            "summary": summary,
            "series": series,
            "pies": {
                "income": income_slices(summary, roles),
                "expenses": expense_slices(summary, roles=roles),
            },
            "current_month": date.today().strftime("%Y-%m"),
            "latest": series[-1] if series else None,
            "period_from": f.date_from,
            "period_to": f.date_to,
            "previous": previous,
            "prev_net": prev_net,
            "prev_from": prev.date_from,
            "prev_to": prev.date_to,
            "f": f,
            "accounts": accounts,
            "account_options": [(a.id, a.name) for a in accounts],
            "group_options": [(g.id, g.name) for g in groups],
            "category_options": [
                (c.id, f"{g.name} › {c.name}")
                for g in groups
                for c in sorted(g.children, key=lambda c: c.name.lower())
            ],
            "group_off": f.not_groups,
            "category_off": f.not_categories,
            "house_options": [("none", _("Not linked to a house"))]
            + [(p.id, p.name) for p in properties],
            "house_selected": (["none"] if f.no_property else []) + f.properties,
            "account_types": [(t, ACCOUNT_TYPE_LABELS.get(t, t)) for t in present_types],
            "properties": properties,
            "groups": groups,
            "tx_link": tx_link,
            "exact_link": len(f.accounts) <= 1,
        }
        return templates.TemplateResponse(request, "spending/index.html", context)
