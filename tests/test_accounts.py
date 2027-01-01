from datetime import date

from sqlalchemy.orm import selectinload

from wealth_engine.models import Account


def _create(client, **overrides):
    data = {
        "name": "Main account",
        "institution": "Millennium BCP",
        "type": "current",
        "purpose": "daily",
        "tracking_mode": "detailed",
        "opening_balance": "1.500,00",
        "opened_on": "2026-12-01",
        "notes": "",
    }
    data.update(overrides)
    return client.post("/accounts/new", data=data, follow_redirects=False)


def _account(client, name):
    with client.app.state.session_factory() as session:
        return (
            session.query(Account)
            .options(selectinload(Account.institution))
            .filter_by(name=name)
            .one()
        )


def test_empty_accounts_page(client):
    response = client.get("/accounts")
    assert response.status_code == 200
    assert "No accounts yet" in response.text


def test_create_current_account(client):
    response = _create(client)
    assert response.status_code == 303
    account = _account(client, "Main account")
    assert account.opening_balance == 150000
    assert account.purpose == "daily"
    assert account.institution.name == "Millennium BCP"

    page = client.get(response.headers["location"])
    assert "€1,500" in page.text


def test_mortgage_is_stored_negative_and_reduces_net_worth(client):
    _create(client)
    _create(
        client,
        name="Mortgage Porto",
        type="loan",
        purpose="investment",
        opening_balance="200.000,00",
        institution="CGD",
    )
    mortgage = _account(client, "Mortgage Porto")
    assert mortgage.opening_balance == -20000000

    page = client.get("/accounts").text
    assert "Loans and credit cards" in page
    assert "−€198,500" in page  # net worth = 1,500 − 200,000
    # Home stops at the end of last month, before these accounts were opened


def test_purpose_is_fixed_for_brokerage(client):
    _create(
        client,
        name="DEGIRO",
        type="brokerage",
        purpose="daily",
        tracking_mode="balance_only",
        opening_balance="10000",
    )
    account = _account(client, "DEGIRO")
    assert account.purpose == "investment"
    assert account.tracking_mode == "balance_only"


def test_tracking_mode_forced_detailed_for_daily(client):
    _create(client, tracking_mode="balance_only")
    assert _account(client, "Main account").tracking_mode == "detailed"


def test_validation_errors_rerender_form(client):
    response = _create(client, name="", opening_balance="abc")
    assert response.status_code == 422
    assert "Give the account a name." in response.text
    assert "is not a valid amount" in response.text


def test_balance_snapshots_track_monthly_change(client):
    _create(
        client,
        name="IBKR",
        type="brokerage",
        tracking_mode="balance_only",
        opening_balance="10.000",
    )
    account = _account(client, "IBKR")
    url = f"/accounts/{account.id}/balances"

    client.post(url, data={"date": "2026-11-01", "value": "10.400"})
    response = client.post(url, data={"date": "2026-12-01", "value": "10.900,50"})
    assert response.status_code == 200
    assert "€10,901" in response.text
    assert "+€501" in response.text

    # same date again corrects the value instead of adding a row
    client.post(url, data={"date": "2026-12-01", "value": "11.000"})
    account = _account(client, "IBKR")
    with client.app.state.session_factory() as session:
        snaps = session.get(Account, account.id).snapshots
        assert [(s.date, s.value) for s in snaps] == [
            (date(2026, 12, 1), 1100000),
            (date(2026, 11, 1), 1040000),
        ]

    assert "€11,000" in client.get("/accounts").text


def test_delete_snapshot(client):
    _create(client)
    account = _account(client, "Main account")
    client.post(f"/accounts/{account.id}/balances", data={"date": "2026-12-15", "value": "2000"})
    with client.app.state.session_factory() as session:
        snap_id = session.get(Account, account.id).snapshots[0].id
    response = client.post(f"/accounts/{account.id}/balances/{snap_id}/delete")
    assert response.status_code == 200
    assert "€1,500" in response.text


def test_invalid_snapshot_shows_error(client):
    _create(client)
    account = _account(client, "Main account")
    response = client.post(
        f"/accounts/{account.id}/balances", data={"date": "2026-12-15", "value": "lots"}
    )
    assert response.status_code == 422
    assert "is not a valid amount" in response.text


def test_edit_and_archive(client):
    _create(client)
    account = _account(client, "Main account")
    edit = client.get(f"/accounts/{account.id}/edit")
    assert 'value="1500.00"' in edit.text

    client.post(
        f"/accounts/{account.id}/edit",
        data={
            "name": "Main account renamed",
            "institution": "",
            "type": "current",
            "purpose": "daily",
            "tracking_mode": "detailed",
            "opening_balance": "1500",
            "opened_on": "2026-12-01",
            "notes": "salary",
        },
    )
    renamed = _account(client, "Main account renamed")
    assert renamed.institution is None and renamed.notes == "salary"

    client.post(f"/accounts/{account.id}/archive")
    page = client.get("/accounts").text
    assert "Archived accounts (1)" in page
    assert "No accounts yet" in page  # archived accounts don't count


def test_unknown_account_404(client):
    assert client.get("/accounts/999").status_code == 404


def test_dates_use_day_month_year(client):
    _create(client, opened_on="01/02/2025")
    account = _account(client, "Main account")
    assert account.opened_on == date(2025, 2, 1)
    assert 'value="2025-02-01"' in client.get(f"/accounts/{account.id}/edit").text

    client.post(f"/accounts/{account.id}/balances", data={"date": "15/03/2025", "value": "10"})
    with client.app.state.session_factory() as session:
        assert session.get(Account, account.id).snapshots[0].date == date(2025, 3, 15)

    bad = _create(client, name="Other", opened_on="31/02/2025")
    assert bad.status_code == 422
    assert "Enter a valid date." in bad.text


def test_balance_history_hidden_once_account_has_transactions(client):
    from wealth_engine.models import Transaction

    _create(client)
    account = _account(client, "Main account")
    assert "Balance history" in client.get(f"/accounts/{account.id}").text
    with client.app.state.session_factory() as session:
        session.add(Transaction(account_id=account.id, date=date(2026, 12, 2), amount=-1000))
        session.commit()
    page = client.get(f"/accounts/{account.id}").text
    assert "Balance history" not in page
    assert "calculated from the account's 1 transactions" in page
    assert "€1,490" in page


def test_money_held_for_others_is_not_debt(client):
    from datetime import date

    from wealth_engine.models import Account
    from wealth_engine.services.accounts import list_balances, totals
    from wealth_engine.services.history import History

    with client.app.state.session_factory() as session:
        session.add(Account(name="Conta", type="current", purpose="daily", opening_balance=500000))
        session.commit()
    r = client.post(
        "/accounts/new",
        data={
            "name": "Condominio",
            "type": "held",
            "purpose": "daily",
            "tracking_mode": "detailed",
            "opening_balance": "1659",
            "opened_on": "2017-08-01",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    with client.app.state.session_factory() as session:
        held = session.query(Account).filter_by(name="Condominio").one()
        assert held.opening_balance == -165900 and not held.is_debt and held.valued_by_hand
        t = totals(list_balances(session))
        assert t.debts == 0
        assert t.daily == 500000 - 165900
        assert t.net_worth == 500000 - 165900
        h = History(session)
        pos = h.position(date.today())
        assert pos.debts == 0 and pos.net_worth == 500000 - 165900
        mix = {x["label"]: x["value"] for x in h.by_type(pos)}
        assert mix["Current account"] == 500000 - 165900
    page = client.get("/accounts")
    assert "Held for others" in page.text


def test_future_value_counts_only_from_its_date():
    from datetime import date, timedelta

    from wealth_engine.models import Account, BalanceSnapshot
    from wealth_engine.services.accounts import account_balance

    today = date.today()
    loan = Account(name="Loan", type="loan", purpose="debt", opening_balance=0)
    loan.snapshots = [  # newest first, as the relationship orders them
        BalanceSnapshot(date=today + timedelta(days=5), value=-90000),
        BalanceSnapshot(date=today - timedelta(days=25), value=-100000),
    ]
    assert account_balance(loan).balance == -100000
    loan.snapshots = loan.snapshots[:1]  # only a future value: it's all there is
    assert account_balance(loan).balance == -90000


def test_value_only_yearly_return(client):
    from wealth_engine.models import Transaction
    from wealth_engine.services.accounts import balance_for

    _create(
        client,
        name="PPR",
        type="brokerage",
        tracking_mode="balance_only",
        opening_balance="1.000",
        opened_on="2022-01-01",
    )
    account = _account(client, "PPR")
    with client.app.state.session_factory() as session:
        # a deposit a year before the value: counted for one year only
        session.add(Transaction(account_id=account.id, date=date(2025, 1, 1), amount=100000))
        session.commit()
    client.post(f"/accounts/{account.id}/balances", data={"date": "2026-01-01", "value": "2.300"})
    with client.app.state.session_factory() as session:
        s = balance_for(session, session.get(Account, account.id))
        assert s.since == date(2022, 1, 1)
        assert 0.05 < s.yearly < 0.15
    assert "Yearly return" in client.get(f"/accounts/{account.id}").text
