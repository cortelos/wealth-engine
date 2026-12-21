from datetime import date

from sqlalchemy import func, select

from wealth_engine.importers.movimentos import import_rows, parse_file
from wealth_engine.models import Account, Category, Transaction

CSV = (
    "Data;Categoria;Sub-Categoria;Crédito;Debito;Notas;Description\r\n"
    "2026/10/02;Casa;Supermercado;;€52,93;Aldi;\r\n"
    "2026/10/02;Casa;Supermercado;;€52,93;Aldi;\r\n"  # identical second purchase
    "2026/09/30;Imobiliario;Renda;€700,00;;;TRF IMEDIATA SEPA+ DE TENANT\r\n"
    "2026/09/17;Lazer;Comes e Bebes;;-€23,53;;TRF REFUND\r\n"
    "2026/08/01;Rendimento;Ordenado Andre;€6 626,68;;;\r\n"
)


def _write(tmp_path, text=CSV, encoding="cp1252"):
    path = tmp_path / "movimentos.csv"
    path.write_bytes(text.encode(encoding))
    return path


def _account(session):
    account = Account(
        name="Conta",
        type="current",
        purpose="daily",
        tracking_mode="detailed",
        opening_balance=100000,
    )
    session.add(account)
    session.commit()
    return account


def test_parse_file(tmp_path):
    rows = parse_file(_write(tmp_path))
    assert [r.amount for r in rows] == [-5293, -5293, 70000, 2353, 662668]
    assert rows[0].date == date(2026, 10, 2)
    assert rows[0].ref != rows[1].ref  # identical rows get distinct fingerprints
    assert rows[2].description.startswith("TRF")


def test_parse_utf8(tmp_path):
    rows = parse_file(_write(tmp_path, encoding="utf-8-sig"))
    assert len(rows) == 5


def test_import_dry_run_then_commit_then_rerun(client, tmp_path):
    rows = parse_file(_write(tmp_path))
    factory = client.app.state.session_factory
    with factory() as session:
        account = _account(session)
        dry = import_rows(session, account, rows, commit=False)
        assert len(dry.new_rows) == 5
        assert session.scalar(select(func.count(Transaction.id))) == 0

        saved = import_rows(session, account, rows, commit=True)
        assert saved.total_in == 70000 + 2353 + 662668
        assert saved.total_out == -10586
        assert session.scalar(select(func.count(Transaction.id))) == 5
        assert session.scalar(select(func.count(Category.id))) == 8  # 4 groups + 4 subs

        again = import_rows(session, account, rows, commit=True)
        assert again.duplicates == 5 and not again.new_rows
        account_id = account.id

    # balance = opening + transactions
    page = client.get("/accounts").text
    assert "€8,244" in page  # 1000 − 105.86 + 700 + 23.53 + 6626.68

    expenses = client.get(f"/transactions?account={account_id}").text
    assert "Casa › Supermercado" in expenses
    assert "5 transactions" in expenses

    filtered = client.get("/transactions?q=Aldi").text
    assert "2 transactions" in filtered
    by_month = client.get("/transactions?month=2026-09").text
    assert "2 transactions" in by_month


def test_property_rules_tag_transactions(client, tmp_path):
    from wealth_engine.models import PropertyRule

    csv_text = (
        "Data;Categoria;Sub-Categoria;Crédito;Debito;Notas;Description\r\n"
        "2025/01/02;Imobiliario;Renda;€500,00;;Alfeizerão;\r\n"
        "2026/05/01;Imobiliario;Renda;€700,00;;;TRF IMEDIATA SEPA+ DE JOAO TENANT\r\n"
        "2026/05/02;Imobiliario;Condominio;;€40,00;;ORDEM PERMANENTE PARA Condominio Alfeizera\r\n"
        "2026/05/03;Casa;Supermercado;;€10,00;Aldi;\r\n"
    )
    factory = client.app.state.session_factory
    with factory() as session:
        account = _account(session)
        prop = Account(
            name="Alfeizerão",
            type="real_estate",
            purpose="investment",
            tracking_mode="detailed",
            opening_balance=15000000,
        )
        session.add(prop)
        session.commit()
        session.add(PropertyRule(property_id=prop.id, keyword="ALFEIZER"))
        session.commit()
        result = import_rows(session, account, parse_file(_write(tmp_path, csv_text)), True)
        assert result.tagged == 2
        prop_id, account_id = prop.id, account.id

    # adding a rule from the property page tags existing transactions
    response = client.post(f"/accounts/{prop_id}/rules", data={"keyword": "Joao Tenant"})
    assert "1 transactions tagged" in response.text

    page = client.get(f"/accounts/{prop_id}").text
    assert "Income and costs" in page
    assert "€1,200" in page  # 500 + 700 income
    assert "−€40" in page

    listing = client.get(f"/transactions?property={prop_id}").text
    assert "3 transactions" in listing

    # tagged rent stays in the current account's balance, not the property's value
    accounts_page = client.get("/accounts").text
    assert "€150,000" in accounts_page
    assert client.get(f"/transactions?account={account_id}").status_code == 200

    retag = client.post(f"/accounts/{prop_id}/rules/apply")
    assert "3 matched a property" in retag.text


def test_expenses_filter_form_with_empty_values(client):
    response = client.get("/transactions?account=&group=&property=&month=&q=&year=&page=")
    assert response.status_code == 200
    assert client.get("/transactions?account=abc&page=x").status_code == 200


def test_edit_transaction_inline(client, tmp_path):
    from wealth_engine.models import PropertyRule

    factory = client.app.state.session_factory
    with factory() as session:
        account = _account(session)
        prop = Account(
            name="Avenal",
            type="real_estate",
            purpose="investment",
            tracking_mode="detailed",
            opening_balance=0,
        )
        session.add(prop)
        session.commit()
        session.add(PropertyRule(property_id=prop.id, keyword="Avenal"))
        session.commit()
        import_rows(session, account, parse_file(_write(tmp_path)), commit=True)
        tx = session.scalar(select(Transaction).where(Transaction.amount == 70000))
        cat = session.scalar(select(Category).where(Category.name == "Supermercado"))
        tx_id, prop_id, cat_id = tx.id, prop.id, cat.id

    form = client.get(f"/transactions/{tx_id}/edit")
    assert form.status_code == 200 and "Automatic (from matching words)" in form.text

    # automatic: the new note mentions Avenal, so it links to that house
    saved = client.post(
        f"/transactions/{tx_id}",
        data={"notes": "Renda Avenal", "category_id": "", "property_id": "auto"},
    )
    assert "Renda Avenal" in saved.text and "Avenal</span>" in saved.text

    # manual choice and category change
    saved = client.post(
        f"/transactions/{tx_id}", data={"notes": "x", "category_id": str(cat_id), "property_id": ""}
    )
    assert "Casa › Supermercado" in saved.text and "badge" not in saved.text

    saved = client.post(
        f"/transactions/{tx_id}",
        data={"notes": "x", "category_id": str(cat_id), "property_id": str(prop_id)},
    )
    assert "Avenal</span>" in saved.text

    # amount can be corrected (Portuguese or English format); bad input keeps the old value
    assert 'name="amount" value="700.00"' in client.get(f"/transactions/{tx_id}/edit").text
    saved = client.post(f"/transactions/{tx_id}", data={"notes": "x", "amount": "-1.234,56"})
    assert "−€1,234.56" in saved.text
    saved = client.post(f"/transactions/{tx_id}", data={"notes": "x", "amount": "abc"})
    assert "−€1,234.56" in saved.text
    assert client.get(f"/transactions/{tx_id}/row").status_code == 200
    assert client.get("/transactions/99999/edit").status_code == 404

    # the date can be corrected too; a bad date keeps the old one
    saved = client.post(f"/transactions/{tx_id}", data={"notes": "x", "date": "2026-12-17"})
    assert "17 Dec 2026" in saved.text
    saved = client.post(f"/transactions/{tx_id}", data={"notes": "x", "date": "17/12"})
    assert "17 Dec 2026" in saved.text
    assert 'name="date" value="2026-12-17"' in client.get(f"/transactions/{tx_id}/edit").text


def test_filter_transactions_without_property(client, tmp_path):
    factory = client.app.state.session_factory
    with factory() as session:
        account = _account(session)
        prop = Account(
            name="Avenal",
            type="real_estate",
            purpose="investment",
            tracking_mode="detailed",
            opening_balance=0,
        )
        session.add(prop)
        session.commit()
        import_rows(session, account, parse_file(_write(tmp_path)), commit=True)
        tx = session.scalar(select(Transaction).where(Transaction.amount == 70000))
        tx.property_id = prop.id
        session.commit()
    page = client.get("/transactions?property=none").text
    assert "4 transactions" in page
    assert 'value="none" selected' in page


def test_filter_by_subcategory(client, tmp_path):
    with client.app.state.session_factory() as session:
        account = _account(session)
        import_rows(session, account, parse_file(_write(tmp_path)), commit=True)
        sub = session.scalar(select(Category).where(Category.name == "Supermercado"))
        sub_id = sub.id
    page = client.get(f"/transactions?category={sub_id}").text
    assert "2 transactions" in page
    assert ">Supermercado</summary>" in page


def test_filter_all_subcategories_but_one(client, tmp_path):
    with client.app.state.session_factory() as session:
        account = _account(session)
        import_rows(session, account, parse_file(_write(tmp_path)), commit=True)
        sub_id = session.scalar(select(Category.id).where(Category.name == "Supermercado"))
        other_ids = session.scalars(
            select(Category.id).where(Category.parent_id.is_not(None), Category.id != sub_id)
        ).all()
    page = client.get(f"/transactions?not={sub_id}").text
    assert "3 transactions" in page  # uncategorised lines stay in
    assert "All except Supermercado" in page
    both = "&".join(f"category={i}" for i in [sub_id, *other_ids])
    assert "5 transactions" in client.get(f"/transactions?{both}").text
    paged = client.get(f"/transactions?not={sub_id}&q=x").text
    assert "No transactions found" in paged


def test_old_expenses_url_redirects(client):
    response = client.get("/expenses?q=x", follow_redirects=False)
    assert response.status_code == 301
    assert response.headers["location"] == "/transactions?q=x"
