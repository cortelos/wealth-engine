from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from wealth_engine.db import Base
from wealth_engine.i18n import L_


class AccountType(StrEnum):
    CURRENT = "current"
    SAVINGS = "savings"
    CREDIT_CARD = "credit_card"
    CASH = "cash"
    BROKERAGE = "brokerage"
    CRYPTO_EXCHANGE = "crypto_exchange"
    CRYPTO_WALLET = "crypto_wallet"
    REAL_ESTATE = "real_estate"
    METALS = "metals"
    LOAN = "loan"
    HELD = "held"  # money in your accounts that isn't yours (e.g. a condomínio's cash)


class Purpose(StrEnum):
    DAILY = "daily"
    INVESTMENT = "investment"


class TrackingMode(StrEnum):
    DETAILED = "detailed"
    BALANCE_ONLY = "balance_only"


ACCOUNT_TYPE_LABELS = {
    AccountType.CURRENT: L_("Current account"),
    AccountType.SAVINGS: L_("Savings"),
    AccountType.CREDIT_CARD: L_("Credit card"),
    AccountType.CASH: L_("Cash"),
    AccountType.BROKERAGE: L_("Brokerage"),
    AccountType.CRYPTO_EXCHANGE: L_("Crypto exchange"),
    AccountType.CRYPTO_WALLET: L_("Crypto wallet"),
    AccountType.REAL_ESTATE: L_("Real estate"),
    AccountType.METALS: L_("Metals"),
    AccountType.LOAN: L_("Loan / mortgage"),
    AccountType.HELD: L_("Held for others"),
}

# Types whose purpose is fixed. Savings and loans can be either.
FIXED_PURPOSE = {
    AccountType.CURRENT: Purpose.DAILY,
    AccountType.CREDIT_CARD: Purpose.DAILY,
    AccountType.CASH: Purpose.DAILY,
    AccountType.BROKERAGE: Purpose.INVESTMENT,
    AccountType.CRYPTO_EXCHANGE: Purpose.INVESTMENT,
    AccountType.CRYPTO_WALLET: Purpose.INVESTMENT,
    AccountType.REAL_ESTATE: Purpose.INVESTMENT,
    AccountType.METALS: Purpose.INVESTMENT,
    AccountType.HELD: Purpose.DAILY,
}

# Types where the balance is money owed, shown and stored as negative.
DEBT_TYPES = {AccountType.LOAN, AccountType.CREDIT_CARD}
# Stored as negative too, but not a debt: it lowers net worth and daily money only.
NEGATIVE_TYPES = DEBT_TYPES | {AccountType.HELD}


class Institution(Base):
    """A bank, broker, exchange or dealer."""

    __tablename__ = "institutions"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)

    accounts: Mapped[list["Account"]] = relationship(back_populates="institution")


class Account(Base):
    """A place where money or assets are held, or a debt such as a mortgage."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    institution_id: Mapped[int | None] = mapped_column(ForeignKey("institutions.id"))
    type: Mapped[str] = mapped_column(String(20))
    purpose: Mapped[str] = mapped_column(String(20))
    tracking_mode: Mapped[str] = mapped_column(String(20), default=TrackingMode.DETAILED)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    opened_on: Mapped[date | None] = mapped_column(Date)
    opening_balance: Mapped[int] = mapped_column(Integer, default=0)  # cents
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text)
    loan_ref: Mapped[str | None] = mapped_column(String(40))  # contract number in the bank text
    # for the family asset report: IBAN / contract / policy number, and who owns it
    account_number: Mapped[str | None] = mapped_column(String(80))
    holder: Mapped[str | None] = mapped_column(String(100))
    url: Mapped[str | None] = mapped_column(String(300))  # the bank's / broker's website
    # still yours but not in use: only left out of Home's "Due for update"
    inactive: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # the day you last checked it against the bank; counts as an update in "Due for update"
    checked_on: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    institution: Mapped[Institution | None] = relationship(back_populates="accounts")
    transactions = relationship(
        "Transaction",
        back_populates="account",
        cascade="all, delete-orphan",
        lazy="dynamic",
        foreign_keys="Transaction.account_id",
    )
    snapshots: Mapped[list["BalanceSnapshot"]] = relationship(
        back_populates="account",
        order_by="desc(BalanceSnapshot.date)",
        cascade="all, delete-orphan",
    )
    property_details: Mapped["PropertyDetails | None"] = relationship(
        back_populates="account",
        foreign_keys="PropertyDetails.account_id",
        uselist=False,
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    @property
    def type_label(self) -> str:
        return str(ACCOUNT_TYPE_LABELS.get(AccountType(self.type), self.type))

    @property
    def valued_by_hand(self) -> bool:
        """The value comes from the values entered (snapshots), not from its transactions.

        Loans too: their capital repayments are recorded, but the statement value is the truth.
        """
        return self.tracking_mode == TrackingMode.BALANCE_ONLY or self.type in (
            AccountType.LOAN,
            AccountType.HELD,
        )

    @property
    def is_debt(self) -> bool:
        return self.type in DEBT_TYPES

    @property
    def is_negative(self) -> bool:
        """Shown and stored as a negative amount (debts and money held for others)."""
        return self.type in NEGATIVE_TYPES


class BalanceSnapshot(Base):
    """The value of an account on a date, entered by hand (e.g. monthly broker value)."""

    __tablename__ = "balance_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    value: Mapped[int] = mapped_column(Integer)  # cents
    note: Mapped[str | None] = mapped_column(String(200))

    account: Mapped[Account] = relationship(back_populates="snapshots")


class PropertyDetails(Base):
    """Purchase and sale data of a real estate account, for its gain (P/L) and equity."""

    __tablename__ = "property_details"

    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True
    )
    purchase_date: Mapped[date | None] = mapped_column(Date)
    purchase_price: Mapped[int | None] = mapped_column(Integer)  # cents
    purchase_costs: Mapped[int] = mapped_column(Integer, default=0)  # IMT, stamp duty, notary
    mortgage_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL")
    )
    sold_on: Mapped[date | None] = mapped_column(Date)
    sale_price: Mapped[int | None] = mapped_column(Integer)
    sale_costs: Mapped[int] = mapped_column(Integer, default=0)
    own_home: Mapped[bool] = mapped_column(Boolean, default=False)  # no rent: out of net rent

    account: Mapped[Account] = relationship(
        foreign_keys=[account_id], back_populates="property_details"
    )
    mortgage: Mapped[Account | None] = relationship(foreign_keys=[mortgage_account_id])
