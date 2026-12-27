"""Revolut: the account statement exported as CSV (Portuguese or English app).

    Tipo,Produto,Data de início,Data de Conclusão,Descrição,Montante,Comissão,Moeda,Estado,Saldo
    Pagamento com cartão,Atual,2026-01-25 16:53:02,2026-01-26 12:49:58,Café,
        -4.34,0.04,EUR,CONCLUÍDA,2465.39   <- one line in the file

- The date is the start date (when you paid); the completion date is the value date.
- A fee ("Comissão") is taken on top of the amount, so it becomes its own line.
- Only completed lines are read: reverted ones cancel out and pending ones come back
  completed in a later export. Only euro lines of the current account ("Atual") are read.
"""

import csv
import io
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from wealth_engine.importers.base import BankImporter, BankRow, ImportFormatError, ParsedFile

LABEL = "Revolut"
# column -> header names in the Portuguese and English exports
COLUMNS = {
    "type": ("Tipo", "Type"),
    "product": ("Produto", "Product"),
    "started": ("Data de início", "Started Date"),
    "completed": ("Data de Conclusão", "Completed Date"),
    "description": ("Descrição", "Description"),
    "amount": ("Montante", "Amount"),
    "fee": ("Comissão", "Fee"),
    "currency": ("Moeda", "Currency"),
    "state": ("Estado", "State"),
    "balance": ("Saldo", "Balance"),
}
COMPLETED = {"CONCLUÍDA", "CONCLUIDA", "COMPLETED"}
CURRENT = {"ATUAL", "CURRENT"}
FEE_PREFIX = "Comissão: "


def _text(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImportFormatError("Could not read the Revolut CSV file.") from exc


def _columns(header: list[str]) -> dict[str, int] | None:
    names = [h.strip() for h in header]
    found = {}
    for key, options in COLUMNS.items():
        index = next((names.index(o) for o in options if o in names), None)
        if index is None:
            return None
        found[key] = index
    return found


def _cents(text: str) -> int:
    try:
        return int((Decimal(text.strip() or "0") * 100).to_integral_value())
    except InvalidOperation as exc:
        raise ImportFormatError(f"Not an amount: {text!r}") from exc


def _date(text: str) -> date | None:
    text = text.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).date()
    except ValueError as exc:
        raise ImportFormatError(f"Not a date: {text!r}") from exc


class RevolutImporter(BankImporter):
    key = "revolut"
    name = "Revolut (CSV statement)"
    extensions = (".csv",)

    def detect(self, content: bytes, filename: str) -> bool:
        try:
            first = _text(content[:2000]).splitlines()[:1]
        except (ImportFormatError, UnicodeDecodeError):
            return False
        return bool(first) and _columns(next(csv.reader(first))) is not None

    def parse(self, content: bytes, filename: str) -> ParsedFile:
        reader = csv.reader(io.StringIO(_text(content)))
        cols = _columns(next(reader, []))
        if cols is None:
            raise ImportFormatError("This is not a Revolut CSV statement.")
        parsed = ParsedFile(rows=[], bank_account=LABEL)
        skipped: dict[str, int] = {}
        last: tuple[str, int] | None = None  # (completed at, balance) of the latest line
        for line in reader:
            if not any(cell.strip() for cell in line):
                continue
            cell = {k: (line[i].strip() if i < len(line) else "") for k, i in cols.items()}
            if cell["state"].upper() not in COMPLETED:
                skipped[cell["state"] or "?"] = skipped.get(cell["state"] or "?", 0) + 1
                continue
            if cell["currency"].upper() != "EUR" or cell["product"].upper() not in CURRENT:
                key = f"{cell['product']} {cell['currency']}"
                skipped[key] = skipped.get(key, 0) + 1
                continue
            day = _date(cell["started"]) or _date(cell["completed"])
            booked = _date(cell["completed"])
            amount, fee = _cents(cell["amount"]), _cents(cell["fee"])
            balance = _cents(cell["balance"]) if cell["balance"] else None
            description = " ".join(cell["description"].split())
            if amount:
                parsed.rows.append(
                    BankRow(
                        date=day,
                        amount=amount,
                        description=description,
                        value_date=booked,
                        bank_type=cell["type"],
                        balance_after=None if fee else balance,
                    )
                )
            if fee:
                parsed.rows.append(
                    BankRow(
                        date=day,
                        amount=-fee,
                        description=FEE_PREFIX + description,
                        value_date=booked,
                        bank_type=cell["type"],
                        balance_after=balance,
                    )
                )
            if balance is not None and (last is None or cell["completed"] >= last[0]):
                last = (cell["completed"], balance)
        if last:
            parsed.bank_balance = last[1]
            parsed.bank_balance_date = _date(last[0])
        for what, count in skipped.items():
            parsed.warnings.append(f"Skipped {count} line(s): {what}")
        return parsed
