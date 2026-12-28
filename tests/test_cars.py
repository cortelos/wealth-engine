from datetime import date

from sqlalchemy import select

from wealth_engine.models import (
    Account,
    Car,
    CarCost,
    CarOdometer,
    CarValue,
    Category,
    StagedRow,
    Transaction,
)
from wealth_engine.services import cars


def _setup(session):
    bank = Account(name="Conta", type="current", purpose="daily", opening_balance=5000000)
    transp = Category(name="Transportes")
    session.add_all([bank, transp])
    session.flush()
    seguro = Category(name="Seguro", parent_id=transp.id)
    fuel = Category(name="Combustivel", parent_id=transp.id, role="car_energy")
    buy = Category(name="Compra de carro", parent_id=transp.id, role="investment")
    session.add_all([seguro, fuel, buy])
    session.flush()
    car = Car(
        name="208",
        keywords="Peugeot, 208",
        bought_on=date(2020, 1, 15),
        purchase_price=906500,
    )
    session.add(car)
    session.flush()
    purchase = Transaction(
        account_id=bank.id, date=date(2020, 1, 15), amount=-906500, category_id=buy.id
    )
    session.add(purchase)
    session.flush()
    car.purchase_tx_id = purchase.id
    session.add_all(
        [
            Transaction(
                account_id=bank.id,
                date=date(2025, 1, 7),
                amount=-29705,
                category_id=seguro.id,
                notes="Peugeot",
                car_id=car.id,
            ),
            Transaction(
                account_id=bank.id,
                date=date(2025, 3, 1),
                amount=-6000,
                category_id=fuel.id,
                notes="Peugeot",
                car_id=car.id,
            ),
            Transaction(
                account_id=bank.id, date=date(2025, 4, 1), amount=-5000, notes="Peugeot gasoleo"
            ),
            CarCost(car_id=car.id, date=date(2021, 1, 15), amount=22642, category_id=seguro.id),
            CarValue(car_id=car.id, date=date(2026, 1, 1), value=500000),
            CarOdometer(car_id=car.id, date=date(2020, 1, 20), km=64050),
            CarOdometer(car_id=car.id, date=date(2026, 4, 5), km=105730),
        ]
    )
    session.commit()
    return car


def test_real_cost_with_and_without_energy(client):
    with client.app.state.session_factory() as session:
        car = _setup(session)
        car = next(c for c in cars.load_cars(session) if c.id == car.id)
        s = cars.summary(session, car, today=date(2026, 4, 5))
        assert s.running == 29705 + 6000 + 22642  # purchase line left out
        assert s.energy == 6000
        assert s.real_cost() == 906500 - 500000 + s.running
        assert s.real_cost(False) == s.real_cost() - 6000
        assert s.km_driven == 41680
        assert abs(s.per_km() - s.real_cost() / 41680) < 1e-9
        years, rows = s.by_type()
        assert years[0] == 2025 and rows[-1]["energy"]
        matches = cars.untagged_matches(session, car)
        assert [t.notes for t in matches] == ["Peugeot gasoleo"]


def test_car_pages_and_tagging(client):
    with client.app.state.session_factory() as session:
        car = _setup(session)
        cid = car.id
        tx = session.scalar(select(Transaction).where(Transaction.notes == "Peugeot gasoleo"))
    assert "208" in client.get("/cars").text
    body = client.get(f"/cars/{cid}").text
    assert "Peugeot gasoleo" in body and "Real cost" in body
    client.post(f"/cars/{cid}/tag", data={"tx": str(tx.id)})
    client.post(f"/cars/{cid}/odometer", data={"date": "2026-04-05", "km": "106.000"})
    with client.app.state.session_factory() as session:
        assert session.get(Transaction, tx.id).car_id == cid
        odo = session.scalars(select(CarOdometer).where(CarOdometer.car_id == cid)).all()
        assert len(odo) == 2 and max(o.km for o in odo) == 106000  # same day updated


def test_car_purchase_is_not_an_expense(client):
    from wealth_engine.services.history import monthly_flows

    with client.app.state.session_factory() as session:
        _setup(session)
        flows = monthly_flows(session, date(2020, 3, 1))
    months = dict(zip(flows["months"], flows["expenses"], strict=True))
    assert months.get("2020-01", 0) == 0


def test_import_suggests_car_and_approve_keeps_it(client):
    from test_imports import _setup as import_setup
    from test_imports import _upload, novobanco_file

    conta_id, *_ = import_setup(client)
    with client.app.state.session_factory() as session:
        car = Car(name="Hatch", keywords="Hatch", bought_on=date(2026, 1, 1))
        session.add(car)
        session.commit()
        car_id = car.id
    rows = [
        ("2026-12-01", "COMPRA GALP HATCH", "-40.00", None),
        ("2026-12-02", "COMPRA CAFE", "-5.00", None),
        ("2025-12-02", "HATCH BEFORE BUYING", "-7.00", None),
    ]
    url = _upload(client, novobanco_file(rows), conta_id).headers["location"].split("?")[0]
    with client.app.state.session_factory() as session:
        staged = {r.description: r for r in session.scalars(select(StagedRow))}
        assert staged["COMPRA GALP HATCH"].car_id == car_id
        assert staged["COMPRA CAFE"].car_id is None
        assert staged["HATCH BEFORE BUYING"].car_id is None
        cafe = staged["COMPRA CAFE"].id
    assert "🚗 Hatch" in client.get(url).text
    client.post(f"/imports/rows/{cafe}", data={"car_id": str(car_id)})
    client.post(
        url + "/bulk",
        data={
            "action": "approve",
            "status": "pending",
            "row_ids": list(map(str, [r.id for r in staged.values()])),
        },
    )
    with client.app.state.session_factory() as session:
        tagged = session.scalars(
            select(Transaction.description).where(Transaction.car_id == car_id)
        ).all()
    assert sorted(tagged) == ["COMPRA CAFE", "COMPRA GALP HATCH"]


def test_new_transaction_with_car(client):
    with client.app.state.session_factory() as session:
        bank = Account(name="Cash", type="cash", purpose="daily", opening_balance=0)
        car = Car(name="Hatch", keywords="Hatch")
        session.add_all([bank, car])
        session.commit()
        ids = bank.id, car.id
    assert "Hatch" in client.get("/transactions/new").text
    client.post(
        "/transactions/new",
        data={
            "account_id": str(ids[0]),
            "date": "2026-12-20",
            "amount": "-12,50",
            "car_id": str(ids[1]),
        },
    )
    with client.app.state.session_factory() as session:
        assert session.scalar(select(Transaction.car_id)) == ids[1]


def test_car_trend_charts(client):
    with client.app.state.session_factory() as session:
        car = _setup(session)
        maint = Category(name="Manutencao Carros", parent_id=car.costs[0].category.parent_id)
        session.add(maint)
        session.flush()
        session.add(
            CarCost(car_id=car.id, date=date(2025, 2, 10), amount=12000, category_id=maint.id)
        )
        session.commit()
        session.expire_all()
        car = next(c for c in cars.load_cars(session) if c.id == car.id)
        s = cars.summary(session, car, today=date(2026, 4, 20))
        c = cars.charts(s)
        assert c["months"][0] == "2020-01" and c["months"][-1] == "2026-03"  # up to last month
        i = c["months"].index("2025-03")
        # 12 months Apr 2024..Mar 2025: seguro 297,05 + maintenance 120 + fuel 60
        assert c["with"][i] == round((29705 + 12000 + 6000) / 12)
        assert c["without"][i] == round((29705 + 12000) / 12)
        assert c["maint"][c["months"].index("2025-02")] == 12000 and sum(c["maint"]) == 12000
        assert c["maint_avg"][i] == 1000
        # straight-line odometer: 41.680 km over ~6,2 years ≈ 6.700 km a year
        assert 6500 < c["km_year"][i] < 6900
        assert c["km_month"][c["months"].index("2025-03")] in range(500, 620)
        assert c["pie"]["from"] == "2025-04" and c["pie"]["values"] == []  # nothing that year
        # 9.065 € → 5.000 € on 1 Jan 2026: about 57 € a month lost on top of the costs
        assert 5000 < c["with_amort"][i] - c["with"][i] < 5800
        assert c["km_year"][0] is None  # only 11 days of readings by 31 Jan 2020
    body = client.get(f"/cars/{car.id}").text
    assert "car-trends" in body
