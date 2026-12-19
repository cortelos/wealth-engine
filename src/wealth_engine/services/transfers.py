"""Transfers between your own accounts (current account -> cash, -> credit card, ...).

A transfer is two transactions with the same transfer_id: money out of one account and the
same amount into the other. Transfers count in each account's balance but are left out of
Spending. When the other side is already there (imported from that account's statement),
it is linked rather than created again, so nothing is counted twice.
"""

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from wealth_engine.models import Account, Transaction

MATCH_DAYS = 7  # how far apart the two sides of a transfer may be booked
MIRROR_SOURCE = "transfer"  # the side the app created (removed again when you unlink)


def partner(session: Session, tx: Transaction) -> Transaction | None:
    if not tx.transfer_id:
        return None
    return session.scalar(
        select(Transaction).where(
            Transaction.transfer_id == tx.transfer_id, Transaction.id != tx.id
        )
    )


def partner_accounts(session: Session, txs: list[Transaction]) -> dict[int, Account]:
    """Transaction id -> the account on the other side of its transfer."""
    ids = {t.transfer_id for t in txs if t.transfer_id}
    if not ids:
        return {}
    others = session.execute(
        select(Transaction.transfer_id, Transaction.id, Account)
        .join(Account, Transaction.account_id == Account.id)
        .where(Transaction.transfer_id.in_(ids))
    ).all()
    out = {}
    for t in txs:
        for transfer_id, other_id, account in others:
            if transfer_id == t.transfer_id and other_id != t.id:
                out[t.id] = account
    return out


def find_match(session: Session, tx: Transaction, account_id: int) -> Transaction | None:
    """An unlinked transaction in the other account with the opposite amount, closest date."""
    candidates = session.scalars(
        select(Transaction).where(
            Transaction.account_id == account_id,
            Transaction.amount == -tx.amount,
            Transaction.transfer_id.is_(None),
            Transaction.date >= tx.date - timedelta(days=MATCH_DAYS),
            Transaction.date <= tx.date + timedelta(days=MATCH_DAYS),
            Transaction.id != tx.id,
        )
    ).all()
    return min(candidates, key=lambda c: abs((c.date - tx.date).days), default=None)


def unlink(session: Session, tx: Transaction) -> None:
    other = partner(session, tx)
    tx.transfer_id = None
    if other is not None:
        if other.source == MIRROR_SOURCE:
            session.delete(other)
        else:
            other.transfer_id = None


def link(session: Session, tx: Transaction, account: Account) -> tuple[Transaction, bool]:
    """Make tx a transfer with `account`. Returns the other side and whether it was created."""
    current = partner(session, tx)
    if current is not None and current.account_id == account.id:
        return current, False
    if tx.transfer_id:
        unlink(session, tx)
    transfer_id = str(uuid.uuid4())
    other = find_match(session, tx, account.id)
    created = other is None
    if created:
        source_account = session.get(Account, tx.account_id)
        direction = "from" if tx.amount < 0 else "to"
        other = Transaction(
            account_id=account.id,
            date=tx.date,
            amount=-tx.amount,
            description=f"Transfer {direction} {source_account.name}",
            notes=tx.notes,
            source=MIRROR_SOURCE,
        )
        session.add(other)
    tx.transfer_id = other.transfer_id = transfer_id
    tx.category_id = other.category_id = None  # a transfer is neither income nor spending
    tx.property_id = other.property_id = None
    session.flush()
    return other, created
