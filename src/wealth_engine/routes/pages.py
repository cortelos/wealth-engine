from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from wealth_engine.routes.templating import NAV_ITEMS, base_context, templates
from wealth_engine.services.accounts import list_balances, totals
from wealth_engine.services.history import (
    History,
    expenses_between,
    monthly_expenses,
    monthly_positions,
    year_ago,
)

router = APIRouter()

COMING_SOON = {}
TARGET_GROWTH_PCT = 6.0  # André's yearly net worth growth target
GROWTH_CHART_MONTHS = 24  # the growth chart shows only the last 2 years


def yearly_growth(values: list[int]) -> list[float | None]:
    """Each month's change vs 12 months earlier, in %; None while there is no base."""
    out: list[float | None] = []
    for i, v in enumerate(values):
        base = values[i - 12] if i >= 12 else None
        out.append(round((v - base) / abs(base) * 100, 2) if base else None)
    return out


def _change(now: int, before: int) -> dict:
    diff = now - before
    pct = diff / abs(before) * 100 if before else None
    return {"diff": diff, "pct": pct}


@router.get("/", response_class=HTMLResponse)
def welcome(request: Request):
    today = date.today()
    ago = year_ago(today)
    with request.app.state.session_factory() as session:
        summary = totals(list_balances(session))
        history = History(session)
        then = history.position(ago)
        trend = monthly_positions(history, today)
        expense_trend = monthly_expenses(session, today)
        spent = expenses_between(session, ago + timedelta(days=1), today)
        spent_before = expenses_between(session, year_ago(ago) + timedelta(days=1), ago)
    cards = [
        {
            "title": "Net worth",
            "href": "/accounts",
            "value": summary.net_worth,
            "before": then.net_worth,
            "change": _change(summary.net_worth, then.net_worth),
            "good_when": "up",
            "hint": "Everything you own minus what you owe. The % compares with a year ago.",
        },
        {
            "title": "Expenses",
            "href": "/spending",
            "value": spent,
            "before": spent_before,
            "change": _change(abs(spent), abs(spent_before)),
            "good_when": "down",
            "hint": "Last 12 months vs the 12 before, daily accounts, transfers excluded.",
        },
        {
            "title": "Debt",
            "href": "/accounts",
            "value": summary.debts,
            "before": then.debts,
            "change": _change(abs(summary.debts), abs(then.debts)),
            "good_when": "down",
            "hint": "Mortgages and credit cards. The % compares with a year ago.",
        },
    ]
    missing_debt = [a for a in then.missing if a.is_debt]
    cards[0]["missing"] = then.missing
    cards[2]["missing"] = missing_debt
    cards[0]["chart"] = {"kind": "line", "months": trend["months"], "values": trend["net_worth"]}
    cards[1]["chart"] = {"kind": "bars", **expense_trend}
    cards[2]["chart"] = {"kind": "line", "months": trend["months"], "values": trend["debts"]}
    growth = yearly_growth(trend["net_worth"])
    first = next((i for i, g in enumerate(growth) if g is not None), None)
    if first is not None:
        first = max(first, len(growth) - GROWTH_CHART_MONTHS)
    pct_now = cards[0]["change"]["pct"]
    if pct_now is not None:
        cards.append(
            {
                "title": "Net worth growth",
                "href": "/accounts",
                "kind": "pct",
                "value": pct_now,
                "target": TARGET_GROWTH_PCT,
                "gap": pct_now - TARGET_GROWTH_PCT,
                "hint": "Change in net worth over the last 12 months, vs your yearly target of "
                f"{TARGET_GROWTH_PCT:g}%.",
            }
        )
        if first is not None:
            cards[-1]["chart"] = {
                "kind": "growth",
                "months": trend["months"][first:],
                "values": growth[first:],
                "target": TARGET_GROWTH_PCT,
            }
    charts = []
    for card in cards:
        card["chart_ids"] = []
        for key in ("chart",):
            if key in card and len(card[key]["months"]) > 1:
                card["chart_ids"].append(len(charts))
                charts.append(card[key])
    context = base_context(request, "home") | {"cards": cards, "ago": ago, "charts": charts}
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
