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
from datetime import date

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
