from datetime import date

from sqlalchemy import select

from wealth_engine.models import Account, Category, Lease, LeasePayment, Transaction
from wealth_engine.services import rents
from wealth_engine.services.suggest import Suggester


def _setup(client):
    with client.app.state.session_factory() as session:
        conta = Account(name="Conta", type="current", purpose="daily", opening_balance=0)
        house = Account(name="Avenal", type="real_estate", purpose="investment", opening_balance=0)
        renda = Category(name="Renda", parent=Category(name="Imobiliario"))
        session.add_all([conta, house, renda])
        session.flush()
        lines = [
            (date(2026, 3, 24), 210000, ""),  # deposit + May + June at signing
            (date(2026, 5, 31), 35000, "TRF DE JOAO SILVA"),  # July, 50% off
            (date(2026, 6, 29), 70000, "TRF DE JOAO SILVA"),  # August
            (date(2026, 7, 1), 57000, "TRF DE OUTRO INQUILINO"),  # someone else's rent
            # September not paid
            (date(2026, 9, 1), 70000, "TRF DE JOAO SILVA"),  # October... pays September
        ]
        for day, amount, text in lines:
            session.add(
                Transaction(
                    account_id=conta.id,
                    date=day,
                    amount=amount,
                    category_id=renda.id,
                    property_id=house.id,
                    description=text or None,
                )
            )
        session.commit()
        return conta.id, house.id, renda.id


def _new_lease(client, house_id, **extra):
    data = {
        "property_id": house_id,
        "tenant": "Joao",
        "start": "2026-05-01",
        "first_payment": "2026-03-24",
        "rent": "700",
        "deposit_amount": "700",
        "due_day": "1",
        "grace_days": "5",
        "paid_ahead": "1",
        "payer_words": "joao silva",
    } | extra
    r = client.post("/rents", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def test_deposit_split_and_months(client):
    conta_id, house_id, renda_id = _setup(client)
    lease_id = _new_lease(client, house_id)
    with client.app.state.session_factory() as session:
        txs = session.scalars(select(Transaction).where(Transaction.account_id == conta_id)).all()
        assert sum(t.amount for t in txs) == 210000 + 35000 + 70000 + 57000 + 70000  # unchanged
        deposit = [t for t in txs if (t.transfer_id or "").startswith(rents.PREFIX)]
        assert len(deposit) == 1 and deposit[0].amount == 70000
        assert deposit[0].category.name == "Caução"
        bank = next(t for t in txs if t.date == date(2026, 3, 24) and not t.transfer_id)
        assert bank.amount == 140000  # the rent share stays on the bank line
        lease = session.get(Lease, lease_id)
        st = rents.status(session, lease, today=date(2026, 9, 20))
        by_month = {m.month: m for m in st.months}
        assert by_month["2026-05"].state == rents.PAID and by_month["2026-06"].state == rents.PAID
        assert by_month["2026-07"].state == rents.PAID and by_month["2026-07"].difference == -35000
        assert by_month["2026-08"].state == rents.PAID
        assert by_month["2026-09"].state == rents.PAID  # the 1 Sep transfer pays the oldest
        assert by_month["2026-10"].state == rents.LATE and by_month["2026-10"].days_late == 19
        assert st.deposit.state == "held" and st.deposit.received == 70000
        # the other tenant's line is not this contract's
        assert all(t.amount != 57000 for t in st.unmatched)


def test_reimport_still_sees_the_split_bank_line(client):
    from wealth_engine.services.imports import _transaction_matcher

    conta_id, house_id, _ = _setup(client)
    _new_lease(client, house_id)

    class Row:
        date = date(2026, 3, 24)
        amount = 210000

    with client.app.state.session_factory() as session:
        pool = _transaction_matcher(session, conta_id, [Row()])
        assert len(pool[(date(2026, 3, 24), 210000)]) == 1


def test_unlink_not_owed_and_pages(client):
    conta_id, house_id, _ = _setup(client)
    lease_id = _new_lease(client, house_id)
    with client.app.state.session_factory() as session:
        july = session.scalar(select(LeasePayment).where(LeasePayment.slot == "2026-07"))
        july_id = july.id
    client.post(f"/rents/{lease_id}/unlink/{july_id}")
    with client.app.state.session_factory() as session:
        lease = session.get(Lease, lease_id)
        st = rents.status(session, lease, today=date(2026, 9, 20))
        assert {m.month: m.state for m in st.months}["2026-07"] == rents.PAID  # next line moved up
        assert len(st.skipped) == 1
    client.post(
        f"/rents/{lease_id}/month", data={"month": "2026-10", "not_owed": "1", "note": "obras"}
    )
    page = client.get(f"/rents/{lease_id}").text
    assert "not owed" in page and "obras" in page
    assert "Avenal" in client.get("/rents").text
    assert "Rents" in client.get("/").text  # the Home card
    assert "Joao" in client.get(f"/accounts/{house_id}").text  # house page box


def test_import_suggests_the_contract(client):
    conta_id, house_id, renda_id = _setup(client)
    _new_lease(client, house_id)
    with client.app.state.session_factory() as session:
        s = Suggester(session).suggest("TRF IMEDIATA SEPA+ DE JOAO SILVA")
        assert (s.category_id, s.property_id, s.source) == (renda_id, house_id, "contract")


def test_kept_deposit_becomes_rent_on_the_end_date(client):
    conta_id, house_id, renda_id = _setup(client)
    lease_id = _new_lease(client, house_id, end="2026-08-31")
    client.post(f"/rents/{lease_id}/deposit", data={"kept": "200", "deposit_note": "porta"})
    with client.app.state.session_factory() as session:
        lines = session.scalars(
            select(Transaction).where(Transaction.date == date(2026, 8, 31))
        ).all()
        assert sorted(t.amount for t in lines) == [-20000, 20000]
        assert sum(t.amount for t in lines) == 0
        lease = session.get(Lease, lease_id)
        st = rents.status(session, lease, today=date(2026, 9, 20))
        assert st.deposit.to_return == 50000
    client.post(f"/rents/{lease_id}/delete")
    with client.app.state.session_factory() as session:
        assert session.scalar(select(Lease)) is None
        txs = session.scalars(select(Transaction).where(Transaction.account_id == conta_id)).all()
        assert not any((t.transfer_id or "").startswith(rents.PREFIX) for t in txs)
        assert sum(t.amount for t in txs) == 210000 + 35000 + 70000 + 57000 + 70000


def test_a_second_contract_without_words_leaves_the_others_lines(client):
    conta_id, house_id, _ = _setup(client)
    _new_lease(client, house_id)
    garage = _new_lease(
        client,
        house_id,
        tenant="Garagem",
        rent="36",
        deposit_amount="",
        payer_words="",
        first_payment="",
        start="2026-05-01",
    )
    with client.app.state.session_factory() as session:
        links = session.scalars(select(LeasePayment).where(LeasePayment.lease_id == garage)).all()
        texts = {link.transaction.description for link in links}
        assert not any("JOAO SILVA" in (t or "") for t in texts)


def test_months_paid_without_a_bank_line(client):
    conta_id, house_id, _ = _setup(client)
    garage = _new_lease(
        client,
        house_id,
        tenant="Garagem",
        rent="36",
        deposit_amount="",
        payer_words="filipa",
        first_payment="",
        start="2026-01-01",
    )
    client.post(f"/rents/{garage}/paid-until", data={"month": "2026-12", "note": "dinheiro"})
    with client.app.state.session_factory() as session:
        st = rents.status(session, session.get(Lease, garage), today=date(2026, 12, 21))
        by_month = {m.month: m for m in st.months}
        assert all(by_month[f"2026-{n:02d}"].state == rents.PAID for n in range(1, 13))
        assert by_month["2026-03"].by_hand and by_month["2026-03"].difference == 0
        assert by_month["2027-01"].state != rents.PAID
    client.post(f"/rents/{garage}/month", data={"month": "2026-12"})  # undo one
    with client.app.state.session_factory() as session:
        st = rents.status(session, session.get(Lease, garage), today=date(2026, 12, 21))
        assert {m.month: m.state for m in st.months}["2026-12"] == rents.LATE


def test_cash_lines_go_by_their_notes(client):
    conta_id, house_id, renda_id = _setup(client)
    _new_lease(client, house_id)
    garage = _new_lease(
        client,
        house_id,
        tenant="Garagem",
        rent="36",
        deposit_amount="",
        payer_words="filipa",
        first_payment="",
        start="2026-09-01",
    )
    for month in ("09", "10"):
        client.post(
            "/transactions/new",
            data={
                "account_id": conta_id,
                "date": f"2026-{month}-01",
                "amount": "36",
                "category_id": renda_id,
                "property_id": house_id,
                "notes": "Garagem Filipa (dinheiro)",
            },
        )
    with client.app.state.session_factory() as session:
        links = session.scalars(select(LeasePayment).where(LeasePayment.lease_id == garage)).all()
        assert sorted(p.slot for p in links) == ["2026-09", "2026-10"]
