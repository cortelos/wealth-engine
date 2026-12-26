from datetime import date

from sqlalchemy import select

from wealth_engine.models import (
    Account,
    Asset,
    BalanceSnapshot,
    Category,
    Price,
    PropertyDetails,
    Trade,
    Transaction,
)
from wealth_engine.services.accounts import value_only_flows
from wealth_engine.services.portfolio import summary, timeline


def test_cash_out_realises_its_share_of_the_gain():
    acc = Account(name="PPR", type="brokerage", purpose="investment", opening_balance=800000)
    acc.opened_on = date(2024, 1, 1)
    acc.snapshots = [BalanceSnapshot(date=date(2025, 1, 1), value=1000000)]
    out = Transaction(date=date(2025, 1, 15), amount=-100000)
    flows = value_only_flows(acc, [out])
    assert flows.realised == [(date(2025, 1, 15), 20000)]  # 1,000 out: 200 gain, 800 own money
    assert flows.basis == 720000


def _setup(session):
    bank = Account(name="Conta", type="current", purpose="daily", opening_balance=500000)
    ppr = Account(
        name="PPR",
        type="brokerage",
        purpose="investment",
        tracking_mode="balance_only",
        opening_balance=100000,
        opened_on=date(2025, 1, 1),
    )
    house = Account(
        name="Casa",
        type="real_estate",
        purpose="investment",
        tracking_mode="balance_only",
        opening_balance=20000000,
        opened_on=date(2020, 1, 1),
    )
    loan = Account(name="Loan Casa", type="loan", purpose="daily", opening_balance=-5000000)
    gold = Account(name="Ouro", type="metals", purpose="investment", tracking_mode="detailed")
    session.add_all([bank, ppr, house, loan, gold])
    session.flush()
    session.add(BalanceSnapshot(account_id=ppr.id, date=date(2026, 12, 1), value=150000))
    session.add(BalanceSnapshot(account_id=house.id, date=date(2026, 6, 1), value=25000000))
    session.add(
        PropertyDetails(
            account_id=house.id,
            purchase_date=date(2020, 1, 1),
            purchase_price=18000000,
            purchase_costs=1000000,
            mortgage_account_id=loan.id,
        )
    )
    imob = Category(name="Imobiliario")
    session.add(imob)
    session.flush()
    manut = Category(name="Manutencao", parent_id=imob.id)
    renda = Category(name="Renda", parent_id=imob.id)
    imi = Category(name="IMI", parent_id=imob.id)
    session.add_all([manut, renda, imi])
    session.flush()
    year = date.today().year
    for amount, cat in ((-500000, manut), (120000, renda), (-20000, imi)):
        session.add(
            Transaction(
                account_id=bank.id,
                date=date(year, 3, 1),
                amount=amount,
                category_id=cat.id,
                property_id=house.id,
            )
        )
    asset = Asset(name="Gold", kind="gold", unit="g")
    session.add(asset)
    session.flush()
    for _i, (side, q, total, d) in enumerate(
        [("buy", "10", 80000, date(2025, 1, 1)), ("sell", "4", 40000, date(year, 2, 1))]
    ):
        t = Trade(
            account_id=gold.id,
            asset_id=asset.id,
            side=side,
            total_cents=total,
            fee_cents=0,
            date=d,
        )
        t.quantity_text = q
        session.add(t)
    session.add(Price(asset_id=asset.id, date=date(year, 2, 1), price_text="100", source="manual"))
    session.commit()
    return year


def test_portfolio_summary_and_page(client):
    with client.app.state.session_factory() as session:
        year = _setup(session)
        s = summary(session)
        names = [r.account.name for r in s.rows]
        assert names == ["Casa", "PPR", "Ouro"]  # no current account, no loan
        house, ppr, gold = s.rows
        assert house.put_in == 18000000 + 1000000 + 500000  # + Manutenção
        assert house.unrealised == 25000000 - 19500000
        assert house.equity == 25000000 - 5000000
        assert house.income_in(year) == 100000  # rent - IMI, Manutenção left out
        assert round(house.yield_in(year), 2) == round(100000 / 19500000 * 100, 2)
        assert s.houses.yield_in(year) == house.yield_in(year)
        assert ppr.unrealised == 50000
        assert gold.put_in == 48000 and gold.value == 60000
        assert gold.realised_in(year) == 40000 - 32000
        assert s.realised(year) == 8000
        series = timeline(session, s.rows)
        assert series["months"][-1] == date.today().strftime("%Y-%m")
        assert {c["key"] for c in series["classes"]} == {"real_estate", "brokers", "metals"}
    page = client.get("/portfolio")
    assert page.status_code == 200
    assert "Unrealised P/L" in page.text and "Equity" in page.text and "Net rent" in page.text
    assert "Realised by year" in page.text
    assert "0.5% on cost" in page.text
    assert "Break even" in page.text
    only = client.get("/portfolio?cls=metals")
    assert "Casa" not in only.text and "Ouro" in only.text


def test_property_details_form(client):
    client.follow_redirects = False
    with client.app.state.session_factory() as session:
        house = Account(name="Casa", type="real_estate", purpose="investment")
        loan = Account(name="Loan", type="loan", purpose="daily", opening_balance=-100)
        session.add_all([house, loan])
        session.commit()
        hid, lid = house.id, loan.id
    assert "Purchase, mortgage and sale" in client.get(f"/accounts/{hid}").text
    r = client.post(
        f"/accounts/{hid}/property-details",
        data={"purchase_price": "150.000,00", "mortgage_account_id": str(lid)},
    )
    assert r.status_code == 303 and "saved" in r.headers["location"]
    with client.app.state.session_factory() as session:
        d = session.get(PropertyDetails, hid)
        assert d.purchase_price == 15000000 and d.mortgage_account_id == lid
    r = client.post(f"/accounts/{hid}/property-details", data={"sold_on": "2026-01-01"})
    assert "error" in r.headers["location"]


def test_own_home_is_left_out_of_net_rent(client):
    with client.app.state.session_factory() as session:
        year = _setup(session)
        details = session.scalar(select(PropertyDetails))
        details.own_home = True
        session.commit()
        house = summary(session).rows[0]
        assert house.own_home and house.income_12m == 0 and house.income_in(year) == 0
        assert house.yield_12m is None and house.equity == 25000000 - 5000000
    page = client.get("/portfolio").text
    assert "own home" in page


def test_value_a_year_ago_and_total_return():
    from types import SimpleNamespace as NS

    from wealth_engine.services.portfolio import Row, value_on

    acc = NS(
        property_details=NS(purchase_date=date(2025, 1, 1), purchase_price=13000000),
        snapshots=[NS(date=date(2026, 1, 1), value=14000000)],
    )
    assert value_on(acc, date(2025, 7, 2)) == 13000000 + round(1000000 * 182 / 365)
    assert value_on(acc, date(2024, 6, 1)) == 13000000  # bought later: its price
    assert value_on(acc, date(2026, 6, 1)) == 14000000  # after the last value
    no_price = NS(property_details=None, snapshots=[NS(date=date(2026, 1, 1), value=1)])
    assert value_on(no_price, date(2025, 6, 1)) is None
    row = Row(acc, "real_estate", 15000000, None, value_ago=14000000, improvements_12m=100000)
    row.income_12m = 500000
    assert row.return_12m == 500000 + 1000000 - 100000
    assert round(row.return_12m_pct, 1) == 10.0
    row.own_home = True
    assert row.return_12m is None


def test_money_made_since_purchase():
    from datetime import timedelta
    from types import SimpleNamespace as NS

    from wealth_engine.services.portfolio import Row

    bought = date.today() - timedelta(days=round(365.25 * 4))
    row = Row(NS(), "real_estate", 12000000, None, put_in=10000000, bought_on=bought)
    row.income = {2024: 400000, 2025: 400000}
    row.rent_since = bought + timedelta(days=400)
    assert row.made == 2000000 + 800000
    assert round(row.made_pct) == 28
    assert row.made_yearly == 700000
    assert round(row.made_yearly_pct, 1) == round((1.28**0.25 - 1) * 100, 1)
    assert row.rent_missing


def test_break_even_uses_own_money():
    from types import SimpleNamespace as NS

    from wealth_engine.services.portfolio import Row

    row = Row(NS(), "real_estate", 10000000, None, put_in=6000000)
    row.mortgage = NS(balance=-3000000)  # 3.000 € paid down from a 3.750 € loan, say
    row.income = {2024: 1500000, 2025: 1500000}
    row.income_12m = 1500000
    assert row.invested_cash == 3000000
    assert row.recovered_pct == 100 and row.to_recover == 0 and row.years_to_recover is None
    row.income = {2025: 1500000}
    assert row.to_recover == 1500000 and row.years_to_recover == 1


def test_house_values_read_as_a_straight_line_in_charts():
    from wealth_engine.services.smooth import between

    pts = [(date(2025, 1, 1), 100), (date(2026, 1, 1), 200)]
    assert between(pts, date(2024, 12, 31)) is None
    assert between(pts, date(2025, 1, 1)) == 100
    assert between(pts, date(2025, 7, 2)) == 150
    assert between(pts, date(2027, 1, 1)) == 200


def test_investment_counts_in_house_cost_but_is_not_an_expense(client):
    from wealth_engine.services.history import monthly_flows
    from wealth_engine.services.spending import SpendingFilters, spending_summary

    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily", opening_balance=5000000)
        house = Account(
            name="Casa",
            type="real_estate",
            purpose="investment",
            tracking_mode="balance_only",
            opening_balance=20000000,
            opened_on=date(2020, 1, 1),
        )
        session.add_all([bank, house])
        session.flush()
        session.add(
            PropertyDetails(
                account_id=house.id, purchase_date=date(2020, 1, 1), purchase_price=14000000
            )
        )
        casa = Category(name="Casa")
        session.add(casa)
        session.flush()
        inv = Category(name="Obras", parent_id=casa.id, role="investment")  # found by role
        food = Category(name="Comida", parent_id=casa.id)
        session.add_all([inv, food])
        session.flush()
        session.add_all(
            [
                Transaction(
                    account_id=bank.id,
                    date=date(2025, 3, 1),
                    amount=-4500000,
                    category_id=inv.id,
                    property_id=house.id,
                    notes="Piscina",
                ),
                Transaction(
                    account_id=bank.id, date=date(2025, 3, 2), amount=-10000, category_id=food.id
                ),
            ]
        )
        session.commit()
        flows = monthly_flows(session, date(2025, 5, 1))
        spent = spending_summary(session, SpendingFilters())
        row = next(r for r in summary(session).rows if r.account.id == house.id)
        hid = house.id
    assert flows["expenses"][flows["months"].index("2025-03")] == 10000
    assert spent.expenses == -10000
    assert row.put_in == 18500000 and row.improvements == 4500000
    body = client.get(f"/accounts/{hid}").text
    assert "Piscina" in body and "Investments and maintenance" in body
