"""Rent contracts of a house and which bank lines paid which month."""

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from wealth_engine.db import Base

DEPOSIT = "deposit"  # slot of the deposit received
DEPOSIT_RETURN = "deposit_return"  # slot of the deposit given back
SKIP = "skip"  # a line you took off this contract: the matching leaves it alone


class Lease(Base):
    """One tenant renting one house, from start to end (open while it runs)."""

    __tablename__ = "leases"

    id: Mapped[int] = mapped_column(primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    tenant: Mapped[str] = mapped_column(String(120))
    start: Mapped[date] = mapped_column(Date)
    end: Mapped[date | None] = mapped_column(Date)
    # the tenant's first transfer (deposit + first rents), often weeks before the start
    first_payment: Mapped[date | None] = mapped_column(Date)
    due_day: Mapped[int] = mapped_column(Integer, default=1)
    grace_days: Mapped[int] = mapped_column(Integer, default=5)
    paid_ahead: Mapped[bool] = mapped_column(Boolean, default=True)  # 1 Jan pays February
    payer_words: Mapped[str | None] = mapped_column(String(200))  # in the bank description
    deposit_amount: Mapped[int] = mapped_column(Integer, default=0)  # cents
    deposit_kept: Mapped[int] = mapped_column(Integer, default=0)  # cents you kept at the end
    deposit_note: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    # phone, e-mail, NIF, who else lives there (printed in the family asset report)
    tenant_info: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    house = relationship("Account", foreign_keys=[property_id])
    rents: Mapped[list["LeaseRent"]] = relationship(
        back_populates="lease", cascade="all, delete-orphan", order_by="LeaseRent.from_month"
    )
    months: Mapped[list["LeaseMonth"]] = relationship(
        back_populates="lease", cascade="all, delete-orphan"
    )
    links: Mapped[list["LeasePayment"]] = relationship(
        back_populates="lease", cascade="all, delete-orphan"
    )

    def rent_for(self, month: str) -> int:
        """The rent in force in month "YYYY-MM"."""
        amount = 0
        for r in self.rents:
            if r.from_month <= month:
                amount = r.amount
        return amount or (self.rents[0].amount if self.rents else 0)


class LeaseRent(Base):
    """The rent from a month on (the first one is the contract's rent)."""

    __tablename__ = "lease_rents"

    id: Mapped[int] = mapped_column(primary_key=True)
    lease_id: Mapped[int] = mapped_column(ForeignKey("leases.id", ondelete="CASCADE"))
    from_month: Mapped[str] = mapped_column(String(7))  # YYYY-MM
    amount: Mapped[int] = mapped_column(Integer)  # cents

    lease: Mapped[Lease] = relationship(back_populates="rents")


class LeaseMonth(Base):
    """A month you marked: not owed (free month, agreed vacancy), or paid without a bank
    line (cash, before you used the app), with a note."""

    __tablename__ = "lease_months"

    id: Mapped[int] = mapped_column(primary_key=True)
    lease_id: Mapped[int] = mapped_column(ForeignKey("leases.id", ondelete="CASCADE"))
    month: Mapped[str] = mapped_column(String(7))
    not_owed: Mapped[bool] = mapped_column(Boolean, default=True)
    paid_by_hand: Mapped[bool] = mapped_column(Boolean, default=False)  # paid, no bank line
    note: Mapped[str | None] = mapped_column(Text)

    lease: Mapped[Lease] = relationship(back_populates="months")


class LeasePayment(Base):
    """A bank line (or part of one) that paid a slot: a month "YYYY-MM", the deposit, or
    the deposit's return. manual=True links were set by you and never moved automatically."""

    __tablename__ = "lease_payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    lease_id: Mapped[int] = mapped_column(ForeignKey("leases.id", ondelete="CASCADE"))
    transaction_id: Mapped[int] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), index=True
    )
    slot: Mapped[str] = mapped_column(String(20))
    amount: Mapped[int] = mapped_column(Integer)  # cents of the line counted for this slot
    manual: Mapped[bool] = mapped_column(Boolean, default=False)

    lease: Mapped[Lease] = relationship(back_populates="links")
    transaction = relationship("Transaction")
