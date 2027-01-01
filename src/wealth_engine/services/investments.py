"""Holdings, FIFO cost and gains for assets you buy and sell (gold, crypto...).

Every trade is processed per asset in date order. Buys add a lot (quantity + what it cost,
fees included). Sells use up the oldest lots first (FIFO); the gain is what you received
minus the cost of the units sold. A move between two of your accounts takes lots out of one
account and puts them, with their original cost and date, into the other.
"""

import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.i18n import _, get_language
from wealth_engine.models import Account, Asset, Price, Side, Trade, Transaction
from wealth_engine.money import _pt_number

MATCH_DAYS = 7
TRADE_SOURCE = "trade"  # bank lines the app added for a trade (removed again when unlinked)
LINK_PREFIX = "trade-"  # transfer_id of a bank line linked to a trade: left out of Spending
SIDE_ORDER = {Side.BUY: 0, Side.TRANSFER_OUT: 1, Side.TRANSFER_IN: 2, Side.SELL: 3}
INVESTMENT_TYPES = ("metals", "crypto_exchange", "crypto_wallet", "brokerage", "savings")


class QuantityError(ValueError):
    pass


class OversellError(ValueError):
    def __init__(self, trade: Trade, held: Decimal):
        self.trade = trade
        self.held = held
        unit = trade.asset.unit if trade.asset else ""
        super().__init__(
            (
                _(
                    "On %(date)s you only held %(held)s %(unit)s of %(asset)s in this account, "
                    "so you can't sell %(qty)s."
                )
                if trade.side == Side.SELL
                else _(
                    "On %(date)s you only held %(held)s %(unit)s of %(asset)s in this account, "
                    "so you can't move %(qty)s."
                )
            )
            % {
                "date": f"{trade.date:%d/%m/%Y}",
                "held": fmt_qty(held),
                "unit": unit,
                "asset": trade.asset.name if trade.asset else _("this asset"),
                "qty": fmt_qty(trade.quantity),
            }
        )


def parse_quantity(text: str) -> Decimal:
    """'31,1' or '31.1' or '0.00012345' -> Decimal. The last , or . is the decimal mark."""
    cleaned = (text or "").strip().replace(" ", "").replace("\u00a0", "")
    if not cleaned:
        raise QuantityError(_("Enter a quantity."))
    if "," in cleaned and "." in cleaned:
        mark = "," if cleaned.rfind(",") > cleaned.rfind(".") else "."
        other = "." if mark == "," else ","
        cleaned = cleaned.replace(other, "").replace(mark, ".")
    else:
        cleaned = cleaned.replace(",", ".")
    if not re.fullmatch(r"\d*\.?\d+|\d+\.", cleaned):
        raise QuantityError(f"“{text}” is not a valid quantity.")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:  # pragma: no cover - guarded by regex
        raise QuantityError(f"“{text}” is not a valid quantity.") from exc
    if value <= 0:
        raise QuantityError(_("The quantity must be more than zero."))
    return value


def parse_price(text: str) -> Decimal:
    """A price per unit in euros, e.g. '82,15' or '0.00001234'."""
    try:
        return parse_quantity((text or "").replace("€", ""))
    except QuantityError as exc:
        raise QuantityError(str(exc).replace("quantity", "price")) from exc


def fmt_qty(value: Decimal | None) -> str:
    """1234.5 -> '1,234.5' (Portuguese: '1.234,5'); up to 8 decimals, no trailing zeros."""
    text = _qty_plain(value)
    return _pt_number(text) if get_language() == "pt" else text


def _qty_plain(value: Decimal | None) -> str:
    """1234.5 -> '1,234.5' whatever the language (for text that is stored)."""
    if value is None:
        return ""
    q = value.quantize(Decimal("0.00000001")).normalize()
    whole, _, frac = format(q, "f").partition(".")
    whole = f"{int(whole):,}" if whole.lstrip("-").isdigit() else whole
    return f"{whole}.{frac}" if frac else whole


def fmt_price(value: Decimal | None) -> str:
    """Euros per unit: 2 decimals, more when the price is below 1 euro."""
    if value is None:
        return ""
    text = f"{value:,.2f}" if abs(value) >= 1 else _qty_plain(value)
    return f"{_pt_number(text)} €" if get_language() == "pt" else f"€{text}"


def cents(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


@dataclass
class Lot:
    trade_id: int
    date: date
    quantity: Decimal
    cost: Decimal  # cents, for the quantity still held

    @property
    def unit_cost(self) -> Decimal:
        return self.cost / 100 / self.quantity if self.quantity else Decimal(0)


@dataclass
class Sale:
    trade: Trade
    proceeds: int  # cents
    cost: int  # cents, FIFO
    lots: list[Lot]

    @property
    def gain(self) -> int:
        return self.proceeds - self.cost


@dataclass
class Holding:
    account_id: int
    asset: Asset
    lots: list[Lot] = field(default_factory=list)
    price: Price | None = None

    @property
    def quantity(self) -> Decimal:
        return sum((lot.quantity for lot in self.lots), Decimal(0))

    @property
    def cost(self) -> int:
        return cents(sum((lot.cost for lot in self.lots), Decimal(0)))

    @property
    def value(self) -> int | None:
        if self.price is None:
            return None
        return cents(self.quantity * self.price.price * 100)

    @property
    def gain(self) -> int | None:
        return None if self.value is None else self.value - self.cost

    @property
    def gain_pct(self) -> float | None:
        if self.gain is None or not self.cost:
            return None
        return self.gain / self.cost * 100


@dataclass
class Book:
    holdings: dict[tuple[int, int], Holding]  # (account_id, asset_id) -> holding
    sales: list[Sale]

    def for_account(self, account_id: int) -> list[Holding]:
        rows = [h for (acc, _), h in self.holdings.items() if acc == account_id and h.lots]
        return sorted(rows, key=lambda h: h.asset.name.lower())

    def for_asset(self, asset_id: int) -> list[Holding]:
        return [h for (_, a), h in self.holdings.items() if a == asset_id and h.lots]


def _sort_key(t: Trade):
    return (t.date, SIDE_ORDER.get(Side(t.side), 9), t.id or 0)


def build_book(trades: list[Trade]) -> Book:
    """Run FIFO over the trades. Raises OversellError when a sale exceeds what is held."""
    holdings: dict[tuple[int, int], Holding] = {}
    sales: list[Sale] = []
    moved: dict[str, list[Lot]] = {}
    for t in sorted(trades, key=_sort_key):
        key = (t.account_id, t.asset_id)
        holding = holdings.get(key)
        if holding is None:
            holding = holdings[key] = Holding(t.account_id, t.asset)
        qty = t.quantity
        if t.side == Side.BUY:
            holding.lots.append(Lot(t.id, t.date, qty, Decimal(t.total_cents)))
        elif t.side == Side.TRANSFER_IN:
            lots = moved.pop(t.pair_id, None) if t.pair_id else None
            if lots is None:  # coins from outside the app: no cost known
                lots = [Lot(t.id, t.date, qty, Decimal(t.total_cents))]
            holding.lots.extend(lots)
            holding.lots.sort(key=lambda lot: (lot.date, lot.trade_id))
        else:  # sell or move out
            held = holding.quantity
            if qty > held:
                raise OversellError(t, held)
            taken = _take(holding, qty)
            if t.side == Side.SELL:
                cost = cents(sum((lot.cost for lot in taken), Decimal(0)))
                sales.append(Sale(t, t.total_cents, cost, taken))
            elif t.pair_id:
                moved[t.pair_id] = taken
    return Book(holdings, sales)


def _take(holding: Holding, qty: Decimal) -> list[Lot]:
    taken = []
    while qty > 0:
        lot = holding.lots[0]
        if lot.quantity <= qty:
            taken.append(holding.lots.pop(0))
            qty -= lot.quantity
        else:
            part_cost = lot.cost * qty / lot.quantity
            taken.append(Lot(lot.trade_id, lot.date, qty, part_cost))
            lot.quantity -= qty
            lot.cost -= part_cost
            qty = Decimal(0)
    return taken


def load_trades(session: Session) -> list[Trade]:
    return list(
        session.scalars(
            select(Trade).options(
                selectinload(Trade.asset),
                selectinload(Trade.account),
                selectinload(Trade.transaction),
            )
        )
    )


def latest_prices(session: Session) -> dict[int, Price]:
    prices: dict[int, Price] = {}
    for p in session.scalars(select(Price).order_by(Price.date)):
        prices[p.asset_id] = p  # later dates overwrite earlier ones
    return prices


def book(session: Session) -> Book:
    result = build_book(load_trades(session))
    prices = latest_prices(session)
    for holding in result.holdings.values():
        holding.price = prices.get(holding.asset.id)
    return result


@dataclass
class AccountInvestments:
    holdings_value: int  # cents, at the latest prices (cost when no price yet)
    cash_flow: int  # cents in/out of this account's own cash from trades
    as_of: date | None


def account_values(session: Session) -> dict[int, AccountInvestments]:
    """For each account with trades: value of what it holds and the cash its trades used."""
    trades = load_trades(session)
    if not trades:
        return {}
    result = build_book(trades)
    prices = latest_prices(session)
    out: dict[int, AccountInvestments] = {}
    for t in trades:
        entry = out.setdefault(t.account_id, AccountInvestments(0, 0, None))
        if t.uses_cash and t.side == Side.BUY:
            entry.cash_flow -= t.total_cents
        elif t.uses_cash and t.side == Side.SELL:
            entry.cash_flow += t.total_cents
    for (account_id, asset_id), holding in result.holdings.items():
        if not holding.lots:
            continue
        holding.price = prices.get(asset_id)
        entry = out[account_id]
        entry.holdings_value += holding.value if holding.value is not None else holding.cost
        if holding.price and (entry.as_of is None or holding.price.date > entry.as_of):
            entry.as_of = holding.price.date
    return out


def record_trade_price(session: Session, trade: Trade) -> None:
    """Each buy or sell also tells us the price that day, unless you typed one in."""
    unit = trade.unit_price
    if unit is None:
        return
    existing = session.scalar(
        select(Price).where(Price.asset_id == trade.asset_id, Price.date == trade.date)
    )
    if existing is None:
        session.add(
            Price(
                asset_id=trade.asset_id,
                date=trade.date,
                price_text=format(unit.quantize(Decimal("0.00000001")).normalize(), "f"),
                source="trade",
            )
        )
    elif existing.source == "trade":
        existing.price_text = format(unit.quantize(Decimal("0.00000001")).normalize(), "f")


def set_price(session: Session, asset_id: int, day: date, price: Decimal) -> Price:
    existing = session.scalar(select(Price).where(Price.asset_id == asset_id, Price.date == day))
    text = format(price.normalize(), "f")
    if existing:
        existing.price_text = text
        existing.source = "manual"
        return existing
    p = Price(asset_id=asset_id, date=day, price_text=text, source="manual")
    session.add(p)
    return p


# --- the bank line that paid for a trade -------------------------------------------------


def _bank_amount(trade: Trade) -> int:
    return -trade.total_cents if trade.side == Side.BUY else trade.total_cents


def find_payment(session: Session, trade: Trade, account_id: int) -> Transaction | None:
    amount = _bank_amount(trade)
    candidates = session.scalars(
        select(Transaction).where(
            Transaction.account_id == account_id,
            Transaction.amount == amount,
            Transaction.transfer_id.is_(None),
            Transaction.date >= trade.date - timedelta(days=MATCH_DAYS),
            Transaction.date <= trade.date + timedelta(days=MATCH_DAYS),
        )
    ).all()
    return min(candidates, key=lambda c: abs((c.date - trade.date).days), default=None)


def link_payment(session: Session, trade: Trade, account: Account) -> tuple[Transaction, bool]:
    """Link the trade to the bank line that paid it (or add that line). Returns (line, created)."""
    session.flush()
    tx = find_payment(session, trade, account.id)
    created = tx is None
    if created:
        asset = trade.asset or session.get(Asset, trade.asset_id)
        verb = "Buy" if trade.side == Side.BUY else "Sale of"
        tx = Transaction(
            account_id=account.id,
            date=trade.date,
            amount=_bank_amount(trade),
            description=f"{verb} {_qty_plain(trade.quantity)} {asset.unit} {asset.name}".replace(
                "  ", " "
            ),
            notes=trade.notes,
            source=TRADE_SOURCE,
        )
        session.add(tx)
        session.flush()
    tx.transfer_id = f"{LINK_PREFIX}{trade.id}"
    tx.category_id = None  # money moved into an investment is not spending
    tx.property_id = None
    trade.transaction_id = tx.id
    trade.transaction = tx
    return tx, created


def unlink_payment(session: Session, trade: Trade) -> None:
    tx = session.get(Transaction, trade.transaction_id) if trade.transaction_id else None
    trade.transaction_id = None
    trade.transaction = None
    if tx is None:
        return
    if tx.source == TRADE_SOURCE:
        session.delete(tx)
    else:
        tx.transfer_id = None


def delete_trade(session: Session, trade: Trade) -> None:
    unlink_payment(session, trade)
    if trade.pair_id:
        for other in session.scalars(
            select(Trade).where(Trade.pair_id == trade.pair_id, Trade.id != trade.id)
        ):
            session.delete(other)
    session.delete(trade)


def new_pair_id() -> str:
    return str(uuid.uuid4())


def trades_by_transaction(session: Session, txs) -> dict[int, Trade]:
    """Transaction id -> the trade it paid for (for the ⇄ badge on Transactions)."""
    ids = [t.id for t in txs if t.transfer_id and t.transfer_id.startswith(LINK_PREFIX)]
    if not ids:
        return {}
    trades = session.scalars(
        select(Trade).where(Trade.transaction_id.in_(ids)).options(selectinload(Trade.asset))
    )
    return {t.transaction_id: t for t in trades}


def investment_accounts(session: Session) -> list[Account]:
    """Accounts you can record trades in: investment accounts tracked in detail."""
    return list(
        session.scalars(
            select(Account)
            .where(
                Account.purpose == "investment",
                Account.tracking_mode == "detailed",
                Account.type.in_(INVESTMENT_TYPES),
                Account.archived.is_(False),
            )
            .order_by(Account.name)
        )
    )


def check_book(session: Session) -> None:
    """Raise OversellError if the trades as they stand (flushed) don't add up."""
    session.flush()
    build_book(load_trades(session))


def yearly_realised(sales: list[Sale]) -> dict[int, int]:
    out: dict[int, int] = defaultdict(int)
    for s in sales:
        out[s.trade.date.year] += s.gain
    return dict(sorted(out.items(), reverse=True))


def yearly_return(flows: list[tuple[date, int]]) -> float | None:
    """The steady yearly rate (like XIRR) that makes these cash flows add up to zero.

    Money you put in is negative, money you got out (and today's value) positive. Several
    purchases at different times are weighted by how long each one was invested.
    Returns a fraction (0.07 = 7% a year), or None if it can't be worked out.
    """
    flows = [(d, c) for d, c in flows if c]
    if len(flows) < 2 or not any(c < 0 for _d, c in flows) or not any(c > 0 for _d, c in flows):
        return None
    start = min(d for d, _c in flows)
    if (max(d for d, _c in flows) - start).days < 30:
        return None  # too short to say anything per year

    def npv(rate: float) -> float:
        return sum(c / (1 + rate) ** ((d - start).days / 365.25) for d, c in flows)

    lo, hi = -0.99, 10.0
    if npv(lo) * npv(hi) > 0:
        return None
    for _step in range(200):
        mid = (lo + hi) / 2
        if npv(lo) * npv(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2
