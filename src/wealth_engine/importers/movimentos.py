"""Import the "Movimentos" sheet exported as CSV (Google Sheets / Excel).

Expected columns (semicolon separated):
    Data;Categoria;Sub-Categoria;Crédito;Debito;Notas;Description

Usage (a dry run; add --commit at the end to save):
    uv run python -m wealth_engine.importers.movimentos data\\csv\\movimentos.csv --account 1

Re-running is safe: rows already imported are recognised and skipped.
"""

import argparse
import csv
import hashlib
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from wealth_engine.models import Account, Category, Transaction
from wealth_engine.money import MoneyError, format_money, parse_money
from wealth_engine.services.properties import load_rules, match_property

COLUMNS = {
    "date": ("Data",),
    "group": ("Categoria",),
    "category": ("Sub-Categoria", "Subcategoria"),
    "credit": ("Crédito", "Credito"),
    "debit": ("Debito", "Débito"),
    "notes": ("Notas",),
    "description": ("Description", "Descrição", "Descricao"),
}


class ImportFormatError(ValueError):
    pass


@dataclass
class Row:
    line: int
    date: date
    group: str
    category: str
    amount: int  # cents, credit − debit
    notes: str
    description: str
    ref: str = ""


@dataclass
class ImportResult:
    rows: list[Row]
    new_rows: list[Row] = field(default_factory=list)
    duplicates: int = 0
    new_categories: list[str] = field(default_factory=list)
    tagged: int = 0

    @property
    def total_in(self) -> int:
        return sum(r.amount for r in self.new_rows if r.amount > 0)

    @property
    def total_out(self) -> int:
        return sum(r.amount for r in self.new_rows if r.amount < 0)


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ImportFormatError("Could not read the file's text encoding.")


def _parse_date(text: str) -> date:
    text = text.strip()
    if m := re.fullmatch(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", text):
        y, mo, d = (int(g) for g in m.groups())
    elif m := re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text):
        d, mo, y = (int(g) for g in m.groups())
    else:
        raise ValueError(text)
    return date(y, mo, d)


def _amount(text: str) -> int:
    return parse_money(text) if text and text.strip() else 0


def parse_file(path: Path) -> list[Row]:
    text = _read_text(path)
    delimiter = (
        ";" if text.split("\n", 1)[0].count(";") >= text.split("\n", 1)[0].count(",") else ","
    )
    reader = csv.DictReader(text.splitlines(), delimiter=delimiter)
    headers = reader.fieldnames or []
    column = {}
    for key, names in COLUMNS.items():
        found = next((h for h in headers if h.strip() in names), None)
        if found is None and key not in ("notes", "description"):
            raise ImportFormatError(f"Missing column {names[0]!r}. Found: {headers}")
        column[key] = found

    rows: list[Row] = []
    errors: list[str] = []
    seen: Counter[str] = Counter()
    for line, record in enumerate(reader, start=2):

        def get(key: str, record=record) -> str:
            return (record.get(column[key]) or "").strip() if column[key] else ""

        if not any((v or "").strip() for v in record.values()):
            continue
        try:
            row = Row(
                line=line,
                date=_parse_date(get("date")),
                group=get("group"),
                category=get("category"),
                amount=_amount(get("credit")) - _amount(get("debit")),
                notes=get("notes"),
                description=get("description"),
            )
        except (ValueError, MoneyError) as exc:
            errors.append(f"line {line}: {exc}")
            continue
        # A fingerprint of the row; identical rows (two coffees on the same day) get #2, #3...
        key = "|".join(
            [
                row.date.isoformat(),
                row.group,
                row.category,
                str(row.amount),
                row.notes,
                row.description,
            ]
        )
        seen[key] += 1
        row.ref = hashlib.sha1(f"{key}#{seen[key]}".encode()).hexdigest()
        rows.append(row)
    if errors:
        preview = "\n  ".join(errors[:10])
        raise ImportFormatError(f"{len(errors)} rows could not be read:\n  {preview}")
    return rows


def _category_cache(session: Session) -> dict[tuple[str | None, str], Category]:
    cache: dict[tuple[str | None, str], Category] = {}
    for cat in session.scalars(select(Category)):
        cache[(cat.parent.name if cat.parent else None, cat.name)] = cat
    return cache


def _get_category(session, cache, group: str, name: str, created: list[str]) -> Category | None:
    if not group and not name:
        return None
    if not group:
        group, name = name, ""
    parent = cache.get((None, group))
    if parent is None:
        parent = Category(name=group)
        session.add(parent)
        cache[(None, group)] = parent
        created.append(group)
    if not name:
        return parent
    child = cache.get((group, name))
    if child is None:
        child = Category(name=name, parent=parent)
        session.add(child)
        cache[(group, name)] = child
        created.append(f"{group} › {name}")
    return child


def import_rows(session: Session, account: Account, rows: list[Row], commit: bool) -> ImportResult:
    result = ImportResult(rows=rows)
    existing = set(
        session.scalars(
            select(Transaction.import_ref).where(
                Transaction.account_id == account.id, Transaction.import_ref.is_not(None)
            )
        )
    )
    cache = _category_cache(session)
    rules = load_rules(session)
    for row in rows:
        if row.ref in existing:
            result.duplicates += 1
            continue
        result.new_rows.append(row)
        category = _get_category(session, cache, row.group, row.category, result.new_categories)
        property_id = match_property(rules, row.notes, row.description)
        result.tagged += bool(property_id)
        session.add(
            Transaction(
                account_id=account.id,
                date=row.date,
                amount=row.amount,
                category=category,
                property_id=property_id,
                description=row.description or None,
                notes=row.notes or None,
                source="import",
                import_ref=row.ref,
            )
        )
    if commit:
        session.commit()
    else:
        session.rollback()
    return result


def summary(result: ImportResult, account: Account, commit: bool) -> str:
    new = result.new_rows
    lines = [
        f"Account: {account.name}",
        f"Rows in file: {len(result.rows)}",
        f"Already imported (skipped): {result.duplicates}",
        f"New transactions: {len(new)}",
    ]
    if new:
        lines += [
            f"Dates: {min(r.date for r in new):%d/%m/%Y} to {max(r.date for r in new):%d/%m/%Y}",
            f"Money in:  {format_money(result.total_in)}",
            f"Money out: {format_money(result.total_out)}",
            f"Net:       {format_money(result.total_in + result.total_out)}",
            f"New categories: {len(result.new_categories)}",
            f"Tagged with a property: {result.tagged}",
        ]
    lines.append("SAVED." if commit else "Dry run: nothing was saved. Add --commit to save.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from wealth_engine.config import get_settings
    from wealth_engine.db import make_engine, make_session_factory, run_migrations

    parser = argparse.ArgumentParser(description="Import the Movimentos CSV into an account.")
    parser.add_argument("csv", type=Path)
    parser.add_argument("--account", required=True, help="Account id or exact name")
    parser.add_argument("--commit", action="store_true", help="Save (default is a dry run)")
    args = parser.parse_args(argv)

    settings = get_settings()
    run_migrations(settings)
    factory = make_session_factory(make_engine(settings))
    with factory() as session:
        if args.account.isdigit():
            account = session.get(Account, int(args.account))
        else:
            account = session.scalar(select(Account).where(Account.name == args.account))
        if account is None:
            names = ", ".join(f"{a.id}={a.name}" for a in session.scalars(select(Account)))
            print(f"Account {args.account!r} not found. Accounts: {names or 'none'}")
            return 1
        try:
            rows = parse_file(args.csv)
        except ImportFormatError as exc:
            print(f"Could not import: {exc}")
            return 1
        result = import_rows(session, account, rows, commit=args.commit)
        print(summary(result, account, args.commit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
