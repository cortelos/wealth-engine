from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from wealth_engine.models import AppSettings, Trade
from wealth_engine.money import format_money
from wealth_engine.routes.templating import NAV_ITEMS, base_context, templates
from wealth_engine.services.accounts import list_balances, month_spending, totals

router = APIRouter()

COMING_SOON = {
    "portfolio": "See your net worth over time and how it is spread across accounts and assets.",
}


@router.get("/", response_class=HTMLResponse)
def welcome(request: Request):
    settings = request.app.state.settings
    symbol = settings.currency_symbol
    with request.app.state.session_factory() as session:
        prefs = session.get(AppSettings, 1)
        summary = totals(list_balances(session))
        spending = month_spending(session, date.today())
        has_trades = session.scalar(select(Trade.id).limit(1)) is not None
    user_name = prefs.user_name if prefs else None
    has_accounts = summary.account_count > 0

    cards = [
        {
            "title": "Net worth",
            "value": format_money(summary.net_worth, symbol),
            "hint": (
                f"Across {summary.account_count} account"
                f"{'s' if summary.account_count != 1 else ''}, "
                f"after {format_money(summary.debts, symbol)} of debt."
                if has_accounts
                else "Add your accounts to see this."
            ),
            "href": "/accounts",
        },
        {
            "title": "Investments",
            "value": format_money(summary.investments, symbol),
            "hint": "Brokers, crypto, real estate and metals, at your latest prices."
            if has_accounts
            else "Add your investment accounts to see this.",
            "href": "/investments",
        },
        {
            "title": "This month's spending",
            "value": format_money(spending, symbol),
            "hint": f"Spent in {date.today():%B %Y}, excluding transfers.",
            "href": "/transactions",
        },
    ]
    steps = [
        (
            "Add your first account",
            "Bank, savings, broker, crypto, property or mortgage.",
            "/accounts/new",
            has_accounts,
        ),
        (
            "Record an expense",
            "Or import a statement from your bank.",
            "/transactions",
            spending != 0,
        ),
        (
            "Add an investment",
            "Gold, crypto and other assets you buy and sell.",
            "/investments",
            has_trades,
        ),
    ]
    context = base_context(request, "home") | {
        "user_name": user_name,
        "today": date.today(),
        "cards": cards,
        "steps": steps,
    }
    return templates.TemplateResponse(request, "welcome.html", context)


@router.get("/{section}", response_class=HTMLResponse)
def coming_soon(request: Request, section: str):
    if section not in COMING_SOON:
        raise HTTPException(status_code=404)
    title = {key: label for key, label, _ in NAV_ITEMS}[section]
    context = base_context(request, section) | {
        "title": title,
        "description": COMING_SOON[section],
    }
    return templates.TemplateResponse(request, "coming_soon.html", context)
