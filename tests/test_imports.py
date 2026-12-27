from datetime import date

from sqlalchemy import func, select

from wealth_engine.importers import detect_importer
from wealth_engine.importers.novobanco import NovoBancoImporter
from wealth_engine.models import (
    Account,
    Category,
    CategoryRule,
    PropertyRule,
    StagedRow,
    Transaction,
)
from wealth_engine.services.suggest import merchant_key

SS = "urn:schemas-microsoft-com:office:spreadsheet"
NS = f'xmlns="{SS}" xmlns:ss="{SS}"'


def _cell(value, kind="String"):
    return f'<Cell><Data ss:Type="{kind}">{value}</Data></Cell>'


def novobanco_file(rows, account="000700000001", balance="1000.00"):
    """A small fake Novo Banco export in the same Excel 2003 XML layout."""
    head = [
        ("Conta:", account, "String"),
        ("Moeda:", "EUR", "String"),
        ("Data:", "2026-12-19T16:10:16", "DateTime"),
        ("Contabilístico:", balance, "Number"),
    ]
    xml = [
        '<?xml version="1.0" encoding="iso-8859-1"?>',
        f"<Workbook {NS}>",
        '<Worksheet ss:Name="ConsultaSaldosMovimentos"><Table>',
    ]
    for label, value, kind in head:
        xml.append(f"<Row>{_cell(label)}{_cell(value, kind)}</Row>")
    xml.append("<Row></Row>")
    xml.append(
        "<Row>"
        + "".join(
            _cell(h)
            for h in [
                "Data Operação",
                "Data Valor",
                "Tipo",
                "Descrição",
                "Débito",
                "Crédito",
                "Saldo Controlo",
            ]
        )
        + "</Row>"
    )
    for day, desc, debit, credit in rows:
        xml.append(
            "<Row>"
            + _cell(day, "DateTime")
            + _cell(day, "DateTime")
            + _cell("TPA")
            + _cell(desc)
            + (_cell(debit, "Number") if debit else _cell("-"))
            + (_cell(credit, "Number") if credit else _cell("-"))
            + _cell("1000", "Number")
            + "</Row>"
        )
    xml.append("</Table></Worksheet></Workbook>")
    return "".join(xml).encode("iso-8859-1")


ROWS = [
    ("2026-10-31", "COMPRA CARTAO **** 437* ALDI CALDAS DA RAINHA", "-52.93", None),
    ("2026-10-31", "TRF IMEDIATA SEPA+ DE JOAO TENANT", None, "700"),
    ("2026-10-30", "COMPRA CARTAO **** 437* NEW SHOP LISBOA", "-19.99", None),
    ("2026-10-30", "COMPRA CARTAO **** 437* NEW SHOP LISBOA", "-19.99", None),  # identical twin
]


def _setup(client):
    with client.app.state.session_factory() as session:
        conta = Account(
            name="Conta Ordem",
            type="current",
            purpose="daily",
            tracking_mode="detailed",
            opening_balance=0,
        )
        house = Account(
            name="Avenal",
            type="real_estate",
            purpose="investment",
            tracking_mode="detailed",
            opening_balance=0,
        )
        groceries = Category(name="Supermercado", parent=Category(name="Casa"))
        rent = Category(name="Renda", parent=Category(name="Imobiliario"))
        session.add_all([conta, house, groceries, rent])
        session.commit()
        # history: Aldi was groceries before (bank text with a different card/date)
        session.add(
            Transaction(
                account_id=conta.id,
                date=__import__("datetime").date(2026, 9, 1),
                amount=-1000,
                category_id=groceries.id,
                description="COMPRA CARTAO **** 110* ALDI CALDAS DA RAINHA",
            )
        )
        session.add(PropertyRule(property_id=house.id, keyword="Joao Tenant"))
        session.add(CategoryRule(keyword="joao tenant", category_id=rent.id))
        session.commit()
        return conta.id, house.id, groceries.id, rent.id


def _upload(client, content, account_id=None):
    data = {"account_id": str(account_id)} if account_id else {}
    return client.post(
        "/imports", data=data, files={"file": ("movimentos.xls", content)}, follow_redirects=False
    )


def _rows(client):
    with client.app.state.session_factory() as session:
        return session.scalars(select(StagedRow).order_by(StagedRow.id)).all()


def test_merchant_key():
    assert merchant_key("COMPRA CARTAO **** 437* ALDI CALDAS 12/11") == "aldi caldas"
    assert merchant_key("PAGAMENTO PRESTACAO CH Nº 54 PROCESSO 0233001686") == (
        "pagamento prestacao processo"
    )


def test_novobanco_parse():
    content = novobanco_file(ROWS)
    assert isinstance(detect_importer(content, "x.xls"), NovoBancoImporter)
    parsed = NovoBancoImporter().parse(content, "x.xls")
    assert parsed.bank_account == "000700000001"
    assert parsed.bank_balance == 100000
    assert [r.amount for r in parsed.rows] == [-5293, 70000, -1999, -1999]


def test_upload_needs_account_first_time_then_remembers(client):
    conta_id, *_ = _setup(client)
    response = _upload(client, novobanco_file(ROWS))
    assert response.status_code == 422
    assert "Choose which account" in response.text

    assert _upload(client, novobanco_file(ROWS), conta_id).status_code == 303
    # second file from the same bank account: no need to choose
    later = novobanco_file([("2026-11-02", "COMPRA CARTAO **** 437* PADARIA", "-3.10", None)])
    assert _upload(client, later).status_code == 303
    assert len(_rows(client)) == 5


def test_staging_suggestions_and_dedup(client):
    conta_id, house_id, groceries_id, rent_id = _setup(client)
    response = _upload(client, novobanco_file(ROWS), conta_id)
    batch_url = response.headers["location"].split("?")[0]
    rows = _rows(client)
    assert [r.status for r in rows] == ["pending"] * 4

    by_desc = {r.description: r for r in rows}
    aldi = by_desc["COMPRA CARTAO **** 437* ALDI CALDAS DA RAINHA"]
    assert aldi.category_id == groceries_id and aldi.suggestion == "history"
    assert aldi.notes == aldi.description  # notes default to the bank text
    tenant = by_desc["TRF IMEDIATA SEPA+ DE JOAO TENANT"]
    assert tenant.category_id == rent_id and tenant.property_id == house_id
    assert tenant.suggestion == "rule"

    page = client.get(batch_url).text
    assert "To review" in page and "Approve all 4 rows to review" in page

    # uploading the same file again adds nothing
    _upload(client, novobanco_file(ROWS), conta_id)
    assert len(_rows(client)) == 4


def test_bulk_set_ignore_remember_and_approve(client):
    conta_id, house_id, groceries_id, rent_id = _setup(client)
    batch_url = _upload(client, novobanco_file(ROWS), conta_id).headers["location"].split("?")[0]
    rows = _rows(client)
    shop_ids = [str(r.id) for r in rows if "NEW SHOP" in r.description]
    batch_id = rows[0].batch_id

    # bulk-set a category on the two shop rows and remember it
    r = client.post(
        f"/imports/{batch_id}/bulk",
        data={
            "action": "set",
            "row_ids": shop_ids,
            "bulk_category_id": str(groceries_id),
            "remember": "1",
            "status": "pending",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303 and "Saved+1+new+rules" not in r.headers["location"]
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count(CategoryRule.id))) == 2
    assert all(x.category_id == groceries_id for x in _rows(client) if "NEW SHOP" in x.description)

    # ignore one, approve the rest
    client.post(
        f"/imports/{batch_id}/bulk",
        data={"action": "ignore", "row_ids": [shop_ids[0]], "status": "pending"},
    )
    client.post(f"/imports/{batch_id}/bulk", data={"action": "approve_all", "status": "pending"})
    statuses = sorted(x.status for x in _rows(client))
    assert statuses == ["approved", "approved", "approved", "ignored"]
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count(Transaction.id))) == 1 + 3  # history + approved

    page = client.get(f"{batch_url}?status=ignored").text
    assert "Restore selected" in page

    # restore the ignored row
    client.post(
        f"/imports/{batch_id}/bulk",
        data={"action": "restore", "row_ids": [shop_ids[0]], "status": "ignored"},
    )
    assert "ignored" not in [x.status for x in _rows(client)]


def test_existing_transactions_are_marked_already_imported(client):
    conta_id, *_ = _setup(client)
    with client.app.state.session_factory() as session:
        # e.g. rent already imported from the Movimentos sheet, with notes but no bank text
        session.add(
            Transaction(
                account_id=conta_id,
                date=__import__("datetime").date(2026, 10, 31),
                amount=70000,
                notes="Renda Avenal",
            )
        )
        session.commit()
    _upload(client, novobanco_file(ROWS), conta_id)
    rows = {r.description: r for r in _rows(client)}
    assert rows["TRF IMEDIATA SEPA+ DE JOAO TENANT"].status == "duplicate"
    assert rows["COMPRA CARTAO **** 437* ALDI CALDAS DA RAINHA"].status == "pending"


def test_inline_row_edit(client):
    conta_id, house_id, groceries_id, rent_id = _setup(client)
    _upload(client, novobanco_file(ROWS), conta_id)
    row = [r for r in _rows(client) if "NEW SHOP" in r.description][0]
    html = client.post(f"/imports/rows/{row.id}", data={"category_id": str(rent_id)}).text
    assert f'name="category_id" value="{rent_id}"' in html
    assert "manual" in html
    html = client.post(f"/imports/rows/{row.id}", data={"notes": "Gift for Ana"}).text
    assert 'value="Gift for Ana"' in html


def test_ignore_rule_applies_on_next_upload(client):
    conta_id, *_ = _setup(client)
    _upload(client, novobanco_file(ROWS), conta_id)
    rows = _rows(client)
    shop = [str(r.id) for r in rows if "NEW SHOP" in r.description]
    client.post(
        f"/imports/{rows[0].batch_id}/bulk",
        data={"action": "ignore", "row_ids": shop, "remember": "1", "status": "pending"},
    )
    later = novobanco_file([("2026-11-05", "COMPRA CARTAO **** 110* NEW SHOP LISBOA", "-5", None)])
    _upload(client, later, conta_id)
    assert _rows(client)[-1].status == "ignored"


def test_bad_files(client):
    _setup(client)
    assert "recognise this file" in _upload(client, b"hello,world\n1,2").text
    assert client.get("/imports").status_code == 200
    assert client.get("/imports/rules").status_code == 200
    assert client.get("/imports/999").status_code == 404


def test_filter_by_bank_description(client):
    conta_id, *_ = _setup(client)
    batch_url = _upload(client, novobanco_file(ROWS), conta_id).headers["location"].split("?")[0]
    page = client.get(f"{batch_url}?q=new shop").text
    assert "2 matching rows" in page and "similar" in page
    batch_id = _rows(client)[0].batch_id
    r = client.post(
        f"/imports/{batch_id}/bulk",
        data={"action": "approve_all", "status": "pending", "q": "new shop"},
        follow_redirects=False,
    )
    assert "q=new%20shop" in r.headers["location"]
    statuses = sorted(x.status for x in _rows(client) if "NEW SHOP" in x.description)
    assert statuses == ["approved", "approved"]
    assert sum(x.status == "pending" for x in _rows(client)) == 2


def test_direct_debit_mandate_tells_policies_apart(client):
    from wealth_engine.services.suggest import contract_key

    assert contract_key("COBRANCA SDD REALVSEGUROS ADC 07097815001") == "realvseguros 07097815001"
    assert contract_key("COMPRA CARTAO **** 437* ALDI CALDAS") == "aldi caldas"
    a = contract_key("PAGAMENTO PRESTACAO CH Nº 57 PROCESSO 0233001686")
    b = contract_key("PAGAMENTO PRESTAÇÃO CH N° 111 PROCESSO 0356000460")
    assert a.endswith("0233001686") and b.endswith("0356000460") and a[:-10] == b[:-10]

    conta_id, house_id, groceries_id, rent_id = _setup(client)
    history = [
        ("2026-09-01", "COBRANCA SDD SEGUROS ADC 111001", groceries_id),
        ("2026-08-01", "COBRANCA SDD SEGUROS ADC 111001", groceries_id),
        ("2026-09-02", "COBRANCA SDD SEGUROS ADC 222001", rent_id),
    ]
    with client.app.state.session_factory() as session:
        for day, text, cat in history:
            session.add(
                Transaction(
                    account_id=conta_id,
                    date=date.fromisoformat(day),
                    amount=-1000,
                    description=text,
                    category_id=cat,
                )
            )
        session.commit()
    rows = [("2026-10-02", "COBRANCA SDD SEGUROS ADC 222001", "-10.00", None)]
    batch_url = _upload(client, novobanco_file(rows), conta_id).headers["location"].split("?")[0]
    row = [r for r in _rows(client) if "222001" in r.description][0]
    assert row.category_id == rent_id and row.suggestion == "history"

    batch_id = row.batch_id
    r = client.post(f"/imports/{batch_id}/bulk", data={"action": "refresh"}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get(batch_url).status_code == 200


def test_rules_page_add_edit_and_match(client):
    conta_id, house_id, groceries_id, rent_id = _setup(client)
    r = client.post(
        "/imports/rules",
        data={"keyword": "new shop", "category_id": str(groceries_id)},
        follow_redirects=False,
    )
    assert "added" in r.headers["location"]
    # duplicates and empty rules are refused
    r = client.post(
        "/imports/rules", data={"keyword": "NEW SHOP", "category_id": "1"}, follow_redirects=False
    )
    assert "error=" in r.headers["location"]
    r = client.post("/imports/rules", data={"keyword": "x"}, follow_redirects=False)
    assert "error=" in r.headers["location"]

    with client.app.state.session_factory() as session:
        rule = session.scalar(select(CategoryRule).where(CategoryRule.keyword == "new shop"))
    r = client.post(
        f"/imports/rules/{rule.id}",
        data={"keyword": "shop lisboa", "category_id": str(rent_id), "property_id": str(house_id)},
        follow_redirects=False,
    )
    assert "saved" in r.headers["location"]
    assert "shop lisboa" in client.get("/imports/rules").text

    _upload(client, novobanco_file(ROWS), conta_id)
    shop = [x for x in _rows(client) if "NEW SHOP" in x.description][0]
    assert shop.category_id == rent_id and shop.property_id == house_id
    assert shop.suggestion == "rule"


def test_approve_with_remember_saves_rules(client):
    conta_id, house_id, groceries_id, rent_id = _setup(client)
    _upload(client, novobanco_file(ROWS), conta_id)
    rows = _rows(client)
    shop = [r for r in rows if "NEW SHOP" in r.description][0]
    client.post(f"/imports/rows/{shop.id}", data={"category_id": str(groceries_id)})
    r = client.post(
        f"/imports/{shop.batch_id}/bulk",
        data={"action": "approve", "row_ids": [str(shop.id)], "remember": "1", "status": "pending"},
        follow_redirects=False,
    )
    assert "Saved%201%20new%20rules" in r.headers["location"]
    with client.app.state.session_factory() as session:
        rule = session.scalar(select(CategoryRule).where(CategoryRule.keyword == "new shop lisboa"))
    assert rule is not None and rule.category_id == groceries_id


def test_import_row_as_transfer_between_accounts(client):
    conta_id, house_id, groceries_id, rent_id = _setup(client)
    with client.app.state.session_factory() as session:
        card = Account(name="Cartao", type="credit_card", purpose="daily", opening_balance=0)
        cash = Account(name="Carteira", type="cash", purpose="daily", opening_balance=0)
        session.add_all([card, cash])
        session.flush()
        # the card's statement already has the payment coming in
        session.add(
            Transaction(
                account_id=card.id,
                date=__import__("datetime").date(2026, 10, 31),
                amount=5293,
                description="PAGAMENTO",
            )
        )
        session.commit()
        card_id, cash_id = card.id, cash.id
    _upload(client, novobanco_file(ROWS), conta_id)
    rows = _rows(client)
    aldi = next(r for r in rows if "ALDI" in r.description)
    shops = [str(r.id) for r in rows if "NEW SHOP" in r.description]
    page = client.post(f"/imports/rows/{aldi.id}", data={"transfer_account_id": str(card_id)}).text
    assert "Not a transfer" in page and f'value="{card_id}" selected' in page
    client.post(
        f"/imports/{aldi.batch_id}/bulk",
        data={"action": "set", "row_ids": shops, "bulk_transfer_account_id": str(cash_id)},
    )
    assert all(
        r.transfer_account_id == cash_id and r.category_id is None
        for r in _rows(client)
        if "NEW SHOP" in r.description
    )
    client.post(f"/imports/{aldi.batch_id}/bulk", data={"action": "approve_all"})
    with client.app.state.session_factory() as session:
        conta = session.scalars(select(Transaction).where(Transaction.account_id == conta_id)).all()
        moved = [t for t in conta if t.transfer_id]
        assert len(moved) == 3 and all(t.category_id is None for t in moved)
        on_card = session.scalars(
            select(Transaction).where(Transaction.account_id == card_id)
        ).all()
        assert len(on_card) == 1 and on_card[0].transfer_id  # linked, not created again
        in_cash = session.scalars(
            select(Transaction).where(Transaction.account_id == cash_id)
        ).all()
        assert sorted(t.amount for t in in_cash) == [1999, 1999]  # created for the cash side


def test_balance_check_on_batch_page(client):
    conta_id, *_ = _setup(client)
    # app: -10.00 history + 607.09 in the file still to review = 597.09
    _upload(client, novobanco_file(ROWS, balance="597.09"), conta_id)
    batch_id = _rows(client)[0].batch_id
    page = client.get(f"/imports/{batch_id}").text
    assert "Balances match" in page and "Balances differ" not in page
    # a second file whose bank balance is 10 € higher than the app's
    with client.app.state.session_factory() as session:
        session.query(StagedRow).delete()
        session.commit()
    _upload(client, novobanco_file(ROWS, balance="607.09"), conta_id)
    batch_id = _rows(client)[0].batch_id
    page = client.get(f"/imports/{batch_id}").text
    assert "Balances differ by" in page and "10.00" in page
    assert "Nothing is changed automatically" in page


def test_delete_imported_line_stays_ignored_on_reimport(client):
    conta_id, *_ = _setup(client)
    _upload(client, novobanco_file(ROWS), conta_id)
    with client.app.state.session_factory() as session:
        batch_id = session.scalar(select(StagedRow.batch_id))
    client.post(
        f"/imports/{batch_id}/bulk",
        data={
            "action": "approve",
            "status": "pending",
            "row_ids": [str(r.id) for r in _rows(client)],
        },
    )
    with client.app.state.session_factory() as session:
        tx = session.scalar(
            select(Transaction).where(Transaction.source == "import").order_by(Transaction.id)
        )
        count = session.scalar(select(func.count(Transaction.id)))
    assert "Delete" in client.get(f"/transactions/{tx.id}/edit").text
    assert client.post(f"/transactions/{tx.id}/delete").status_code == 200
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count(Transaction.id))) == count - 1
        row = session.scalar(select(StagedRow).where(StagedRow.description == tx.description))
        assert row.status == "ignored" and row.transaction_id is None
    _upload(client, novobanco_file(ROWS), conta_id)  # same file again: the line stays out
    with client.app.state.session_factory() as session:
        assert session.scalar(select(func.count(Transaction.id))) == count - 1
        assert session.scalar(select(func.count(StagedRow.id))) == 4
