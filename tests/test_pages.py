from datetime import date, timedelta

from wealth_engine.models import Account, BalanceSnapshot, Transaction
from wealth_engine.services.history import year_ago


def test_welcome_page(client):
    response = client.get("/")
    assert response.status_code == 200
    body = response.text
    assert "Net worth" in body and "Expenses" in body and "Debt" in body
    assert "Get started" not in body


def test_home_compares_with_a_year_ago(client):
    today = date.today()
    end = today.replace(day=1) - timedelta(days=1)  # Home stops at the end of last month
    ago = year_ago(end)
    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily", opening_balance=100000)
        loan = Account(
            name="Loan", type="loan", purpose="daily", opening_balance=-1000000, opened_on=ago
        )
        session.add_all([bank, loan])
        session.flush()
        session.add(BalanceSnapshot(account_id=loan.id, date=end, value=-800000))
        session.add_all(
            [
                Transaction(account_id=bank.id, date=ago - timedelta(days=40), amount=-10000),
                Transaction(account_id=bank.id, date=end, amount=-15000),
                Transaction(account_id=bank.id, date=today, amount=-99900),  # month not over
            ]
        )
        session.commit()
    body = client.get("/").text
    # net worth: then 1,000 - 100 - 10,000 = -9,100; end of last month 1,000 - 250 - 8,000
    assert "−€7,250<" in body and "−€9,100" not in body
    assert "▼ -20.0%" in body  # debt 10,000 -> 8,000
    assert "▲ +50.0%" in body  # expenses 100 -> 150
    assert "Net worth growth" in body and "+20.3%" in body and "14.3 pts" in body


def test_unknown_page_is_404(client):
    assert client.get("/nope").status_code == 404


def test_static_assets_served(client):
    assert client.get("/static/vendor/htmx.min.js").status_code == 200
    assert client.get("/static/css/app.css").status_code == 200


def test_monthly_expenses_moving_average(client):
    from wealth_engine.services.history import monthly_expenses

    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily")
        session.add(bank)
        session.flush()
        for m in range(1, 13):
            session.add(Transaction(account_id=bank.id, date=date(2025, m, 5), amount=-100 * m))
        session.commit()
        out = monthly_expenses(session, date(2026, 1, 10))
    assert out["months"][0] == "2025-01" and out["months"][-1] == "2025-12"
    assert out["avg"][:11] == [None] * 11 and out["avg"][11] == 650
    assert 'id="home-charts"' in client.get("/").text


def test_balance_noted_before_opening_counts_in_history(client):
    from wealth_engine.services.history import History

    today = date.today()
    ago = year_ago(today)
    with client.app.state.session_factory() as session:
        card = Account(
            name="Card", type="credit_card", purpose="daily", opening_balance=-5000, opened_on=today
        )
        session.add(card)
        session.flush()
        session.add(Transaction(account_id=card.id, date=today, amount=-20000))
        session.add(BalanceSnapshot(account_id=card.id, date=ago, value=-25000))
        session.commit()
        history = History(session)
        assert history.position(ago).debts == -25000
        assert history.position(ago - timedelta(days=1)).debts == 0
        assert history.position(today).debts == -25000


def test_yearly_growth():
    from wealth_engine.routes.pages import yearly_growth

    values = [100] * 12 + [106, 0]
    growth = yearly_growth(values)
    assert growth[:12] == [None] * 12
    assert growth[12] == 6.0 and growth[13] == -100.0
    assert yearly_growth([0] * 13)[12] is None


def test_monthly_flows_split_income_and_expenses_per_category(client):
    from wealth_engine.models import Category
    from wealth_engine.services.history import monthly_flows, window_total

    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily")
        salary, food = Category(name="Salario"), Category(name="Comida")
        session.add_all([bank, salary, food])
        session.flush()
        for m in range(1, 13):
            session.add_all(
                [
                    Transaction(
                        account_id=bank.id,
                        date=date(2025, m, 5),
                        amount=200000,
                        category_id=salary.id,
                    ),
                    Transaction(
                        account_id=bank.id,
                        date=date(2025, m, 6),
                        amount=-50000,
                        category_id=food.id,
                    ),
                    Transaction(
                        account_id=bank.id, date=date(2025, m, 7), amount=10000, category_id=food.id
                    ),  # refund: still an expense month
                ]
            )
        session.add(Transaction(account_id=bank.id, date=date(2026, 1, 3), amount=-1))  # current
        session.commit()
        flows = monthly_flows(session, date(2026, 1, 10))
    assert flows["months"][-1] == "2025-12"
    assert flows["income"][0] == 200000 and flows["expenses"][0] == 40000
    assert flows["balance"][0] == 160000 and flows["balance_avg"][11] == 160000
    assert window_total(flows, "income", "2025-01", "2025-12") == 2400000
    body = client.get("/").text
    assert "Balance" in body and "Income" in body
    order = [
        body.index(t)
        for t in (
            "Net worth</a>",
            "Balance</a>",
            "Income</a>",
            "Expenses</a>",
            "Debt</a>",
            "Net worth growth</a>",
        )
    ]
    assert order == sorted(order)


def test_format_money_whole():
    from wealth_engine.money import format_money_whole

    assert format_money_whole(98709949) == "€987,099"
    assert format_money_whole(-18352050) == "−€183,521"
    assert format_money_whole(-40) == "€0"


def test_income_sources_groups_real_estate_and_folds_other(client):
    from wealth_engine.models import Category
    from wealth_engine.services.history import income_sources

    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily")
        rend, imo = Category(name="Rendimento"), Category(name="Imobiliário")
        session.add_all([bank, rend, imo])
        session.flush()
        cats = {
            n: Category(name=n, parent_id=p)
            for n, p in [("Ordenado", rend.id), ("Renda", imo.id), ("Outra renda", imo.id)]
        }
        cats.update({n: Category(name=n) for n in ("A", "B", "C", "D")})
        session.add_all(cats.values())
        session.flush()
        amounts = {
            "Ordenado": 500000,
            "Renda": 100000,
            "Outra renda": 50000,
            "A": 40000,
            "B": 30000,
            "C": 20000,
            "D": 10000,
        }
        for name, amount in amounts.items():
            session.add(
                Transaction(
                    account_id=bank.id,
                    date=date(2025, 3, 1),
                    amount=amount,
                    category_id=cats[name].id,
                )
            )
        session.commit()
        out = income_sources(session, date(2025, 1, 1), date(2025, 12, 31))
    assert [(x["label"], x["value"]) for x in out] == [
        ("Ordenado", 500000),
        ("Real estate", 150000),
        ("A", 40000),
        ("B", 30000),
        ("C", 20000),
        ("Other", 10000),
    ]


def test_expense_breakdown_uses_negative_months(client):
    from wealth_engine.models import Category
    from wealth_engine.services.history import income_sources

    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily")
        food, pay = Category(name="Comida"), Category(name="Salario")
        session.add_all([bank, food, pay])
        session.flush()
        session.add_all(
            [
                Transaction(
                    account_id=bank.id, date=date(2025, 3, 1), amount=-30000, category_id=food.id
                ),
                Transaction(
                    account_id=bank.id, date=date(2025, 3, 2), amount=500000, category_id=pay.id
                ),
            ]
        )
        session.commit()
        out = income_sources(session, date(2025, 1, 1), date(2025, 12, 31), expenses=True)
    assert out == [{"label": "Comida", "value": 30000}]
    with client.app.state.session_factory() as session:
        casa = Category(name="Casa")
        session.add(casa)
        session.flush()
        luz = Category(name="Luz", parent_id=casa.id)
        session.add(luz)
        session.flush()
        session.add(
            Transaction(
                account_id=bank.id, date=date(2025, 4, 1), amount=-50000, category_id=luz.id
            )
        )
        session.commit()
        out = income_sources(
            session, date(2025, 1, 1), date(2025, 12, 31), expenses=True, by_group=True
        )
    assert out[0] == {"label": "Casa", "value": 50000}


def test_freshness_thresholds(client):
    from wealth_engine.services.freshness import freshness

    today = date(2026, 12, 20)
    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily")
        ppr = Account(
            name="PPR", type="brokerage", purpose="investment", tracking_mode="balance_only"
        )
        house = Account(name="Casa", type="real_estate", purpose="investment")
        old = Account(name="Velha", type="savings", purpose="daily", opened_on=date(2026, 9, 1))
        session.add_all([bank, ppr, house, old])
        session.flush()
        session.add(Transaction(account_id=bank.id, date=date(2026, 12, 1), amount=-100))
        session.add(BalanceSnapshot(account_id=ppr.id, date=date(2026, 10, 25), value=1000))
        session.add(BalanceSnapshot(account_id=house.id, date=date(2026, 1, 10), value=1000))
        session.commit()
        rows = {r.name: r for r in freshness(session, today)}
    assert rows["Conta"].status == "green" and rows["Conta"].days == 19
    assert rows["PPR"].status == "yellow"  # 56 days
    assert "Casa" not in rows  # houses are left out
    assert rows["Velha"].status == "red"  # nothing since it was opened
    assert "Due for update" in client.get("/").text
    assert list(rows)[0] == "Velha"


def test_home_asset_mix_card(client):
    from datetime import date

    from wealth_engine.models import Account

    with client.app.state.session_factory() as session:
        session.add_all(
            [
                Account(
                    name="Conta",
                    type="current",
                    purpose="daily",
                    opening_balance=100000,
                    opened_on=date(2020, 1, 1),
                ),
                Account(
                    name="Poupança",
                    type="savings",
                    purpose="daily",
                    opening_balance=300000,
                    opened_on=date(2020, 1, 1),
                ),
                Account(
                    name="Loan",
                    type="loan",
                    purpose="daily",
                    opening_balance=-5000000,
                    opened_on=date(2020, 1, 1),
                ),
            ]
        )
        session.commit()
    page = client.get("/").text
    assert "Asset mix" in page and "by account type" in page
    # 4th card, before Expenses; debts are left out of the mix
    assert page.index("Asset mix") < page.index(">Expenses<")
    assert '"Savings"' in page and '"Current account"' in page  # slice labels
    assert "Loan / mortgage" not in page  # debts are not part of the mix


def test_freshness_shows_asset_accounts_once(client):
    """An account valued by the assets it holds only shows as its "<asset> price" row."""
    from decimal import Decimal

    from wealth_engine.models import Asset, Price, Trade
    from wealth_engine.services.freshness import freshness

    with client.app.state.session_factory() as session:
        gold_acc = Account(name="Gold account", type="metals", purpose="investment")
        session.add(gold_acc)
        session.flush()
        gold = Asset(name="Gold", kind="gold", unit="g")
        session.add(gold)
        session.flush()
        buy = Trade(
            account_id=gold_acc.id,
            asset_id=gold.id,
            side="buy",
            total_cents=100000,
            fee_cents=0,
            date=date(2026, 10, 1),
        )
        buy.quantity = Decimal("10")
        session.add(buy)
        session.add(Price(asset_id=gold.id, date=date(2026, 12, 15), price_text="110"))
        session.commit()
        names = [r.name for r in freshness(session, date(2026, 12, 20))]
    assert "Gold account" not in names
    assert sum("Gold" in n for n in names) == 1


def test_freshness_leaves_out_inactive_accounts(client):
    from wealth_engine.services.freshness import freshness

    with client.app.state.session_factory() as session:
        session.add(Account(name="Old bank", type="current", purpose="daily", inactive=True))
        session.commit()
        aid = session.query(Account.id).filter_by(name="Old bank").scalar()
        assert "Old bank" not in [r.name for r in freshness(session, date(2026, 12, 20))]
    page = client.get(f"/accounts/{aid}/edit").text
    assert 'name="inactive"' in page and "checked" in page


def test_freshness_uses_checked_on(client):
    from wealth_engine.services.freshness import freshness

    with client.app.state.session_factory() as session:
        card = Account(name="Card", type="cash", purpose="daily")
        session.add(card)
        session.flush()
        session.add(Transaction(account_id=card.id, date=date(2026, 10, 1), amount=-100))
        session.commit()
        cid = card.id
        assert {r.name: r for r in freshness(session, date(2026, 12, 20))}["Card"].days == 80
    client.post(f"/accounts/{cid}/checked")
    with client.app.state.session_factory() as session:
        assert session.get(Account, cid).checked_on == date.today()
        row = {r.name: r for r in freshness(session, date.today())}["Card"]
        assert row.days == 0 and row.status == "green"
    assert "checked_on" in client.get(f"/accounts/{cid}/edit").text
