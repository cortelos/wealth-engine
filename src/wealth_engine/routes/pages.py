from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from wealth_engine.i18n import COOKIE as LANG_COOKIE
from wealth_engine.i18n import LANGUAGES
from wealth_engine.i18n import gettext as _
from wealth_engine.models.settings import AppSettings
from wealth_engine.routes.templating import NAV_ITEMS, base_context, templates
from wealth_engine.services import rents
from wealth_engine.services.freshness import backup_freshness, freshness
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


def trim_chart(chart: dict, first_month: str) -> None:
    """Drop the months before first_month ("YYYY-MM") from a chart and its parallel lists."""
    months = chart["months"]
    cut = next((i for i, m in enumerate(months) if m >= first_month), len(months))
    if not cut:
        return
    for key, value in list(chart.items()):
        if isinstance(value, list) and len(value) == len(months):
            chart[key] = value[cut:]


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
        mix = history.by_type(now)
        then = history.position(ago)
        trend = monthly_positions(history, end)
        flows = monthly_flows(session, today)
        year_start = month_start.replace(year=month_start.year - 1)
        sources = income_sources(session, year_start, end)
        sinks = income_sources(session, year_start, end, expenses=True, by_group=True)
        stale = freshness(session, today)
        rent_rows = [st for st in rents.all_status(session, today) if st.active]
        prefs = session.scalar(select(AppSettings).limit(1))
        charts_from = prefs.charts_from if prefs else None
    backup_row = backup_freshness(request.app.state.settings, today)
    if backup_row:
        stale.insert(0, backup_row)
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
    flow_hint = _("Daily accounts, transfers excluded; each category netted per month.")
    cards = [
        {
            "title": _("Net worth"),
            "href": "/accounts",
            "value": now.net_worth,
            "before": then.net_worth,
            "change": _change(now.net_worth, then.net_worth),
            "good_when": "up",
            "hint": _(
                "Everything you own minus what you owe, at the end of last month. The % "
                "compares with the same day a year before."
            ),
            "chart": {"kind": "line", "months": trend["months"], "values": trend["net_worth"]},
        },
        {
            "title": _("Balance"),
            "href": "/spending",
            "value": balance,
            "before": balance_before,
            "change": _change(balance, balance_before),
            "good_when": "up",
            "hint": _(
                "Income minus expenses over the last 12 complete months (current month left "
                "out), vs the 12 before. "
            )
            + flow_hint,
            "chart": {
                "kind": "bars",
                "color": "signed",
                "label": _("Balance"),
                "months": flows["months"],
                "values": flows.get("balance", []),
                "avg": flows.get("balance_avg", []),
            },
        },
        {
            "title": _("Income"),
            "href": "/transactions",
            "value": income,
            "before": income_before,
            "change": _change(income, income_before),
            "good_when": "up",
            "hint": _(
                "Everything that came in (categories that end the month positive: salary, "
                "rent, refunds…) over the last 12 complete months, vs the 12 before. "
            )
            + flow_hint,
            "chart": {
                "kind": "bars",
                "color": "green",
                "label": _("Income"),
                "months": flows["months"],
                "values": flows.get("income", []),
                "avg": flows.get("income_avg", []),
            },
        },
        {
            "title": _("Expenses"),
            "href": "/spending",
            "value": -spent,
            "before": -spent_before,
            "change": _change(spent, spent_before),
            "good_when": "down",
            "hint": _(
                "Everything that went out (categories that end the month negative) over the "
                "last 12 complete months, vs the 12 before. "
            )
            + flow_hint,
            "chart": {
                "kind": "bars",
                "color": "orange",
                "label": _("Spent"),
                "months": flows["months"],
                "values": flows.get("expenses", []),
                "avg": flows.get("expenses_avg", []),
            },
        },
        {
            "title": _("Debt"),
            "href": "/accounts",
            "value": now.debts,
            "before": then.debts,
            "change": _change(abs(now.debts), abs(then.debts)),
            "good_when": "down",
            "hint": _(
                "Mortgages and credit cards, at the end of last month. The % compares with the "
                "same day a year before."
            ),
            "chart": {"kind": "line", "months": trend["months"], "values": trend["debts"]},
        },
    ]
    if charts_from:
        for card in cards:
            trim_chart(card["chart"], charts_from)
    growth = yearly_growth(trend["net_worth"])
    first = next((i for i, g in enumerate(growth) if g is not None), None)
    if first is not None:
        first = max(first, len(growth) - GROWTH_CHART_MONTHS)
    pct_now = cards[0]["change"]["pct"]  # net worth
    if pct_now is not None:
        cards.append(
            {
                "title": _("Net worth growth"),
                "href": "/accounts",
                "kind": "pct",
                "value": pct_now,
                "target": TARGET_GROWTH_PCT,
                "gap": pct_now - TARGET_GROWTH_PCT,
                "hint": _(
                    "Change in net worth over the 12 months to the end of last month, vs your "
                    "yearly target of %(target)s%%.",
                    target=f"{TARGET_GROWTH_PCT:g}",
                ),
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
    if mix:
        cards.insert(  # 4th, right after Income
            3,
            {
                "title": _("Asset mix"),
                "href": "/accounts",
                "kind": "donut",
                "value": sum(x["value"] for x in mix),
                "caption": _("by account type"),
                "hint": _(
                    "Everything you own at the end of last month, by account type: day-to-day "
                    "and savings accounts, investments, crypto, metals and houses at their value "
                    "(mortgages and cards are in Debt). The 5 biggest types, the rest in Other."
                ),
                "chart": {
                    "kind": "donut",
                    "months": [x["label"] for x in mix],
                    "has_other": bool(mix[-1].get("other")),
                    "values": [x["value"] for x in mix],
                },
            },
        )
    if sources:
        cards.append(
            {
                "title": _("Income sources"),
                "href": "/transactions",
                "kind": "donut",
                "value": sum(x["value"] for x in sources),
                "hint": _(
                    "Where the Income card's money came from over the last 12 complete months: "
                    "the top 5 subcategories, with all real estate as one source (gross rent; its "
                    "costs are in Expenses) and the rest in Other."
                ),
                "chart": {
                    "kind": "donut",
                    "months": [x["label"] for x in sources],
                    "has_other": bool(sources[-1].get("other")),
                    "values": [x["value"] for x in sources],
                },
            }
        )
    if sinks:
        cards.append(
            {
                "title": _("Expense breakdown"),
                "href": "/spending",
                "kind": "donut",
                "value": -sum(x["value"] for x in sinks),
                "hint": _(
                    "Where the Expenses card's money went over the last 12 complete months: "
                    "the top 5 main categories (Casa, Lazer…), with all real estate costs (IMI, "
                    "condomínio, installments…) as one, and the rest in Other."
                ),
                "chart": {
                    "kind": "donut",
                    "months": [x["label"] for x in sinks],
                    "has_other": bool(sinks[-1].get("other")),
                    "values": [x["value"] for x in sinks],
                },
            }
        )
    if stale:
        cards.append(
            {
                "title": _("Due for update"),
                "href": "/accounts",
                "kind": "freshness",
                "rows": stale[:10],
                "hint": _(
                    "The 10 accounts and prices of what you hold that most need updating, "
                    "with how long ago each was last updated. Green: within 35 days; yellow: 36–60 "
                    "days (a month missed); red: older. Houses are left out. A Backup row "
                    "appears when the last backup is more than 2 days old."
                ),
            }
        )
    if rent_rows:
        cards.append(
            {
                "title": _("Rents"),
                "href": "/rents",
                "kind": "rents",
                "rows": rent_rows,
                "hint": _(
                    "Your rent contracts, the most days late first. Red: a month not paid "
                    "after its due day and days of grace; yellow: due now; green: paid. "
                    "Any payment counts as paid, whatever the amount."
                ),
            }
        )
    charts = []
    for card in cards:
        card["chart_ids"] = []
        for key in ("chart",):
            if key in card and len(card[key]["months"]) > 1:
                card["chart_ids"].append(len(charts))
                charts.append(card[key])
    context = base_context(request, "home") | {
        "cards": cards,
        "ago": ago,
        "charts": charts,
        "today_date": today,
    }
    return templates.TemplateResponse(request, "welcome.html", context)


@router.get("/lang/{code}")
def switch_language(request: Request, code: str):
    """EN | PT switch: remember the choice in a cookie and go back to the page."""
    if code not in LANGUAGES:
        raise HTTPException(status_code=404)
    back = request.headers.get("referer") or "/"
    if not back.startswith(str(request.base_url)):
        back = "/"
    response = RedirectResponse(back, status_code=303)
    response.set_cookie(LANG_COOKIE, code, max_age=10 * 365 * 24 * 3600, samesite="lax")
    return response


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
