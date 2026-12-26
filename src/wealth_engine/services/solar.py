"""Solar panels: price of each month's energy, what it saved, and the break even.

Same formulas as André's sheet:
- energy you use yourself is worth the grid price you didn't pay:
  (off-peak × off-peak share + peak × (1 − share)) × (1 + VAT), share by season;
- energy you sell is worth the sale price;
- saving per year = everything saved so far ÷ days since the start × 365;
- break even (years) = investment ÷ saving per year.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from wealth_engine.models import SolarReading, SolarSystem, SolarTariff

SUMMER = range(4, 11)  # April to October


def is_summer(month: str) -> bool:
    return int(month[5:7]) in SUMMER


def tariff_for(tariffs: list[SolarTariff], month: str) -> SolarTariff | None:
    """The tariff in force on the 1st of the month (else the oldest one, for early months)."""
    first = date.fromisoformat(month + "-01")
    ordered = sorted(tariffs, key=lambda t: t.valid_from)
    found = None
    for t in ordered:
        if t.valid_from <= first:
            found = t
    return found or (ordered[0] if ordered else None)


def grid_price(t: SolarTariff, month: str) -> float:
    share = t.summer_offpeak if is_summer(month) else t.winter_offpeak
    return (t.offpeak * share + t.peak * (1 - share)) * (1 + t.vat_pct / 100)


@dataclass
class Month:
    reading: SolarReading
    used_price: float | None
    sale_price: float | None
    used_typed: bool  # the price was typed on the month, not taken from the tariff
    sale_typed: bool
    partial: bool = False

    @property
    def month(self) -> str:
        return self.reading.month

    @property
    def saved(self) -> float:  # euros
        return self.reading.used_kwh * (self.used_price or 0)

    @property
    def earned(self) -> float:  # euros
        return self.reading.sold_kwh * (self.sale_price or 0)

    @property
    def total(self) -> float:
        return self.saved + self.earned


def months(system: SolarSystem, today: date | None = None) -> list[Month]:
    today = today or date.today()
    current = today.strftime("%Y-%m")
    out = []
    for r in sorted(system.readings, key=lambda r: r.month):
        t = tariff_for(system.tariffs, r.month)
        used = r.used_price if r.used_price is not None else (grid_price(t, r.month) if t else None)
        sale = r.sale_price if r.sale_price is not None else (t.sale_price if t else None)
        out.append(
            Month(
                reading=r,
                used_price=used,
                sale_price=sale,
                used_typed=r.used_price is not None,
                sale_typed=r.sale_price is not None,
                partial=r.month >= current,
            )
        )
    return out


@dataclass
class Summary:
    investment: float  # euros
    saved: float  # self-consumption, euros
    earned: float  # sold, euros
    days: int
    rows: list[Month] = field(default_factory=list)
    start: date | None = None

    @property
    def total(self) -> float:
        return self.saved + self.earned

    @property
    def recovered_pct(self) -> float | None:
        return self.total / self.investment * 100 if self.investment else None

    @property
    def per_year(self) -> float | None:
        return self.total / self.days * 365 if self.days > 0 else None

    @property
    def per_month(self) -> float | None:
        return self.per_year / 12 if self.per_year is not None else None

    @property
    def break_even_years(self) -> float | None:
        """Years from the start until the savings pay for the panels (as in the sheet)."""
        if not self.per_year or not self.investment:
            return None
        return self.investment / self.per_year

    @property
    def break_even_date(self) -> date | None:
        years = self.break_even_years
        if years is None or self.start is None:
            return None
        return self.start + timedelta(days=round(years * 365.25))

    @property
    def years_to_go(self) -> float | None:
        if not self.per_year or not self.investment:
            return None
        return max(0.0, (self.investment - self.total) / self.per_year)

    def chart(self) -> dict:
        """Monthly saved/earned bars and the running total against the investment."""
        running = 0.0
        cumulative = []
        for m in self.rows:
            running += m.total
            cumulative.append(round(running, 2))
        avg = _avg12([m.total for m in self.rows], self.rows)
        return {
            "avg12": avg,
            "kwh": [round(m.reading.used_kwh + m.reading.sold_kwh, 1) for m in self.rows],
            "kwh_avg12": _avg12(
                [m.reading.used_kwh + m.reading.sold_kwh for m in self.rows], self.rows
            ),
            "months": [m.month for m in self.rows],
            "saved": [round(m.saved, 2) for m in self.rows],
            "earned": [round(m.earned, 2) for m in self.rows],
            "cumulative": cumulative,
            "investment": round(self.investment, 2),
        }


def _avg12(values: list[float], rows: list[Month]) -> list[float | None]:
    """Trailing 12-month average, complete months only (None before 12 months)."""
    return [
        round(sum(values[i - 11 : i + 1]) / 12, 2) if i >= 11 and not rows[i].partial else None
        for i in range(len(values))
    ]


def summary(system: SolarSystem, today: date | None = None) -> Summary:
    today = today or date.today()
    rows = months(system, today)
    return Summary(
        investment=system.investment / 100,
        saved=sum(m.saved for m in rows),
        earned=sum(m.earned for m in rows),
        days=(today - system.start).days,
        rows=rows,
        start=system.start,
    )


def parse_number(text: str | None) -> float | None:
    """'0,0945', '1.037,5', '466' or '0.154' -> float. Empty -> None. Raises ValueError."""
    s = (text or "").strip().replace(" ", "").replace("€", "").replace("%", "")
    if not s:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    return float(s)
