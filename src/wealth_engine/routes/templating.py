from fastapi import Request
from fastapi.templating import Jinja2Templates

from wealth_engine import __version__
from wealth_engine.config import PACKAGE_DIR
from wealth_engine.money import cents_to_input, format_money, format_money_whole
from wealth_engine.services.suggest import contract_key

templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")
templates.env.globals["app_version"] = __version__
templates.env.filters["money"] = format_money
templates.env.filters["money0"] = format_money_whole
templates.env.filters["cents_input"] = cents_to_input
templates.env.filters["merchant_key"] = contract_key


def asset_version(path: str) -> str:
    """File modification time, so the browser reloads CSS/JS after a change."""
    try:
        return str(int((PACKAGE_DIR / "static" / path).stat().st_mtime))
    except OSError:
        return __version__


templates.env.globals["asset_version"] = asset_version

# Sections shown in the navigation.
NAV_ITEMS = [
    ("home", "Home", "/"),
    ("accounts", "Accounts", "/accounts"),
    ("portfolio", "Portfolio", "/portfolio"),
    ("investments", "Investments", "/investments"),
    ("transactions", "Transactions", "/transactions"),
    ("spending", "Spending", "/spending"),
    ("imports", "Import", "/imports"),
]


def base_context(request: Request, active: str) -> dict:
    settings = request.app.state.settings
    return {"app_name": settings.app_name, "nav_items": NAV_ITEMS, "active": active}
