"""Cars: what each one cost to buy, own and run, its km and (electric cars) battery range.

Running costs come from the transactions tagged to the car (transactions.car_id). Costs from
before the bank history are kept as car costs: shown on the car page, never in an account.
"""

from datetime import date

from sqlalchemy import Boolean, Date, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from wealth_engine.db import Base


class Car(Base):
    __tablename__ = "cars"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    keywords: Mapped[str | None] = mapped_column(String(200))  # comma separated, in notes
    bought_on: Mapped[date | None] = mapped_column(Date)
    purchase_price: Mapped[int] = mapped_column(Integer, default=0)  # cents
    # the bank line of the purchase (category with the investment role), if there is one
    purchase_tx_id: Mapped[int | None] = mapped_column(Integer)  # transactions.id
    sold_on: Mapped[date | None] = mapped_column(Date)
    electric: Mapped[bool] = mapped_column(Boolean, default=False)  # shows battery range
    notes: Mapped[str | None] = mapped_column(Text)

    odometer: Mapped[list["CarOdometer"]] = relationship(
        cascade="all, delete-orphan", order_by="CarOdometer.date"
    )
    values: Mapped[list["CarValue"]] = relationship(
        cascade="all, delete-orphan", order_by="CarValue.date"
    )
    ranges: Mapped[list["CarRange"]] = relationship(
        cascade="all, delete-orphan", order_by="CarRange.date"
    )
    costs: Mapped[list["CarCost"]] = relationship(
        cascade="all, delete-orphan", order_by="CarCost.date"
    )


class CarOdometer(Base):
    __tablename__ = "car_odometer"

    id: Mapped[int] = mapped_column(primary_key=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    km: Mapped[int] = mapped_column(Integer)


class CarValue(Base):
    """What the car is worth on a date (the latest one is its residual value)."""

    __tablename__ = "car_values"

    id: Mapped[int] = mapped_column(primary_key=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    value: Mapped[int] = mapped_column(Integer)  # cents


class CarRange(Base):
    """Battery range (e.g. EPA km at 100%) on a date, for electric cars."""

    __tablename__ = "car_range"

    id: Mapped[int] = mapped_column(primary_key=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    km: Mapped[float] = mapped_column(Float)


class CarCost(Base):
    """A cost paid outside your accounts (e.g. before the bank history): no transaction."""

    __tablename__ = "car_costs"

    id: Mapped[int] = mapped_column(primary_key=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    amount: Mapped[int] = mapped_column(Integer)  # cents, positive = cost
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    notes: Mapped[str | None] = mapped_column(Text)

    category = relationship("Category")
