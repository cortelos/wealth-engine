from datetime import date

from wealth_engine.models import Account, Category, Transaction


def _setup(client):
    with client.app.state.session_factory() as session:
        conta = Account(name="Conta", type="current", purpose="daily", opening_balance=0)
        broker = Account(name="Broker", type="brokerage", purpose="investment", opening_balance=0)
        house = Account(name="Flat", type="real_estate", purpose="investment", opening_balance=0)
        casa = Category(name="Casa")
        rend = Category(name="Rendimento")
        session.add_all([conta, broker, house, casa, rend])
        session.flush()
        food = Category(name="Supermercado", parent_id=casa.id)
        rent = Category(name="Renda", parent_id=rend.id)
        session.add_all([food, rent])
        session.flush()
        rows = [
            (conta, "2026-03-01", -5000, food, None),
            (conta, "2026-04-01", -2500, food, None),
            (conta, "2026-04-02", 70000, rent, house),
            (conta, "2025-04-02", -999, food, None),  # other year
            (conta, "2026-05-01", -1234, None, None),  # no category
            (broker, "2026-05-01", -100000, None, None),  # not an everyday account
        ]
        for acc, day, amount, cat, prop in rows:
            session.add(
                Transaction(
                    account_id=acc.id,
                    date=date.fromisoformat(day),
                    amount=amount,
                    category_id=cat.id if cat else None,
                    property_id=prop.id if prop else None,
                )
            )
        session.add(  # a transfer is not spending
            Transaction(account_id=conta.id, date=date(2026, 6, 1), amount=-50000, transfer_id="t1")
        )
        session.commit()
        return conta.id, house.id, casa.id, food.id


class _FixedDate(date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 19)


def test_spending_last_365_days_and_filters(client, monkeypatch):
    import wealth_engine.routes.spending as spending_route

    monkeypatch.setattr(spending_route, "date", _FixedDate)
    conta_id, house_id, casa_id, food_id = _setup(client)
    # default: everyday accounts (Conta), last 365 days (2025-04 row is older)
    page = client.get("/spending").text
    assert "€700" in page  # income
    assert "−€87" in page  # expenses: 50 + 25 + 12.34, rounded
    assert "€613" in page  # balance
    assert "No category" in page and "Supermercado" in page
    assert 'name="year"' not in page and 'name="month"' not in page

    # a category group
    page = client.get(f"/spending?group={casa_id}").text
    assert "−€75" in page and "Rendimento" not in page.split("<tbody>")[-1]

    # houses: only rows linked to the flat (kept server-side)
    page = client.get(f"/spending?property={house_id}").text
    assert "€700" in page

    # group rows link into Transactions; sub-categories open the chart popup
    page = client.get(f"/spending?account={conta_id}").text
    assert f"/transactions?account={conta_id}&amp;group={casa_id}" in page
    data = client.get(f"/spending/category/{food_id}?account={conta_id}").json()
    assert data["transactions"] == f"/transactions?category={food_id}&account={conta_id}"


def test_spending_page_renders_without_data(client):
    r = client.get("/spending")
    assert r.status_code == 200 and "Spending" in r.text


def test_refunds_net_within_a_category(client, monkeypatch):
    import wealth_engine.routes.spending as spending_route

    monkeypatch.setattr(spending_route, "date", _FixedDate)
    conta_id, house_id, casa_id, food_id = _setup(client)
    with client.app.state.session_factory() as session:
        session.add(  # a refund from the supermarket
            Transaction(
                account_id=conta_id, date=date(2026, 4, 5), amount=1000, category_id=food_id
            )
        )
        session.commit()
    page = client.get("/spending?applied=1").text
    assert "€700" in page  # income unchanged: the refund is not income
    assert "−€65" in page  # supermarket 50 + 25 − 10 = 65
    assert ">€10<" not in page  # the refund is not listed as income


def test_rolling_twelve_months(client, monkeypatch):
    import wealth_engine.routes.spending as spending_route

    monkeypatch.setattr(spending_route, "date", _FixedDate)
    from wealth_engine.services.spending import SpendingFilters, rolling_twelve_months

    conta_id, *_ = _setup(client)
    with client.app.state.session_factory() as session:
        series = rolling_twelve_months(session, SpendingFilters(accounts=[conta_id]))
    months = [p["month"] for p in series]
    assert months[0] == "2025-04" and months[-1] == "2026-05"  # gaps filled, transfer left out
    apr26 = next(p for p in series if p["month"] == "2026-04")
    assert apr26["full_year"] is True
    # window May 2025..Apr 2026: rent 700, food 50 + 25 (the 2025-04 9.99 drops out)
    assert apr26["roll_income"] == 70000 and apr26["roll_expenses"] == -7500
    assert apr26["roll_net"] == 62500
    page = client.get(f"/spending?account={conta_id}&applied=1").text
    assert "trend-chart" in page and "Dec 2025 to Nov 2026" in page
    # expenses vs a year earlier: 87.34 now (50 + 25 + 12.34) vs 9.99 (Apr 2025)
    assert "▲ +774.3%" in page and "no data a year earlier" in page  # income had none


def test_income_and_expense_pies():
    from wealth_engine.services.spending import Line, Summary, expense_slices, income_slices

    groups = [
        Line(
            1,
            "Rendimento",
            children=[
                Line(2, "Ordenado Andre", income=500000),
                Line(3, "Ordenado Natalina", income=200000),
                Line(4, "Vinted", income=1000),
            ],
        ),
        Line(
            5,
            "Imobiliario",
            children=[
                Line(6, "Renda", income=120000),
                Line(7, "Condominio", expenses=-30000),
            ],
        ),
        Line(8, "Herenças", children=[Line(9, "Sogros", income=40000)]),
    ]
    for i in range(10):
        groups.append(
            Line(100 + i, f"G{i}", children=[Line(200 + i, "x", expenses=-(i + 1) * 100)])
        )
    for g in groups:
        g.income = sum(c.income for c in g.children)
        g.expenses = sum(c.expenses for c in g.children)
    summary = Summary(income=0, expenses=0, count=0, groups=groups)

    inc = {s["label"]: s["value"] for s in income_slices(summary)}
    assert inc == {
        "Ordenado Andre": 500000,
        "Ordenado Natalina": 200000,
        "Imobiliario": 120000,
        "Herenças": 40000,
        "Others": 1000,
    }
    exp = expense_slices(summary)
    assert all(e["label"] not in ("Herenças", "Rendimento") for e in exp)
    assert exp[0] == {"label": "Imobiliario", "value": 30000}
    assert len(exp) == 8 and exp[-1]["label"] == "Others"


def test_category_popup_series(client, monkeypatch):
    import wealth_engine.routes.spending as spending_route

    monkeypatch.setattr(spending_route, "date", _FixedDate)
    _conta_id, _house_id, _casa_id, food_id = _setup(client)
    data = client.get(f"/spending/category/{food_id}").json()
    assert data["kind"] == "expense"
    assert data["name"] == "Casa › Supermercado"
    pts = data["points"]
    assert pts[0]["month"] == "2025-04" and pts[-1]["month"] == "2026-11"  # completed months
    by_month = {p["month"]: p for p in pts}
    assert by_month["2026-03"]["value"] == 5000 and by_month["2026-02"]["value"] == 0
    # trailing 12 months to 2026-04 (2025-05..2026-04): 50 + 25 over 12 months
    assert by_month["2026-04"]["avg"] == 625 and by_month["2026-04"]["full"]
    assert not by_month["2026-02"]["full"] and by_month["2026-03"]["full"]
    assert f"category={food_id}" in data["transactions"]
    assert client.get("/spending/category/9999").status_code == 404
    page = client.get("/spending").text
    assert f'data-category="{food_id}"' in page and 'id="cat-dialog"' in page


def test_group_popup_series_sums_sub_categories(client, monkeypatch):
    import wealth_engine.routes.spending as spending_route

    monkeypatch.setattr(spending_route, "date", _FixedDate)
    _conta_id, _house_id, casa_id, _food_id = _setup(client)
    data = client.get(f"/spending/category/{casa_id}").json()
    assert data["name"] == "Casa" and data["kind"] == "expense"
    assert {p["month"]: p["value"] for p in data["points"]}["2026-04"] == 2500
    assert f"group={casa_id}" in data["transactions"]


def test_by_category_table_has_monthly_average_and_change(client, monkeypatch):
    import wealth_engine.routes.spending as spending_route

    monkeypatch.setattr(spending_route, "date", _FixedDate)
    _setup(client)
    page = client.get("/spending").text
    assert "Average<br>a month" in page and "vs year<br>before" in page
    assert "−€6" in page  # food: €75 over 12 months = 6.25, rounded
    assert "▲ +651%" in page  # food: €75 spent vs €9.99 the year before
    assert '<span class="muted small">new</span>' in page  # rent had nothing the year before
    assert "Dec<br>" not in page


def test_spending_all_but_some_categories(client, monkeypatch):
    import wealth_engine.routes.spending as spending_route

    monkeypatch.setattr(spending_route, "date", _FixedDate)
    conta_id, house_id, casa_id, food_id = _setup(client)
    # all but Supermercado: rent and the uncategorised line stay
    page = client.get(f"/spending?not={food_id}&account={conta_id}").text
    assert "€700" in page and "−€12" in page
    assert "Sub-category: Rendimento › Renda" in page  # one of two left ticked
    # all but the Casa group
    page = client.get(f"/spending?not_group={casa_id}&account={conta_id}").text
    assert "−€12" in page and "Supermercado" not in page.split("<tbody>")[-1]
