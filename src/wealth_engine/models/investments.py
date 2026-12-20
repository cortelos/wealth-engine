from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from wealth_engine.db import Base
from wealth_engine.i18n import L_


class AssetKind(StrEnum):
    GOLD = "gold"
    SILVER = "silver"
    CRYPTO = "crypto"
    STOCK = "stock"
    OTHER = "other"


ASSET_KIND_LABELS = {
    AssetKind.GOLD: L_("Gold"),
    AssetKind.SILVER: L_("Silver"),
    AssetKind.CRYPTO: L_("Crypto"),
    AssetKind.STOCK: L_("Stock / ETF"),
    AssetKind.OTHER: L_("Other"),
}

DEFAULT_UNITS = {"gold": "g", "silver": "g", "crypto": "", "stock": "share", "other": "unit"}


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"
    TRANSFER_IN = "transfer_in"
    TRANSFER_OUT = "transfer_out"


SIDE_LABELS = {
    Side.BUY: L_("Buy"),
    Side.SELL: L_("Sell"),
    Side.TRANSFER_IN: L_("Moved in"),
    Side.TRANSFER_OUT: L_("Moved out"),
}


class Asset(Base):
    """Something you can hold: gold, a coin, a share."""

    __tablename__ = "assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    kind: Mapped[str] = mapped_column(String(20))
    unit: Mapped[str] = mapped_column(String(20))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def kind_label(self) -> str:
        return str(ASSET_KIND_LABELS.get(AssetKind(self.kind), self.kind))


class Trade(Base):
    """A buy, sell or move of an asset in one account.

    total_cents is what you paid (buy) or received (sell), fees included; always positive.
    Quantities are exact decimals stored as text.
    """

    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"), index=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    side: Mapped[str] = mapped_column(String(20))
    quantity_text: Mapped[str] = mapped_column("quantity", String(40))
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str | None] = mapped_column(Text)
    # The bank line that paid for it (or received the money), in another account.
    transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL")
    )
    # True when the money came from / went to this account's own cash (e.g. euros on an exchange)
    uses_cash: Mapped[bool] = mapped_column(Boolean, default=False)
    # Joins the two sides of a move between two of your accounts.
    pair_id: Mapped[str | None] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    account = relationship("Account")
    asset: Mapped[Asset] = relationship()
    transaction = relationship("Transaction")

    @property
    def quantity(self) -> Decimal:
        return Decimal(self.quantity_text)

    @quantity.setter
    def quantity(self, value: Decimal) -> None:
        self.quantity_text = format(value.normalize(), "f")

    @property
    def side_label(self) -> str:
        return str(SIDE_LABELS.get(Side(self.side), self.side))

    @property
    def unit_price(self) -> Decimal | None:
        if self.side not in (Side.BUY, Side.SELL) or not self.quantity:
            return None
        return Decimal(self.total_cents) / 100 / self.quantity


class Price(Base):
    """The price in euros of one unit of an asset on a date. One per asset and day."""

    __tablename__ = "prices"
    __table_args__ = (UniqueConstraint("asset_id", "date", name="uq_price_asset_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    price_text: Mapped[str] = mapped_column("price", String(40))  # euros per unit, exact
    source: Mapped[str] = mapped_column(String(20), default="manual")  # manual | trade

    asset: Mapped[Asset] = relationship()

    @property
    def price(self) -> Decimal:
        return Decimal(self.price_text)
