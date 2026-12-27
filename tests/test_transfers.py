from datetime import date

from sqlalchemy import select

from wealth_engine.models import Account, Category, Transaction


def _setup(client):
    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily", opening_balance=0)
        cash = Account(name="Cash", type="cash", purpose="daily", opening_balance=0)
        card = Account(name="Card", type="credit_card", purpose="daily", opening_balance=0)
        food = Category(name="Food")
        session.add_all([bank, cash, card, food])
        session.flush()
        withdrawal = Transaction(
            account_id=bank.id,
            date=date(2026, 12, 1),
            amount=-20000,
            description="LEVANTAMENTO",
            source="import",
            category_id=food.id,
        )
        payment = Transaction(
            account_id=bank.id,
            date=date(2026, 12, 3),
            amount=-50000,
            description="COFIDIS",
            source="import",
        )
        card_side = Transaction(
            account_id=card.id,
            date=date(2026, 12, 5),
            amount=50000,
            description="Pagamento Cofidis",
            source="import",
        )
        session.add_all([withdrawal, payment, card_side])
        session.commit()
        return bank.id, cash.id, card.id, food.id, withdrawal.id, payment.id, card_side.id


def _txs(client, account_id):
    with client.app.state.session_factory() as session:
        return session.scalars(
            select(Transaction).where(Transaction.account_id == account_id)
        ).all()


def test_new_cash_transaction(client):
    bank, cash, card, food, *_ = _setup(client)
    page = client.get("/transactions")
    assert "+ New transaction" in page.text
    assert client.get(f"/transactions/new?account={cash}").status_code == 200
    r = client.post(
        "/transactions/new",
        data={
            "account_id": cash,
            "date": "2026-12-02",
            "amount": "-12,50",
            "notes": "Café",
            "category_id": food,
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    (tx,) = _txs(client, cash)
    assert (tx.amount, tx.notes, tx.category_id, tx.source) == (-1250, "Café", food, "manual")
    bad = client.post("/transactions/new", data={"account_id": cash, "date": "", "amount": "x"})
    assert bad.status_code == 422 and "Type a date and an amount" in bad.text


def test_transfer_creates_other_side_and_unlink_removes_it(client):
    bank, cash, card, food, withdrawal, *_ = _setup(client)
    r = client.post(
        f"/transactions/{withdrawal}", data={"notes": "ATM", "transfer_account_id": cash}
    )
    assert "Added €200.00 to Cash" in r.text and "⇄ to Cash" in r.text
    (side,) = _txs(client, cash)
    assert side.amount == 20000 and side.source == "transfer"
    with client.app.state.session_factory() as session:
        w = session.get(Transaction, withdrawal)
        assert w.transfer_id == side.transfer_id and w.category_id is None
    # left out of Spending
    assert "−€200.00" not in client.get(f"/spending?account={bank}").text
    # unlink: the side the app added goes away
    r = client.post(f"/transactions/{withdrawal}", data={"notes": "ATM", "transfer_account_id": ""})
    assert "No longer a transfer" in r.text
    assert _txs(client, cash) == []


def test_transfer_links_existing_side_instead_of_duplicating(client):
    bank, cash, card, food, _w, payment, card_side = _setup(client)
    r = client.post(f"/transactions/{payment}", data={"notes": "", "transfer_account_id": card})
    assert "Linked to the matching line in Card (05 Dec)" in r.text
    txs = _txs(client, card)
    assert len(txs) == 1 and txs[0].id == card_side and txs[0].transfer_id
    # unlinking keeps the imported line
    client.post(f"/transactions/{payment}", data={"notes": "", "transfer_account_id": ""})
    assert len(_txs(client, card)) == 1


def test_new_transfer_and_delete_manual(client):
    bank, cash, *_ = _setup(client)
    client.post(
        "/transactions/new",
        data={
            "account_id": bank,
            "date": "2026-12-10",
            "amount": "-50",
            "transfer_account_id": cash,
        },
    )
    (cash_side,) = _txs(client, cash)
    assert cash_side.amount == 5000
    with client.app.state.session_factory() as session:
        manual = session.scalar(select(Transaction).where(Transaction.amount == -5000))
        manual_id = manual.id
    assert client.post(f"/transactions/{manual_id}/delete").status_code == 200
    assert _txs(client, cash) == []  # its other side goes too
    imported = _txs(client, bank)[0].id
    assert (
        client.post(f"/transactions/{imported}/delete").status_code == 200
    )  # imported lines can go too


def test_archived_account_hidden_from_filter(client):
    with client.app.state.session_factory() as session:
        old = Account(name="Old Bank", type="current", purpose="daily", opening_balance=0)
        old.archived = True
        session.add(old)
        session.commit()
        old_id = old.id
    assert "Old Bank" not in client.get("/transactions").text
    assert "Old Bank" in client.get(f"/transactions?account={old_id}").text
