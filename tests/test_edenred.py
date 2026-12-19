from datetime import date

from sqlalchemy import select

from wealth_engine.importers import detect_importer
from wealth_engine.importers.edenred import EdenredImporter
from wealth_engine.models import Account, StagedRow

SAMPLE = """13/12/2026 às 12:44\r
Compra: CONTINENTE CAL RAINH2500 CALDAS RAINHA\r
-44,04 €\r
11,42 €\r
27/11/2026 às 00:01\r
transferência bancária\r
+219,66 €\r
1.239,54 €\r
05/10/2026 às 19:03\r
Compra: ALDI CALDAS RAINHA CALDAS DA RAINHA\r
-43,15 €\r
228,79 €\r
""".encode()


def test_edenred_parse():
    assert isinstance(detect_importer(SAMPLE, "edenred.txt"), EdenredImporter)
    parsed = EdenredImporter().parse(SAMPLE, "edenred.txt")
    got = [(r.date, r.amount, r.bank_type, r.description) for r in parsed.rows]
    assert got == [
        (date(2026, 12, 13), -4404, "Compra", "CONTINENTE CAL RAINH2500 CALDAS RAINHA"),
        (date(2026, 11, 27), 21966, None, "transferência bancária"),
        (date(2026, 10, 5), -4315, "Compra", "ALDI CALDAS RAINHA CALDAS DA RAINHA"),
    ]
    assert parsed.rows[1].balance_after == 123954
    assert (parsed.bank_balance, parsed.bank_balance_date) == (1142, date(2026, 12, 13))
    assert parsed.warnings == []


def test_edenred_not_detected_for_other_text():
    assert detect_importer(b"hello\nworld\n", "notes.txt") is None


def test_edenred_upload(client):
    with client.app.state.session_factory() as session:
        card = Account(name="Edenred", type="cash", purpose="daily", opening_balance=0)
        session.add(card)
        session.commit()
        card_id = card.id
    files = {"file": ("edenred.txt", SAMPLE, "text/plain")}
    r = client.post("/imports", files=files, data={"account_id": card_id}, follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/imports", files=files, follow_redirects=False)  # remembered, no duplicates
    assert r.status_code == 303
    with client.app.state.session_factory() as session:
        assert len(session.scalars(select(StagedRow)).all()) == 3
