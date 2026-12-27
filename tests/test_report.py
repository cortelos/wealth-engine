from datetime import date, datetime

from sqlalchemy import select

from wealth_engine.models import Account, BalanceSnapshot
from wealth_engine.models.settings import AppSettings
from wealth_engine.services import report


def _setup(client, folder):
    with client.app.state.session_factory() as session:
        bank = Account(
            name="Main bank",
            type="current",
            purpose="daily",
            opening_balance=123456,
            account_number="PT50 0000 0000 1234",
            holder="Rui Silva",
        )
        old = Account(name="Closed bank", type="current", purpose="daily", opening_balance=0)
        old.archived = True
        loan = Account(name="Home loan", type="loan", purpose="daily", opening_balance=0)
        prefs = session.scalar(select(AppSettings).limit(1)) or AppSettings()
        prefs.user_name, prefs.report_dir = "Rui", str(folder)
        session.add_all([bank, old, loan, prefs])
        session.flush()
        session.add(BalanceSnapshot(account_id=loan.id, date=date(2026, 12, 1), value=-5000000))
        session.commit()


def test_report_lists_open_accounts(client, tmp_path):
    _setup(client, tmp_path)
    with client.app.state.session_factory() as session:
        rep = report.collect(session, datetime(2026, 12, 27, 10, 0))
    names = [r.name for s in rep.sections for r in s.rows]
    assert "Main bank" in names and "Home loan" in names and "Closed bank" not in names
    bank = next(r for s in rep.sections for r in s.rows if r.name == "Main bank")
    assert bank.number == "PT50 0000 0000 1234" and bank.holder == "Rui Silva"
    assert rep.debts == -5000000 and rep.owner == "Rui"
    pdf = report.render(rep)
    assert pdf.startswith(b"%PDF") and len(pdf) > 1000


def test_daily_write_once_and_monthly_copy(client, tmp_path):
    _setup(client, tmp_path)
    settings = client.app.state.settings
    factory = client.app.state.session_factory
    now = datetime(2026, 12, 27, 10, 0)
    assert report.write_if_due(settings, factory, now) == tmp_path / "Patrimonio.pdf"
    assert (tmp_path / "Patrimonio 2026-12.pdf").exists()
    assert report.write_if_due(settings, factory, now.replace(hour=11)) is None  # once a day
    assert report.write_if_due(settings, factory, datetime(2026, 12, 28, 9, 0)) is not None


def test_report_page_saves_numbers(client, tmp_path):
    _setup(client, tmp_path)
    with client.app.state.session_factory() as session:
        bank_id = session.scalar(select(Account.id).where(Account.name == "Main bank"))
    assert "PT50 0000 0000 1234" in client.get(f"/accounts/{bank_id}").text
    page = client.get("/settings/report").text
    assert "Ligar" not in page
    client.post(
        "/settings/report",
        data={
            "owner": "Rui",
            "notes": "Ligar ao contabilista",
        },
    )
    with client.app.state.session_factory() as session:
        assert session.scalar(select(AppSettings.report_notes)) == "Ligar ao contabilista"
    response = client.get("/settings/report.pdf")
    assert response.headers["content-type"] == "application/pdf"


def test_rent_grid_last_12_months():
    from types import SimpleNamespace as NS

    lease = NS(property_id=1, tenant="Ana", end=None)
    months = [NS(month="2026-11", state="paid"), NS(month="2026-12", state="late")]
    old = NS(lease=NS(property_id=1, tenant="Old", end=date(2024, 1, 31)), months=[])
    grid = report._rent_grid(
        [NS(lease=lease, months=months), old], {1: NS(name="Flat")}, date(2026, 12, 27)
    )
    assert grid.months[0] == "2026-01" and grid.months[-1] == "2026-12"
    assert [r.tenant for r in grid.rows] == ["Ana"]
    assert grid.rows[0].marks[-2:] == ["✓", "✗"] and grid.rows[0].marks[0] == ""
