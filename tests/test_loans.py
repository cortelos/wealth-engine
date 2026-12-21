from datetime import date

from sqlalchemy import select

from wealth_engine.models import (
    Account,
    BalanceSnapshot,
    Category,
    PropertyDetails,
    Transaction,
)
from wealth_engine.services import loans
from wealth_engine.services.imports import _transaction_matcher


def _setup(session, with_value=True):
    conta = Account(name="Conta", type="current", purpose="daily", opening_balance=100000)
    loan = Account(
        name="Loan Flat", type="loan", purpose="daily", opening_balance=-1000000, loan_ref="0233"
    )
    flat = Account(name="Flat", type="real_estate", purpose="investment", opening_balance=0)
    imob = Category(name="Imobiliário")
    session.add_all([conta, loan, flat, imob])
    session.flush()
    session.add(PropertyDetails(account_id=flat.id, mortgage_account_id=loan.id))
    prest = Category(name="Prestação", parent_id=imob.id)
    session.add(prest)
    session.flush()
    session.add_all(
        [
            BalanceSnapshot(account_id=loan.id, date=date(2026, 10, 2), value=-1000000),
            BalanceSnapshot(account_id=loan.id, date=date(2026, 11, 2), value=-990000),
        ]
    )
    if with_value:
        session.add(BalanceSnapshot(account_id=loan.id, date=date(2026, 12, 2), value=-980000))
    lines = [
        # matched by the contract number in the bank text
        Transaction(
            account_id=conta.id,
            date=date(2026, 12, 2),
            amount=-30000,
            category_id=prest.id,
            description="PAGAMENTO PRESTACAO PROCESSO 0233",
            source="import",
            import_ref="x1",
        ),
        # matched through the house's mortgage
        Transaction(
            account_id=conta.id,
            date=date(2026, 11, 2),
            amount=-30000,
            category_id=prest.id,
            property_id=flat.id,
        ),
    ]
    session.add_all(lines)
    session.commit()
    return conta, loan, flat, lines


def test_preview_changes_nothing_then_split(client):
    with client.app.state.session_factory() as session:
        conta, loan, flat, lines = _setup(session)
        ids = (conta.id, loan.id)
    page = client.get("/loans/split").text
    assert "Split 2 installments" in page and "Loan Flat" in page
    with client.app.state.session_factory() as session:
        assert (
            session.scalar(select(Transaction).where(Transaction.transfer_id.is_not(None))) is None
        )
    r = client.post("/loans/split", follow_redirects=False)
    assert r.status_code == 303
    with client.app.state.session_factory() as session:
        conta_lines = session.scalars(
            select(Transaction).where(Transaction.account_id == ids[0]).order_by(Transaction.id)
        ).all()
        # each installment: interest 200 € on the bank line + a capital line of 100 €
        assert sorted(t.amount for t in conta_lines) == [-20000, -20000, -10000, -10000]
        assert sum(t.amount for t in conta_lines) == -60000  # the bank balance is unchanged
        interest = [t for t in conta_lines if t.transfer_id is None]
        assert {t.category.name for t in interest} == {"Juros crédito"}
        loan_lines = session.scalars(select(Transaction).where(Transaction.account_id == ids[1]))
        assert sorted(t.amount for t in loan_lines) == [10000, 10000]
        loan = session.get(Account, ids[1])
        from wealth_engine.services.accounts import balance_for

        assert balance_for(session, loan).balance == -980000  # still the statement value
        assert loans.refresh(session) == 0  # nothing to do twice
        assert {p.state for p in loans.payments(session)} == {loans.DONE}
    page = client.get(f"/accounts/{ids[1]}").text
    assert "200,00" in page or "€200.00" in page


def test_installment_waits_for_the_loan_value(client):
    with client.app.state.session_factory() as session:
        conta, loan, flat, lines = _setup(session, with_value=False)
        loans.switch_on(session)
        session.commit()
        states = {p.tx.date: p.state for p in loans.payments(session)}
        loan_id = loan.id
    assert states == {date(2026, 12, 2): loans.WAITING, date(2026, 11, 2): loans.NEW}
    # entering December's value splits the waiting installment straight away
    client.post(f"/accounts/{loan_id}/balances", data={"date": "2026-12-02", "value": "9800"})
    with client.app.state.session_factory() as session:
        assert {p.state for p in loans.payments(session)} == {loans.DONE}
    # correcting it recalculates that month
    client.post(f"/accounts/{loan_id}/balances", data={"date": "2026-12-02", "value": "9850"})
    with client.app.state.session_factory() as session:
        dec = next(p for p in loans.payments(session) if p.tx.date == date(2026, 12, 2))
        assert dec.state == loans.DONE and dec.capital == 5000
        assert dec.tx.amount == -25000 and dec.bank_capital.amount == -5000


def test_split_line_still_matches_the_bank_line_on_reimport(client):
    with client.app.state.session_factory() as session:
        conta, loan, flat, lines = _setup(session)
        loans.switch_on(session)
        loans.refresh(session)
        session.commit()

        class Row:
            date = date(2026, 12, 2)
            amount = -30000

        pool = _transaction_matcher(session, conta.id, [Row])
        assert [t.id for t in pool[(Row.date, -30000)]] == [lines[0].id]


def test_old_lines_without_text_or_house_follow_their_group(client):
    with client.app.state.session_factory() as session:
        conta, loan, flat, lines = _setup(session)
        prest = session.scalar(select(Category).where(Category.name == "Prestação"))
        old = Transaction(
            account_id=conta.id, date=date(2026, 11, 3), amount=-1, category_id=prest.id
        )
        session.add(old)
        session.commit()
        found = {p.tx.id: p.loan.id for p in loans.payments(session)}
        assert found[old.id] == loan.id
