"""Solar panels: what they cost, the grid tariffs, and the energy used and sold each month.

Standalone: nothing here is linked to an account, a house or a bank line. The page only
tracks how much the panels have saved and when they pay for themselves.
"""

from datetime import date

from sqlalchemy import Date, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from wealth_engine.db import Base


class SolarSystem(Base):
    __tablename__ = "solar_systems"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    start: Mapped[date] = mapped_column(Date)
    investment: Mapped[int] = mapped_column(Integer, default=0)  # cents
    notes: Mapped[str | None] = mapped_column(Text)

    tariffs: Mapped[list["SolarTariff"]] = relationship(
        back_populates="system", cascade="all, delete-orphan", order_by="SolarTariff.valid_from"
    )
    readings: Mapped[list["SolarReading"]] = relationship(
        back_populates="system", cascade="all, delete-orphan", order_by="SolarReading.month"
    )


class SolarTariff(Base):
    """Grid prices from a date on (€/kWh, before VAT for the grid, as paid for the sale).

    The price of energy you use yourself = (off-peak × off-peak share + peak × the rest)
    × (1 + VAT). The share depends on the season: summer is April to October.
    """

    __tablename__ = "solar_tariffs"
    __table_args__ = (UniqueConstraint("system_id", "valid_from", name="uq_solar_tariff_from"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("solar_systems.id", ondelete="CASCADE"))
    valid_from: Mapped[date] = mapped_column(Date)
    offpeak: Mapped[float] = mapped_column(Float)  # "vazio"
    peak: Mapped[float] = mapped_column(Float)  # "cheias"
    vat_pct: Mapped[float] = mapped_column(Float, default=23.0)
    summer_offpeak: Mapped[float] = mapped_column(Float)  # share 0..1, April-October
    winter_offpeak: Mapped[float] = mapped_column(Float)  # share 0..1, November-March
    sale_price: Mapped[float] = mapped_column(Float)  # what you get per kWh sold

    system: Mapped[SolarSystem] = relationship(back_populates="tariffs")


class SolarReading(Base):
    """kWh used and sold in one month. A price typed here wins over the tariff."""

    __tablename__ = "solar_readings"
    __table_args__ = (UniqueConstraint("system_id", "month", name="uq_solar_reading_month"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    system_id: Mapped[int] = mapped_column(ForeignKey("solar_systems.id", ondelete="CASCADE"))
    month: Mapped[str] = mapped_column(String(7))  # "YYYY-MM"
    used_kwh: Mapped[float] = mapped_column(Float, default=0.0)
    sold_kwh: Mapped[float] = mapped_column(Float, default=0.0)
    used_price: Mapped[float | None] = mapped_column(Float)
    sale_price: Mapped[float | None] = mapped_column(Float)

    system: Mapped[SolarSystem] = relationship(back_populates="readings")
