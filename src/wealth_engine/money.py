"""Helpers for euro amounts, which are stored as whole cents (integers)."""

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from wealth_engine.i18n import _, get_language


class MoneyError(ValueError):
    pass


def parse_money(text: str) -> int:
    """Parse an amount typed by a person into cents.

    Accepts both Portuguese and English styles: "1.234,56", "1234,56", "1,234.56", "1234.56",
    an optional € sign and spaces. The last "," or "." followed by 1-2 digits is the decimal mark.
    """
    cleaned = text.strip().replace("€", "").replace(" ", "").replace("\u00a0", "")
    if not cleaned:
        raise MoneyError(_("Enter an amount."))
    negative = cleaned.startswith("-")
    cleaned = cleaned.lstrip("+-")
    match = re.fullmatch(r"([\d.,]*?)(?:[.,](\d{1,2}))?", cleaned)
    if not match or not re.search(r"\d", cleaned):
        raise MoneyError(f"“{text}” is not a valid amount.")
    whole = match.group(1).replace(".", "").replace(",", "") or "0"
    fraction = (match.group(2) or "0").ljust(2, "0")
    if not whole.isdigit():
        raise MoneyError(f"“{text}” is not a valid amount.")
    try:
        cents = int(Decimal(whole) * 100 + Decimal(fraction))
    except InvalidOperation as exc:  # pragma: no cover - guarded by regex
        raise MoneyError(f"“{text}” is not a valid amount.") from exc
    return -cents if negative else cents


def _pt_number(text: str) -> str:
    """1,234.56 -> 1.234,56 (Portuguese separators)."""
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def format_money(cents: int, symbol: str = "€") -> str:
    """Format cents as e.g. €1,234.56 or −€200,000.00 (Portuguese: 1.234,56 €)."""
    sign = "−" if cents < 0 else ""
    number = f"{abs(cents) / 100:,.2f}"
    if get_language() == "pt":
        return f"{sign}{_pt_number(number)} {symbol}"
    return f"{sign}{symbol}{number}"


def format_money_whole(cents: int, symbol: str = "€") -> str:
    """Format cents rounded to whole euros, e.g. €1,235 or −€200,000."""
    euros = (Decimal(abs(cents)) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    sign = "−" if cents < 0 and euros else ""
    if get_language() == "pt":
        return f"{sign}{_pt_number(f'{euros:,}')} {symbol}"
    return f"{sign}{symbol}{euros:,}"


def cents_to_input(cents: int) -> str:
    """Format cents for an input box, e.g. 123456 -> "1234.56"."""
    return f"{Decimal(cents) / 100:.2f}"


def format_number(value, fmt: str = "%.1f") -> str:
    """A number for display (percentages, counts): "%+.1f" or "{:,}" style, with the
    separators of the current language (Portuguese: 1.234,5)."""
    text = fmt.format(value) if fmt.startswith("{") else fmt % value
    return _pt_number(text) if get_language() == "pt" else text
