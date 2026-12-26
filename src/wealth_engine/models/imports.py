from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from wealth_engine.db import Base


class RowStatus(StrEnum):
    PENDING = "pending"  # waiting for your review
    DUPLICATE = "duplicate"  # already in Transactions
    IGNORED = "ignored"  # you chose not to import it
    APPROVED = "approved"  # moved into Transactions


class ImportBatch(Base):
    """One uploaded bank file."""

    __tablename__ = "import_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    importer: Mapped[str] = mapped_column(String(50))
    filename: Mapped[str] = mapped_column(String(255))
    file_hash: Mapped[str] = mapped_column(String(64), index=True)
    bank_account: Mapped[str | None] = mapped_column(String(50))  # account number in the file
    bank_balance: Mapped[int | None] = mapped_column(Integer)  # cents, as stated in the file
    bank_balance_date: Mapped[date | None] = mapped_column(Date)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    account = relationship("Account")
    rows: Mapped[list["StagedRow"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan", order_by="StagedRow.date.desc()"
    )


class StagedRow(Base):
    """One line from a bank file, waiting for review before it becomes a transaction."""

    __tablename__ = "staged_rows"
    __table_args__ = (UniqueConstraint("account_id", "fingerprint", name="uq_staged_fingerprint"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("import_batches.id", ondelete="CASCADE"))
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    amount: Mapped[int] = mapped_column(Integer)  # cents
    description: Mapped[str] = mapped_column(String(300))  # bank text
    bank_type: Mapped[str | None] = mapped_column(String(20))  # e.g. TPA, TRF, DEB
    balance_after: Mapped[int | None] = mapped_column(Integer)  # cents, from the file
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default=RowStatus.PENDING, index=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    property_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    # a move between your own accounts: approved as a transfer with this account
    transfer_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL")
    )
    car_id: Mapped[int | None] = mapped_column(ForeignKey("cars.id", ondelete="SET NULL"))
    notes: Mapped[str | None] = mapped_column(Text)
    suggestion: Mapped[str | None] = mapped_column(String(50))  # where the category came from
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"))
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id"))

    batch: Mapped[ImportBatch] = relationship(back_populates="rows")
    category = relationship("Category")
    property = relationship("Account", foreign_keys=[property_id])
    transfer_account = relationship("Account", foreign_keys=[transfer_account_id])
    car = relationship("Car")
    duplicate_of = relationship("Transaction", foreign_keys=[duplicate_of_id])


class CategoryRule(Base):
    """Words in a bank description that set a category (and optionally a house), or ignore it."""

    __tablename__ = "category_rules"
    __table_args__ = (UniqueConstraint("keyword", name="uq_category_rule_keyword"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    keyword: Mapped[str] = mapped_column(String(200))  # matched against the cleaned description
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    property_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    ignore: Mapped[bool] = mapped_column(default=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    category = relationship("Category")
    property = relationship("Account")
