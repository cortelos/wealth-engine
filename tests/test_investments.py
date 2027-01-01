from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from wealth_engine.models import Account, Asset, BalanceSnapshot, Price, Trade, Transaction
from wealth_engine.services.investments import (
    OversellError,
    QuantityError,
    build_book,
    fmt_qty,
    parse_quantity,
)


def _t(id, side, qty, total, day, account=1, asset=None, pair=None):
    asset = asset or Asset(id=1, name="Gold", kind="gold", unit="g")
    t = Trade(
        id=id,
        account_id=account,
        asset_id=asset.id,
        asset=asset,
        side=side,
        total_cents=total,
        fee_cents=0,
        date=day,
        pair_id=pair,
    )
    t.quantity = Decimal(qty)
    return t


def test_parse_quantity():
    assert parse_quantity("31,1") == Decimal("31.1")
    assert parse_quantity("0.00012345") == Decimal("0.00012345")
    assert parse_quantity("1.234,5") == Decimal("1234.5")
    for bad in ("", "abc", "0", "-1"):
        with pytest.raises(QuantityError):
            parse_quantity(bad)
    assert fmt_qty(Decimal("1234.50000")) == "1,234.5"


def test_fifo_partial_sales_over_several_lots():
    gold = Asset(id=1, name="Gold", kind="gold", unit="g")
    trades = [
        _t(1, "buy", "10", 80000, date(2025, 1, 1), asset=gold),  # €80/g
        _t(2, "buy", "5", 45000, date(2025, 6, 1), asset=gold),  # €90/g
        _t(3, "sell", "12", 120000, date(2026, 1, 1), asset=gold),  # €100/g
    ]
    book = build_book(trades)
    sale = book.sales[0]
    assert sale.cost == 80000 + 2 * 9000  # 10 g at 80 + 2 g at 90
    assert sale.gain == 120000 - 98000
    holding = book.holdings[(1, 1)]
    assert holding.quantity == Decimal(3)
    assert holding.cost == 27000


def test_fees_are_part_of_cost_and_oversell_is_refused():
    gold = Asset(id=1, name="Gold", kind="gold", unit="g")
    with pytest.raises(OversellError, match="only held 1"):
        build_book(
            [
                _t(1, "buy", "1", 10350, date(2025, 1, 1), asset=gold),
                _t(2, "sell", "2", 20000, date(2025, 2, 1), asset=gold),
            ]
        )


def test_move_keeps_cost_and_date():
    btc = Asset(id=2, name="Bitcoin", kind="crypto", unit="BTC")
    trades = [
        _t(1, "buy", "0.5", 2000000, date(2025, 1, 1), account=1, asset=btc),
        _t(2, "transfer_out", "0.2", 0, date(2025, 3, 1), account=1, asset=btc, pair="p"),
        _t(3, "transfer_in", "0.2", 0, date(2025, 3, 1), account=2, asset=btc, pair="p"),
        _t(4, "sell", "0.2", 1000000, date(2025, 4, 1), account=2, asset=btc),
    ]
    book = build_book(trades)
    assert book.holdings[(1, 2)].quantity == Decimal("0.3")
    assert book.holdings[(1, 2)].cost == 1200000
    assert book.sales[0].cost == 800000  # moved lot kept its €40,000/BTC price
    assert book.holdings[(2, 2)].quantity == 0


def _setup(client):
    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily", opening_balance=100000_00)
        metals = Account(name="Ouro", type="metals", purpose="investment", tracking_mode="detailed")
        degiro = Account(
            name="DEGIRO", type="brokerage", purpose="investment", tracking_mode="balance_only"
        )
        session.add_all([bank, metals, degiro])
        session.flush()
        paid = Transaction(
            account_id=bank.id,
            date=date(2025, 3, 13),
            amount=-245000,
            description="COMPRA OURO",
            source="import",
        )
        session.add(paid)
        session.commit()
        return bank.id, metals.id, degiro.id, paid.id


def test_trade_pages_and_bank_link(client):
    client.follow_redirects = False
    bank, metals, degiro, paid = _setup(client)
    assert client.get("/investments").status_code == 200
    r = client.post("/investments/assets", data={"name": "Gold", "kind": "gold", "unit": "g"})
    assert r.status_code == 303
    with client.app.state.session_factory() as session:
        gold = session.scalar(select(Asset)).id

    # buy linked to the existing bank line (2 days apart)
    r = client.post(
        "/investments/trades/new",
        data={
            "side": "buy",
            "account_id": metals,
            "asset_id": gold,
            "date": "2025-03-12",
            "quantity": "31,1",
            "total": "2.450,00",
            "fee": "35",
            "pay": str(bank),
        },
    )
    assert r.status_code == 303, r.text
    assert "Linked" in r.headers["location"]
    with client.app.state.session_factory() as session:
        tx = session.get(Transaction, paid)
        assert tx.transfer_id.startswith("trade-")
        assert session.scalar(select(Price)).source == "trade"

    # the linked line is left out of Spending and shows a badge
    page = client.get(f"/transactions?account={bank}")
    assert "⇄ Buy Gold" in page.text
    assert "COMPRA OURO" not in client.get("/spending").text

    # a second buy with no bank line: the line is added
    r = client.post(
        "/investments/trades/new",
        data={
            "side": "buy",
            "account_id": metals,
            "asset_id": gold,
            "date": "2025-06-01",
            "quantity": "10",
            "total": "900",
            "pay": str(bank),
        },
    )
    assert "Added" in r.headers["location"]

    # set today's price: the metals account is worth quantity x price
    client.post(f"/investments/assets/{gold}/price", data={"price": "100", "date": "2026-12-01"})
    with client.app.state.session_factory() as session:
        from wealth_engine.services.accounts import balance_for

        assert balance_for(session, session.get(Account, metals)).balance == 411000
    assert "€4,110" in client.get("/investments").text
    assert "Assets and prices" in client.get("/investments/assets").text
    page = client.get(f"/investments/assets/{gold}").text
    assert "Purchases still held" in page
    assert "▲ 11.11%" in page  # 100 € vs the 90 € of the purchase
    assert "Holdings" in client.get(f"/accounts/{metals}").text

    # selling more than held is refused
    r = client.post(
        "/investments/trades/new",
        data={
            "side": "sell",
            "account_id": metals,
            "asset_id": gold,
            "date": "2026-12-02",
            "quantity": "50",
            "total": "5000",
        },
    )
    assert r.status_code == 422
    assert "only held 41.1" in r.text

    # sale preview shows the FIFO gain
    preview = client.post(
        "/investments/trades/preview",
        data={
            "side": "sell",
            "account_id": metals,
            "asset_id": gold,
            "date": "2026-12-02",
            "quantity": "31,1",
            "total": "3110",
        },
    )
    assert "+€660.00" in preview.text

    # deleting the trade unlinks the imported line and removes the added one
    with client.app.state.session_factory() as session:
        trades = session.scalars(select(Trade).order_by(Trade.id)).all()
        ids = [t.id for t in trades]
    for trade_id in reversed(ids):
        assert client.post(f"/investments/trades/{trade_id}/delete").status_code == 303
    with client.app.state.session_factory() as session:
        assert session.get(Transaction, paid).transfer_id is None
        assert len(session.scalars(select(Transaction)).all()) == 1


def test_balance_only_account_keeps_its_snapshot_after_a_transfer(client):
    bank, metals, degiro, paid = _setup(client)
    with client.app.state.session_factory() as session:
        session.add(BalanceSnapshot(account_id=degiro, date=date(2026, 12, 1), value=500000))
        session.add(
            Transaction(account_id=degiro, date=date(2026, 12, 2), amount=10000, source="manual")
        )
        session.commit()
        from wealth_engine.services.accounts import balance_for

        assert balance_for(session, session.get(Account, degiro)).balance == 500000
    assert "DEGIRO" in client.get("/investments").text


def test_move_between_accounts(client):
    client.follow_redirects = False
    bank, metals, degiro, paid = _setup(client)
    with client.app.state.session_factory() as session:
        wallet = Account(
            name="Wallet", type="crypto_wallet", purpose="investment", tracking_mode="detailed"
        )
        session.add(wallet)
        session.commit()
        wallet = wallet.id
    client.post("/investments/assets", data={"name": "Bitcoin", "kind": "crypto", "unit": "BTC"})
    client.post(
        "/investments/trades/new",
        data={
            "side": "buy",
            "account_id": metals,
            "asset_id": 1,
            "date": "2025-01-01",
            "quantity": "0.5",
            "total": "20000",
            "pay": "",
        },
    )
    r = client.post(
        "/investments/moves/new",
        data={
            "asset_id": 1,
            "from_id": metals,
            "to_id": wallet,
            "quantity": "0.2",
            "date": "2025-02-01",
        },
    )
    assert r.status_code == 303
    r = client.post(
        "/investments/moves/new",
        data={
            "asset_id": 1,
            "from_id": metals,
            "to_id": wallet,
            "quantity": "1",
            "date": "2025-02-02",
        },
    )
    assert r.status_code == 422
    page = client.get(f"/accounts/{wallet}").text
    assert "0.2 BTC" in page


def test_balance_only_gain_is_value_minus_money_put_in(client):
    bank, metals, degiro, paid = _setup(client)
    with client.app.state.session_factory() as session:
        session.get(Account, degiro).opening_balance = 100000
        session.add(BalanceSnapshot(account_id=degiro, date=date(2026, 12, 1), value=180000))
        session.add(
            Transaction(account_id=degiro, date=date(2026, 6, 1), amount=50000, source="manual")
        )
        session.commit()
        from wealth_engine.services.accounts import balance_for

        b = balance_for(session, session.get(Account, degiro))
        assert (b.balance, b.invested, b.gain) == (180000, 150000, 30000)
    assert "+€300" in client.get(f"/accounts/{degiro}").text
    assert "+€300 (+20.0%)" in client.get("/investments").text


def test_yearly_return():
    from datetime import date

    from wealth_engine.services.investments import yearly_return

    # 3.750 € grown to 5.173 € in exactly 7 years ≈ 4,7% a year
    r = yearly_return([(date(2019, 12, 11), -375000), (date(2026, 12, 11), 517300)])
    assert abs(r - ((517300 / 375000) ** (1 / 7) - 1)) < 0.001
    # a second purchase a year before the end counts for one year only
    r2 = yearly_return(
        [(date(2020, 1, 1), -100000), (date(2025, 1, 1), -100000), (date(2026, 1, 1), 220000)]
    )
    assert 0.02 < r2 < 0.05
    assert yearly_return([(date(2026, 1, 1), -100), (date(2026, 1, 10), 110)]) is None
