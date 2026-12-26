from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from wealth_engine.db import Base


class Category(Base):
    """A label for income or spending. Two levels: a group (parent) and a sub-category."""

    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("parent_id", "name", name="uq_category_parent_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    # What the app uses this category for (services/categories.py), so renaming it is safe.
    role: Mapped[str | None] = mapped_column(String(30))

    parent: Mapped["Category | None"] = relationship(remote_side=[id], back_populates="children")
    children: Mapped[list["Category"]] = relationship(back_populates="parent")

    @property
    def full_name(self) -> str:
        return f"{self.parent.name} › {self.name}" if self.parent else self.name


class Transaction(Base):
    """One euro movement in one account: positive is money in, negative is money out."""

    __tablename__ = "transactions"
    __table_args__ = (UniqueConstraint("account_id", "import_ref", name="uq_tx_import_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date, index=True)
    amount: Mapped[int] = mapped_column(Integer)  # cents
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    # The property (a real estate account) this income or cost belongs to, e.g. rent.
    property_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"), index=True)
    # the car this cost belongs to (fuel, insurance, repairs...), see models/cars.py
    car_id: Mapped[int | None] = mapped_column(
        ForeignKey("cars.id", ondelete="SET NULL"), index=True
    )
    description: Mapped[str | None] = mapped_column(String(300))  # bank text
    notes: Mapped[str | None] = mapped_column(Text)  # your own notes
    transfer_id: Mapped[str | None] = mapped_column(String(36), index=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")  # manual | import
    import_ref: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    account = relationship("Account", back_populates="transactions", foreign_keys=[account_id])
    property = relationship("Account", foreign_keys=[property_id])
    car = relationship("Car", foreign_keys=[car_id])
    category: Mapped[Category | None] = relationship()


class PropertyRule(Base):
    """A word that links transactions to a property, e.g. a tenant's name or a street name.

    A transaction whose notes or bank description contains the keyword (ignoring case and
    accents) is tagged with the property.
    """

    __tablename__ = "property_rules"
    __table_args__ = (UniqueConstraint("property_id", "keyword", name="uq_property_keyword"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    property_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    keyword: Mapped[str] = mapped_column(String(100))

    property = relationship("Account")
