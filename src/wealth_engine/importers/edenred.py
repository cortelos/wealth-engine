"""Edenred meal card: movements copied from the Edenred site into a text file.

Each movement takes four lines:

    13/12/2026 às 12:44
    Compra: CONTINENTE CAL RAINH2500 CALDAS RAINHA
    -44,04 €
    11,42 €          <- balance after the movement

Purchases start with "Compra:"; money in (the meal allowance) has no prefix.
"""

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from wealth_engine.importers.base import BankImporter, BankRow, ImportFormatError, ParsedFile

CARD_LABEL = "Edenred cartão refeição"
_DATE_LINE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})(?:\s+(?:às|as|a)\s+(\d{1,2}):(\d{2}))?$", re.I)
_MONEY = re.compile(r"^([+\-−]?)\s*([\d.]+,\d{2})\s*€?$")


def _text(content: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ImportFormatError("Could not read the text file.")


def _cents(line: str) -> int | None:
    match = _MONEY.match(line.replace("\u00a0", " ").strip())
    if not match:
        return None
    sign, number = match.groups()
    try:
        value = int((Decimal(number.replace(".", "").replace(",", ".")) * 100).to_integral_value())
    except InvalidOperation:
        return None
    return -value if sign in ("-", "−") else value


class EdenredImporter(BankImporter):
    key = "edenred"
    name = "Edenred meal card (text copied from the site)"
    extensions = (".txt",)

    def detect(self, content: bytes, filename: str) -> bool:
        if content[:2] == b"PK" or b"<" in content[:200]:
            return False
        try:
            lines = [ln.strip() for ln in _text(content).splitlines() if ln.strip()]
        except ImportFormatError:
            return False
        return (
            bool(lines)
            and bool(_DATE_LINE.match(lines[0]))
            and _cents(lines[2] if len(lines) > 2 else "") is not None
        )

    def parse(self, content: bytes, filename: str) -> ParsedFile:
        lines = [ln.strip() for ln in _text(content).splitlines() if ln.strip()]
        parsed = ParsedFile(rows=[], bank_account=CARD_LABEL)
        skipped = 0
        i = 0
        while i < len(lines):
            match = _DATE_LINE.match(lines[i])
            if not match or i + 2 >= len(lines):
                skipped += 1
                i += 1
                continue
            day, month, year = (int(g) for g in match.groups()[:3])
            description = " ".join(lines[i + 1].split())
            amount = _cents(lines[i + 2])
            if amount is None:
                skipped += 1
                i += 1
                continue
            balance = _cents(lines[i + 3]) if i + 3 < len(lines) else None
            kind = None
            if description.lower().startswith("compra:"):
                kind, description = "Compra", description[7:].strip()
            row = BankRow(
                date=datetime(year, month, day).date(),
                amount=amount,
                description=description,
                bank_type=kind,
                balance_after=balance,
            )
            if not parsed.rows and balance is not None:  # newest first: the current balance
                parsed.bank_balance, parsed.bank_balance_date = balance, row.date
            parsed.rows.append(row)
            i += 4 if balance is not None else 3
        if not parsed.rows:
            raise ImportFormatError(
                "This doesn't look like Edenred movements: expected a date line like "
                "'13/12/2026 às 12:44', then the description, the amount and the balance."
            )
        if skipped:
            parsed.warnings.append(
                f"{skipped} line(s) didn't fit the date/description/amount pattern "
                "and were skipped."
            )
        return parsed
