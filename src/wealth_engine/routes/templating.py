from fastapi import Request
from fastapi.templating import Jinja2Templates

from wealth_engine import __version__
from wealth_engine.config import PACKAGE_DIR
from wealth_engine.money import format_money

templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")
templates.env.globals["app_version"] = __version__
templates.env.filters["money"] = format_money

# Sections shown in the navigation.
NAV_ITEMS = [
    ("home", "Home", "/"),
    ("accounts", "Accounts", "/accounts"),
    ("portfolio", "Portfolio", "/portfolio"),
    ("investments", "Investments", "/investments"),
    ("expenses", "Expenses", "/expenses"),
]


def base_context(request: Request, active: str) -> dict:
    settings = request.app.state.settings
    return {"app_name": settings.app_name, "nav_items": NAV_ITEMS, "active": active}
