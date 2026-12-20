from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from wealth_engine.routes.templating import NAV_ITEMS, base_context, templates
from wealth_engine.services.freshness import freshness
from wealth_engine.services.history import (
    History,
    income_sources,
    monthly_flows,
    monthly_positions,
    window_total,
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
    # Every card stops at the end of last month, so the current (incomplete) month is left out.
    month_start = today.replace(day=1)
    end = month_start - timedelta(days=1)
    ago = year_ago(end)
    with request.app.state.session_factory() as session:
        history = History(session)
        now = history.position(end)
        then = history.position(ago)
        trend = monthly_positions(history, end)
        flows = monthly_flows(session, today)
        year_start = month_start.replace(year=month_start.year - 1)
        sources = income_sources(session, year_start, end)
        sinks = income_sources(session, year_start, end, expenses=True, by_group=True)
        stale = freshness(session, today)
    # income, expenses, balance: the last 12 complete months vs the 12 before
    last_m = end.strftime("%Y-%m")
    first_m = f"{end.year - 1}-{end.month + 1:02d}" if end.month < 12 else f"{end.year}-01"
    prev_last = (date.fromisoformat(first_m + "-01") - timedelta(days=1)).strftime("%Y-%m")
    prev_first = f"{int(first_m[:4]) - 1}{first_m[4:]}"

    def window(key: str) -> tuple[int, int]:
        if not flows["months"]:
            return 0, 0
        return (
            window_total(flows, key, first_m, last_m),
            window_total(flows, key, prev_first, prev_last),
        )

    income, income_before = window("income")
    spent, spent_before = window("expenses")
    balance, balance_before = window("balance")
    flow_hint = "Daily accounts, transfers excluded; each category netted per month."
    cards = [
        {
            "title": "Net worth",
            "href": "/accounts",
            "value": now.net_worth,
            "before": then.net_worth,
            "change": _change(now.net_worth, then.net_worth),
            "good_when": "up",
            "hint": "Everything you own minus what you owe, at the end of last month. The % "
            "compares with the same day a year before.",
            "chart": {"kind": "line", "months": trend["months"], "values": trend["net_worth"]},
        },
        {
            "title": "Balance",
            "href": "/spending",
            "value": balance,
            "before": balance_before,
            "change": _change(balance, balance_before),
            "good_when": "up",
            "hint": "Income minus expenses over the last 12 complete months (current month left "
            "out), vs the 12 before. " + flow_hint,
            "chart": {
                "kind": "bars",
                "color": "signed",
                "label": "Balance",
                "months": flows["months"],
                "values": flows.get("balance", []),
                "avg": flows.get("balance_avg", []),
            },
        },
        {
            "title": "Income",
            "href": "/transactions",
            "value": income,
            "before": income_before,
            "change": _change(income, income_before),
            "good_when": "up",
            "hint": "Everything that came in (categories that end the month positive: salary, "
            "rent, refunds…) over the last 12 complete months, vs the 12 before. " + flow_hint,
            "chart": {
                "kind": "bars",
                "color": "green",
                "label": "Income",
                "months": flows["months"],
                "values": flows.get("income", []),
                "avg": flows.get("income_avg", []),
            },
        },
        {
            "title": "Expenses",
            "href": "/spending",
            "value": -spent,
            "before": -spent_before,
            "change": _change(spent, spent_before),
            "good_when": "down",
            "hint": "Everything that went out (categories that end the month negative) over the "
            "last 12 complete months, vs the 12 before. " + flow_hint,
            "chart": {
                "kind": "bars",
                "color": "orange",
                "label": "Spent",
                "months": flows["months"],
                "values": flows.get("expenses", []),
                "avg": flows.get("expenses_avg", []),
            },
        },
        {
            "title": "Debt",
            "href": "/accounts",
            "value": now.debts,
            "before": then.debts,
            "change": _change(abs(now.debts), abs(then.debts)),
            "good_when": "down",
            "hint": "Mortgages and credit cards, at the end of last month. The % compares with the "
            "same day a year before.",
            "chart": {"kind": "line", "months": trend["months"], "values": trend["debts"]},
        },
    ]
    growth = yearly_growth(trend["net_worth"])
    first = next((i for i, g in enumerate(growth) if g is not None), None)
    if first is not None:
        first = max(first, len(growth) - GROWTH_CHART_MONTHS)
    pct_now = cards[0]["change"]["pct"]  # net worth
    if pct_now is not None:
        cards.append(
            {
                "title": "Net worth growth",
                "href": "/accounts",
                "kind": "pct",
                "value": pct_now,
                "target": TARGET_GROWTH_PCT,
                "gap": pct_now - TARGET_GROWTH_PCT,
                "hint": "Change in net worth over the 12 months to the end of last month, vs your "
                "yearly target of "
                f"{TARGET_GROWTH_PCT:g}%.",
            }
        )
        if first is not None:
            cards[-1]["chart"] = {
                "kind": "growth",
                "months": trend["months"][first:],
                "values": growth[first:],
                "amounts": [
                    v - trend["net_worth"][i - 12]
                    for i, v in enumerate(trend["net_worth"])
                    if i >= first
                ],
                "target": TARGET_GROWTH_PCT,
            }
    if sources:
        cards.append(
            {
                "title": "Income sources",
                "href": "/transactions",
                "kind": "donut",
                "value": sum(x["value"] for x in sources),
                "hint": "Where the Income card's money came from over the last 12 complete months: "
                "the top 5 subcategories, with all real estate as one source (gross rent; its "
                "costs are in Expenses) and the rest in Other.",
                "chart": {
                    "kind": "donut",
                    "months": [x["label"] for x in sources],
                    "values": [x["value"] for x in sources],
                },
            }
        )
    if sinks:
        cards.append(
            {
                "title": "Expense breakdown",
                "href": "/spending",
                "kind": "donut",
                "value": -sum(x["value"] for x in sinks),
                "hint": "Where the Expenses card's money went over the last 12 complete months: "
                "the top 5 main categories (Casa, Lazer…), with all real estate costs (IMI, "
                "condomínio, installments…) as one, and the rest in Other.",
                "chart": {
                    "kind": "donut",
                    "months": [x["label"] for x in sinks],
                    "values": [x["value"] for x in sinks],
                },
            }
        )
    if stale:
        cards.append(
            {
                "title": "Due for update",
                "href": "/accounts",
                "kind": "freshness",
                "rows": stale[:10],
                "hint": "The 10 accounts and prices of what you hold that most need updating, "
                "with how long ago each was last updated. Green: within 35 days; yellow: 36–60 "
                "days (a month missed); red: older. Houses are left out.",
            }
        )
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
