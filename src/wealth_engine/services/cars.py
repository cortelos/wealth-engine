"""Cars: running costs by type and year, real cost of ownership, km and battery range.

- Running costs = transactions tagged to the car (money out) + car costs paid outside the
  bank. Each one's type is its sub-category (Seguro, IUC, Manutenção...). Energy (fuel,
  charging: categories with the car_energy role) is counted apart, so the car's cost can be
  shown with and without it.
- Real cost = purchase price − current value + running costs (what owning it has cost you).
- Per month: real cost ÷ months owned. Per km: real cost ÷ km driven.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.models import Car, Category, Transaction
from wealth_engine.services import categories as cats
from wealth_engine.services.properties import normalise


@dataclass
class Cost:
    date: date
    amount: int  # cents, positive = cost
    type: str  # sub-category name
    notes: str
    energy: bool
    tx: Transaction | None = None  # None: a cost paid outside the bank (car_costs)


@dataclass
class CarSummary:
    car: Car
    costs: list[Cost] = field(default_factory=list)
    today: date = field(default_factory=date.today)

    @property
    def end(self) -> date:
        return self.car.sold_on or self.today

    @property
    def value(self) -> int | None:
        return self.car.values[-1].value if self.car.values else None

    @property
    def running(self) -> int:
        return sum(c.amount for c in self.costs)

    @property
    def energy(self) -> int:
        return sum(c.amount for c in self.costs if c.energy)

    @property
    def running_no_energy(self) -> int:
        return self.running - self.energy

    def real_cost(self, with_energy: bool = True) -> int | None:
        if self.value is None and not self.car.sold_on:
            return None
        lost = self.car.purchase_price - (self.value or 0)
        return lost + (self.running if with_energy else self.running_no_energy)

    @property
    def months(self) -> float | None:
        if not self.car.bought_on:
            return None
        return max((self.end - self.car.bought_on).days, 1) / 365.25 * 12

    def per_month(self, with_energy: bool = True) -> float | None:
        cost, months = self.real_cost(with_energy), self.months
        return cost / months if cost is not None and months else None

    @property
    def km_driven(self) -> int | None:
        odo = self.car.odometer
        return odo[-1].km - odo[0].km if len(odo) >= 2 else None

    def per_km(self, with_energy: bool = True) -> float | None:
        cost, km = self.real_cost(with_energy), self.km_driven
        return cost / km if cost is not None and km else None

    @property
    def km_per_day(self) -> float | None:
        odo = self.car.odometer
        if len(odo) < 2:
            return None
        days = (odo[-1].date - odo[0].date).days
        return (odo[-1].km - odo[0].km) / days if days > 0 else None

    def km_stats(self) -> dict | None:
        d = self.km_per_day
        if d is None:
            return None
        return {"day": d, "week": d * 7, "month": d * 365.25 / 12, "year": d * 365.25}

    def range_rows(self) -> list[dict]:
        rows = self.car.ranges
        if not rows:
            return []
        first = rows[0].km
        return [
            {"r": r, "delta": r.km - first, "pct": (r.km - first) / first * 100 if first else 0}
            for r in rows
        ]

    def by_type(self) -> tuple[list[int], list[dict]]:
        """Years (newest first) and one row per type with its total per year and overall."""
        table: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
        energy_types = set()
        for c in self.costs:
            table[c.type][c.date.year] += c.amount
            if c.energy:
                energy_types.add(c.type)
        years = sorted({c.date.year for c in self.costs}, reverse=True)
        rows = [
            {
                "type": t,
                "energy": t in energy_types,
                "years": dict(v),
                "total": sum(v.values()),
            }
            for t, v in table.items()
        ]
        rows.sort(key=lambda r: (r["energy"], -r["total"]))
        return years, rows

    def year_totals(self, years: list[int]) -> dict[int, int]:
        out: dict[int, int] = defaultdict(int)
        for c in self.costs:
            out[c.date.year] += c.amount
        return {y: out.get(y, 0) for y in years}


MAINTENANCE_WORDS = ("manuten", "pneu", "inspe", "revis", "repara")  # sub-category names
WINDOW = 12  # months in the moving averages


def is_maintenance(type_name: str) -> bool:
    name = normalise(type_name)
    return any(w in name for w in MAINTENANCE_WORDS)


def _month_end(ym: tuple[int, int]) -> date:
    y, m = ym
    return date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)


def _months(first: date, last: date) -> list[tuple[int, int]]:
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _km_at(readings: list, day: date) -> float | None:
    """Odometer on a day, straight line between readings; None outside them."""
    if not readings or day < readings[0].date or day > readings[-1].date:
        return None
    for a, b in zip(readings, readings[1:], strict=False):
        if a.date <= day <= b.date:
            span = (b.date - a.date).days
            return a.km + (b.km - a.km) * ((day - a.date).days / span if span else 1)
    return float(readings[-1].km)


def charts(s: CarSummary) -> dict | None:
    """Monthly series from the month bought up to last month (or the month sold).

    - km_year: km driven in the 12 months up to that month; before a year of readings,
      the pace so far turned into a year. km_month: km in that month (straight line
      between odometer readings).
    - with / without: running costs per month, average of the last 12 months (from the
      first full year), with and without energy; with_amort adds the value lost (amortisation).
    - maint / maint_avg: maintenance (servicing, tyres, inspection) each month and its
      12-month average.
    """
    first = s.car.bought_on or (s.costs[0].date if s.costs else None)
    last = s.car.sold_on or (s.today.replace(day=1) - timedelta(days=1))
    if not first or last < first:
        return None
    months = _months(first, last)
    index = {ym: i for i, ym in enumerate(months)}
    total, energy, maint = [0] * len(months), [0] * len(months), [0] * len(months)
    for c in s.costs:
        i = index.get((c.date.year, c.date.month))
        if i is None:
            continue
        total[i] += c.amount
        if c.energy:
            energy[i] += c.amount
        if is_maintenance(c.type):
            maint[i] += c.amount

    def avg(values: list[int]) -> list[int | None]:
        # a full year only: one yearly bill (insurance, IUC) would swamp a shorter window
        return [
            round(sum(values[i - WINDOW + 1 : i + 1]) / WINDOW) if i >= WINDOW - 1 else None
            for i in range(len(values))
        ]

    odo = list(s.car.odometer)
    km_year: list[int | None] = []
    for ym in months:
        end = _month_end(ym)
        now = _km_at(odo, end)
        if now is None or not odo:
            km_year.append(None)
            continue
        start = _month_end((end.year - 1, end.month))
        before = _km_at(odo, start) if start >= odo[0].date else None
        if before is not None:
            km_year.append(round(now - before))
        else:
            days = (end - odo[0].date).days
            km_year.append(round((now - odo[0].km) / days * 365.25) if days >= 30 else None)
    # km each month: odometer at month end minus the month before (or the first reading)
    km_month: list[int | None] = []
    for ym in months:
        end = _month_end(ym)
        now = _km_at(odo, end)
        if now is None:
            km_month.append(None)
            continue
        prev_end = end.replace(day=1) - timedelta(days=1)
        before = _km_at(odo, prev_end)
        km_month.append(round(now - (before if before is not None else odo[0].km)))
    # amortisation: the value falls in a straight line from the purchase price through each
    # value reading; after the last one it keeps the last slope
    points = [(s.car.bought_on, s.car.purchase_price)] if s.car.bought_on else []
    points += [(v.date, v.value) for v in s.car.values if not points or v.date > points[0][0]]
    lost = [0] * len(months)
    if len(points) >= 2:

        def value_at(day: date) -> float:
            for (d0, v0), (d1, v1) in zip(points, points[1:], strict=False):
                if day <= d1:
                    return v0 + (v1 - v0) * (day - d0).days / max((d1 - d0).days, 1)
            (d0, v0), (d1, v1) = points[-2], points[-1]
            return v1 + (v1 - v0) * (day - d1).days / max((d1 - d0).days, 1)

        for i, ym in enumerate(months):
            end = _month_end(ym)
            start = max(end.replace(day=1) - timedelta(days=1), points[0][0])
            lost[i] = round(value_at(start) - value_at(end))

    # costs by type in the last 12 months shown (the same year as the averages end on)
    year_from = months[max(0, len(months) - WINDOW)]
    by_type: dict[str, int] = defaultdict(int)
    for c in s.costs:
        if year_from <= (c.date.year, c.date.month) <= months[-1] and c.amount > 0:
            by_type[c.type] += c.amount
    pie = sorted(by_type.items(), key=lambda kv: -kv[1])
    return {
        "pie": {
            "labels": [k for k, _ in pie],
            "values": [v for _, v in pie],
            "from": f"{year_from[0]}-{year_from[1]:02d}",
            "to": f"{months[-1][0]}-{months[-1][1]:02d}",
        },
        "months": [f"{y}-{m:02d}" for y, m in months],
        "km_year": km_year,
        "km_month": km_month,
        "with": avg(total),
        "without": avg([t - e for t, e in zip(total, energy, strict=True)]),
        "with_amort": avg([t + a for t, a in zip(total, lost, strict=True)]) if any(lost) else [],
        "maint": maint,
        "maint_avg": avg(maint),
    }


def _type_name(cat: Category | None) -> str:
    return cat.name if cat else "—"


def load_cars(session: Session) -> list[Car]:
    return session.scalars(
        select(Car)
        .options(
            selectinload(Car.odometer),
            selectinload(Car.values),
            selectinload(Car.ranges),
            selectinload(Car.costs),
        )
        .order_by(Car.sold_on.is_not(None), Car.name)
    ).all()


def summary(session: Session, car: Car, today: date | None = None) -> CarSummary:
    roles = cats.roles(session)
    txs = session.scalars(
        select(Transaction)
        .where(Transaction.car_id == car.id, Transaction.transfer_id.is_(None))
        .options(selectinload(Transaction.category), selectinload(Transaction.account))
        .order_by(Transaction.date)
    ).all()
    costs = []
    for t in txs:
        if t.id == car.purchase_tx_id or roles.get(t.category_id) == cats.INVESTMENT:
            continue  # the purchase is its own number, not a running cost
        costs.append(
            Cost(
                date=t.date,
                amount=-t.amount,
                type=_type_name(t.category),
                notes=t.notes or t.description or "",
                energy=roles.get(t.category_id) == cats.CAR_ENERGY,
                tx=t,
            )
        )
    for c in car.costs:
        costs.append(
            Cost(
                date=c.date,
                amount=c.amount,
                type=_type_name(c.category),
                notes=c.notes or "",
                energy=roles.get(c.category_id) == cats.CAR_ENERGY,
            )
        )
    costs.sort(key=lambda c: c.date)
    return CarSummary(car=car, costs=costs, today=today or date.today())


def keywords(car: Car) -> list[str]:
    return [normalise(w).strip() for w in (car.keywords or "").split(",") if w.strip()]


def _matches(words: list[str], text: str) -> bool:
    plain = normalise(text)
    return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", plain) for w in words)


def match_car(cars: list[Car], *texts: str | None) -> Car | None:
    """The car whose keywords appear in the notes/description (None when none or several)."""
    text = " ".join(t or "" for t in texts)
    found = [c for c in cars if keywords(c) and _matches(keywords(c), text)]
    return found[0] if len(found) == 1 else None


def untagged_matches(session: Session, car: Car) -> list[Transaction]:
    """Money-out lines whose notes match this car's keywords and that have no car yet."""
    words = keywords(car)
    if not words:
        return []
    others = [c for c in load_cars(session) if c.id != car.id]
    out = []
    for t in session.scalars(
        select(Transaction)
        .where(Transaction.car_id.is_(None), Transaction.amount < 0)
        .options(selectinload(Transaction.category))
        .order_by(Transaction.date)
    ):
        text = f"{t.notes or ''} {t.description or ''}"
        if t.id == car.purchase_tx_id or not _matches(words, text):
            continue
        if any(_matches(keywords(o), text) for o in others):
            continue  # names two cars: leave it for you to pick
        out.append(t)
    return out
