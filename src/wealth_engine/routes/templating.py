from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from wealth_engine import __version__
from wealth_engine.config import PACKAGE_DIR
from wealth_engine.i18n import (
    HTML_LANG,
    LANGUAGES,
    MONTHS,
    N_,
    format_date,
    get_language,
    gettext,
    plural_form,
)
from wealth_engine.money import cents_to_input, format_money, format_money_whole, format_number
from wealth_engine.services.suggest import contract_key

templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")
templates.env.globals["app_version"] = __version__
templates.env.filters["money"] = format_money
templates.env.filters["money0"] = format_money_whole
templates.env.filters["cents_input"] = cents_to_input
templates.env.filters["dt"] = format_date
templates.env.filters["num"] = format_number


def format_month(key: str, fmt: str = "%b %Y") -> str:
    """ "2026-12" as "Dec 2026" (in the current language)."""
    from datetime import date

    return format_date(date(int(key[:4]), int(key[5:7]), 1), fmt)


templates.env.filters["month"] = format_month


def _t(message: str, **values) -> Markup:
    """Template _(): translations are trusted text (like the template itself); values are
    escaped."""
    return Markup(gettext(message)) % values if values else Markup(gettext(message))


def _nt(singular: str, plural: str, n: int, **values) -> Markup:
    values.setdefault("num", n)
    return Markup(plural_form(singular, plural, n)) % values


templates.env.policies["json.dumps_kwargs"] = {"sort_keys": True, "default": str}  # LazyText
templates.env.globals.update(
    _=_t,
    gettext=_t,
    ngettext=_nt,
    lang=get_language,
    html_lang=lambda: HTML_LANG[get_language()],
    languages=LANGUAGES,
)
templates.env.filters["merchant_key"] = contract_key

# Texts used by the chart scripts (static/js). Their translations reach the browser as
# window.I18N, so window.t("Spent") returns the text in the current language.
JS_TEXTS = [
    N_("12-month average"),
    N_("12-month growth"),
    N_("All except %s"),
    N_("All sub-categories"),
    N_("Balance"),
    N_("Balance that month"),
    N_("Couldn't load this category."),
    N_("Expenses"),
    N_("Growth in €"),
    N_("Hide the table"),
    N_("Income"),
    N_("Money put in"),
    N_("Saved so far"),
    N_("Battery range"),
    N_("% of first reading"),
    N_("kWh produced"),
    N_("kWh produced, 12-month average"),
    N_("Monthly saving, 12-month average"),
    N_("per month"),
    N_("Investment"),
    N_("Used yourself"),
    N_("Sold"),
    N_("Month"),
    N_("Nothing in this category for the selected accounts."),
    N_("Others"),
    N_("Received"),
    N_("Received that month"),
    N_("selected"),
    N_("Received per month, completed months only. Last 12 months average: %s a month."),
    N_("Show as a table"),
    N_("Spent"),
    N_("Spent that month"),
    N_("Spent per month, completed months only. Last 12 months average: %s a month."),
    N_("Target %s%"),
    N_("Total"),
    N_("Total value"),
    N_("Km per year"),
    N_("Per month"),
    N_("Last 12 months"),
    N_("With energy"),
    N_("With amortisation (right)"),
    N_("Without energy"),
    N_("That month"),
    N_("Value"),
]
JS_LOCALES = {"pt": "pt-PT", "en": "en-IE"}


def js_i18n() -> dict:
    lang = get_language()
    return {
        "texts": {text: gettext(text) for text in JS_TEXTS},
        "months": MONTHS[lang],
        "locale": JS_LOCALES[lang],
    }


templates.env.globals["js_i18n"] = js_i18n


def backup_problem(request: Request) -> str | None:
    """Why the latest backup failed (shown on every page until a good one is made)."""
    from wealth_engine.services.backup import problem

    message = problem(request.app.state.settings)
    return gettext(message) if message else None


templates.env.globals["backup_problem"] = backup_problem


def asset_version(path: str) -> str:
    """File modification time, so the browser reloads CSS/JS after a change."""
    try:
        return str(int((PACKAGE_DIR / "static" / path).stat().st_mtime))
    except OSError:
        return __version__


templates.env.globals["asset_version"] = asset_version

# Sections shown in the navigation.
NAV_ITEMS = [
    ("home", N_("Home"), "/"),
    ("accounts", N_("Accounts"), "/accounts"),
    ("portfolio", N_("Portfolio"), "/portfolio"),
    ("rents", N_("Rents"), "/rents"),
    ("solar", N_("Solar"), "/solar"),
    ("cars", N_("Cars"), "/cars"),
    ("investments", N_("Investments"), "/investments"),
    ("transactions", N_("Transactions"), "/transactions"),
    ("spending", N_("Spending"), "/spending"),
    ("imports", N_("Import"), "/imports"),
    ("settings", N_("Settings"), "/settings"),
]


# The menu: Home, then groups that open a dropdown. Settings sits behind the gear icon.
_BY_KEY = {key: (key, label, href) for key, label, href in NAV_ITEMS}
NAV_GROUPS = [
    (None, [_BY_KEY["home"]]),
    (N_("Money"), [_BY_KEY[k] for k in ("accounts", "transactions", "spending", "imports")]),
    (N_("Investments"), [_BY_KEY[k] for k in ("portfolio", "investments")]),
    (N_("Real assets"), [_BY_KEY[k] for k in ("rents", "solar", "cars")]),
]


def base_context(request: Request, active: str) -> dict:
    settings = request.app.state.settings
    return {
        "app_name": settings.app_name,
        "nav_items": NAV_ITEMS,
        "nav_groups": NAV_GROUPS,
        "active": active,
    }
