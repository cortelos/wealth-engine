"""Stage bank files, detect duplicates, approve rows into transactions."""

import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from wealth_engine.importers.base import BankImporter, ParsedFile
from wealth_engine.models import (
    Account,
    CategoryRule,
    ImportBatch,
    RowStatus,
    StagedRow,
    Transaction,
)
from wealth_engine.services.cars import load_cars, match_car
from wealth_engine.services.loans import PREFIX as LOAN_PREFIX
from wealth_engine.services.loans import refresh as split_installments
from wealth_engine.services.rents import PREFIX as DEPOSIT_PREFIX
from wealth_engine.services.rents import refresh as match_rents
from wealth_engine.services.suggest import Suggester, contract_key, merchant_key
from wealth_engine.services.transfers import MATCH_DAYS, link


@dataclass
class StageResult:
    batch: ImportBatch | None
    new: int = 0
    already_staged: int = 0
    in_transactions: int = 0
    ignored_by_rule: int = 0
    same_file: ImportBatch | None = None
    warnings: list[str] = field(default_factory=list)


def file_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def fingerprint(account_id: int, row, occurrence: int) -> str:
    key = f"{account_id}|{row.date.isoformat()}|{row.amount}|{merchant_key(row.description)}"
    return hashlib.sha1(f"{key}#{occurrence}".encode()).hexdigest()


def account_for_bank_number(session: Session, bank_account: str | None) -> Account | None:
    """The account used last time for this bank account number, if any."""
    if not bank_account:
        return None
    batch = session.scalar(
        select(ImportBatch)
        .where(ImportBatch.bank_account == bank_account)
        .order_by(ImportBatch.id.desc())
    )
    return batch.account if batch else None


def _transaction_matcher(session: Session, account_id: int, rows) -> dict:
    """Existing transactions of this account on the dates in the file, keyed by (date, amount)."""
    dates = {r.date for r in rows}
    if not dates:
        return {}
    pool: dict[tuple, list[Transaction]] = defaultdict(list)
    txs = session.scalars(
        select(Transaction).where(
            Transaction.account_id == account_id,
            # transfer sides the app created may sit a few days from the bank's date
            Transaction.date >= min(dates) - timedelta(days=MATCH_DAYS),
            Transaction.date <= max(dates) + timedelta(days=MATCH_DAYS),
        )
    ).all()
    # a split mortgage installment matches the bank's whole amount: interest + its capital line
    capital = {
        int(tx.transfer_id[len(LOAN_PREFIX) :]): tx.amount
        for tx in txs
        if tx.transfer_id and tx.transfer_id.startswith(LOAN_PREFIX)
    }
    # a rent line split by the deposit (rents.py): its deposit share is a second line
    for tx in txs:
        own = (tx.transfer_id or "")[len(DEPOSIT_PREFIX) :]
        if (
            (tx.transfer_id or "").startswith(DEPOSIT_PREFIX)
            and own.isdigit()
            and int(own) != tx.id
        ):
            capital[int(own)] = capital.get(int(own), 0) + tx.amount
    for tx in txs:
        if tx.transfer_id and tx.transfer_id.startswith(LOAN_PREFIX):
            continue
        own = (tx.transfer_id or "")[len(DEPOSIT_PREFIX) :]
        if (
            (tx.transfer_id or "").startswith(DEPOSIT_PREFIX)
            and own.isdigit()
            and int(own) != tx.id
        ):
            continue
        pool[(tx.date, tx.amount + capital.get(tx.id, 0))].append(tx)
    return pool


def _find_existing(pool: dict, row) -> Transaction | None:
    """A transaction already recorded for this bank line: same date and amount, and either
    the same merchant or no bank description to compare (e.g. imported from your sheet)."""
    candidates = pool.get((row.date, row.amount), [])
    key = merchant_key(row.description)
    for tx in candidates:
        # a transfer side the app created has no bank text yet: the bank line is that side
        if (
            not tx.description
            or tx.source in ("transfer", "trade")
            or merchant_key(tx.description) == key
        ):
            candidates.remove(tx)  # each transaction matches one bank line at most
            return tx
    # the side the app created for a transfer carries the other bank's date, which can be
    # a few days off: match it by amount, nearest day first
    for days in range(1, MATCH_DAYS + 1):
        for day in (row.date - timedelta(days=days), row.date + timedelta(days=days)):
            for tx in pool.get((day, row.amount), []):
                if tx.source in ("transfer", "trade") and not tx.description:
                    pool[(day, row.amount)].remove(tx)
                    return tx
    return None


def stage_file(
    session: Session,
    account: Account,
    importer: BankImporter,
    parsed: ParsedFile,
    filename: str,
    content_hash: str,
) -> StageResult:
    result = StageResult(batch=None, warnings=list(parsed.warnings))
    result.same_file = session.scalar(
        select(ImportBatch).where(
            ImportBatch.file_hash == content_hash, ImportBatch.account_id == account.id
        )
    )
    batch = ImportBatch(
        account_id=account.id,
        importer=importer.key,
        filename=filename,
        file_hash=content_hash,
        bank_account=parsed.bank_account,
        bank_balance=parsed.bank_balance,
        bank_balance_date=parsed.bank_balance_date,
    )
    session.add(batch)
    session.flush()
    result.batch = batch

    existing = set(
        session.scalars(select(StagedRow.fingerprint).where(StagedRow.account_id == account.id))
    )
    pool = _transaction_matcher(session, account.id, parsed.rows)
    suggester = Suggester(session)
    cars = load_cars(session)
    seen: Counter[str] = Counter()
    # oldest first, so identical lines get stable occurrence numbers across exports
    for row in sorted(parsed.rows, key=lambda r: r.date):
        base = (row.date, row.amount, merchant_key(row.description))
        seen[base] += 1
        fp = fingerprint(account.id, row, seen[base])
        if fp in existing:
            result.already_staged += 1
            continue
        existing.add(fp)
        staged = StagedRow(
            batch_id=batch.id,
            account_id=account.id,
            date=row.date,
            amount=row.amount,
            description=row.description,
            bank_type=row.bank_type,
            balance_after=row.balance_after,
            fingerprint=fp,
            notes=row.description,  # notes default to the bank text; edit as you like
        )
        duplicate = _find_existing(pool, row)
        if duplicate:
            staged.status = RowStatus.DUPLICATE
            staged.duplicate_of_id = duplicate.id
            staged.category_id = duplicate.category_id
            staged.property_id = duplicate.property_id
            staged.car_id = duplicate.car_id
            result.in_transactions += 1
        else:
            s = suggester.suggest(row.description)
            staged.category_id = s.category_id
            staged.property_id = s.property_id
            staged.suggestion = s.source
            if s.notes:
                staged.notes = s.notes
            if row.amount < 0:  # money out whose text names one car (owned on that day)
                owned = [
                    c
                    for c in cars
                    if (not c.bought_on or c.bought_on <= row.date)
                    and (not c.sold_on or row.date <= c.sold_on)
                ]
                car = match_car(owned, row.description, staged.notes)
                staged.car_id = car.id if car else None
            if s.ignore:
                staged.status = RowStatus.IGNORED
                staged.suggestion = "rule (ignore)"
                result.ignored_by_rule += 1
            else:
                result.new += 1
        session.add(staged)
    session.commit()
    return result


def approve(session: Session, rows: list[StagedRow]) -> int:
    """Move pending rows into Transactions. Returns how many were approved."""
    approved = 0
    for row in rows:
        if row.status != RowStatus.PENDING:
            continue
        tx = Transaction(
            account_id=row.account_id,
            date=row.date,
            amount=row.amount,
            category_id=row.category_id,
            property_id=row.property_id,
            car_id=row.car_id,
            description=row.description,
            notes=row.notes,
            source="import",
            import_ref=row.fingerprint,
        )
        session.add(tx)
        session.flush()
        other = session.get(Account, row.transfer_account_id or 0)
        if other is not None and other.id != tx.account_id:
            link(session, tx, other)  # finds the other side if it's already there
        row.transaction_id = tx.id
        row.status = RowStatus.APPROVED
        approved += 1
    split_installments(session)  # mortgage installments whose loan value is already in
    match_rents(session)  # rent lines of your contracts
    session.commit()
    return approved


def remember(session: Session, rows: list[StagedRow], ignore: bool = False) -> int:
    """Save a rule per merchant from these rows' current category/house (or as ignore)."""
    created = 0
    # contract_key keeps a direct-debit mandate number, so one insurer's policies stay apart
    for key, row in {contract_key(r.description): r for r in rows}.items():
        if not key:
            continue
        if not ignore and row.category_id is None and row.property_id is None:
            continue
        rule = session.scalar(select(CategoryRule).where(CategoryRule.keyword == key))
        if rule is None:
            rule = CategoryRule(keyword=key)
            session.add(rule)
            created += 1
        rule.ignore = ignore
        rule.category_id = None if ignore else row.category_id
        rule.property_id = None if ignore else row.property_id
    session.commit()
    return created
