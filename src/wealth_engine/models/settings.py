from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from wealth_engine.db import Base


class AppSettings(Base):
    """Single-row table with app-wide preferences."""

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_name: Mapped[str | None] = mapped_column(String(100))
    base_currency: Mapped[str] = mapped_column(String(3), default="EUR")
    # mortgage installments are split into interest + capital (switched on from the preview)
    loan_split: Mapped[bool] = mapped_column(Boolean, default=False)
    # Home charts (net worth, balance, income, expenses, debt) start from this month, "YYYY-MM"
    charts_from: Mapped[str | None] = mapped_column(String(7))
    spending_from: Mapped[str | None] = mapped_column(String(7))  # Spending "Over time" charts
    portfolio_from: Mapped[str | None] = mapped_column(String(7))  # Portfolio value chart
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
