"""Dates are shown and typed as DD/MM/YYYY (Portuguese style), whatever the browser language."""

import re
from datetime import date


def parse_date(text: str) -> date:
    """Parse DD/MM/YYYY (also with - or .), or ISO YYYY-MM-DD. Raises ValueError."""
    text = text.strip()
    match = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text)
    if match:
        day, month, year = (int(g) for g in match.groups())
        return date(year, month, day)
    return date.fromisoformat(text)


def format_date(value: date | None) -> str:
    return value.strftime("%d/%m/%Y") if value else ""
