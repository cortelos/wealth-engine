import io
import zipfile
from xml.sax.saxutils import escape

from sqlalchemy import select

from wealth_engine.importers import detect_importer
from wealth_engine.importers.cofidis import CofidisImporter, merchant_name
from wealth_engine.models import Account, StagedRow

ROWS = [
    ("COMP. Cart. 530X/00 - CONTINENTE               a Joao mend44", "2026-12-16", "100"),
    ("Emissão Extrato", "2026-12-15", "3531.91"),
    ("COMP. Cart. 530X/00 - Revolut**5725*            SIR JOHN RD0", "2026-12-06", "1000"),
    ("COMP. Cart. 530X/85 - SUP FACULDAD SABORESCOIMBRA", "2026-12-05", "11.92"),
    ("Pagamento Confirmado", "2026-12-04", "1078.16"),
    ("COMP. Cart. 530X/00 - WWW.AMAZON*W35TW7OT5     rue plaetisL2", "2026-11-29", "5.25"),
    (
        "Anulação CRED. Cart. 530X/00 - PAYPAL *DECATHLONPT      tr. Monte d26 (-)",
        "2026-11-12",
        "119",
    ),
    ("CashBack", "2026-10-15", "32.74"),
    ("Alterações Financeiras", "2026-10-08", "0"),
    ("Financiamento", "2026-09-17", "49.04"),
    ("Something New", "2026-09-16", "2"),
]


def cofidis_file(rows=ROWS) -> bytes:
    """A minimal .xlsx shaped like the Cofidis export (strings shared, amounts as numbers)."""
    strings: list[str] = []

    def s(text):
        if text not in strings:
            strings.append(text)
        return strings.index(text)

    cells = []
    for r, row in enumerate([("DESCRITIVO", "DATA REALIZACAO", "MONTANTE EM EUROS"), *rows], 1):
        a, b, c = row
        amount = f'<c r="C{r}" t="s"><v>{s(c)}</v></c>' if r == 1 else f'<c r="C{r}"><v>{c}</v></c>'
        cells.append(
            f'<row r="{r}"><c r="A{r}" t="s"><v>{s(a)}</v></c>'
            f'<c r="B{r}" t="s"><v>{s(b)}</v></c>{amount}</row>'
        )
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    sheet = f"<worksheet {ns}><sheetData>{''.join(cells)}</sheetData></worksheet>"
    sst = f"<sst {ns}>" + "".join(f"<si><t>{escape(t)}</t></si>" for t in strings) + "</sst>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml", sst)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        z.writestr("xl/workbook.xml", f"<workbook {ns}/>")
    return buf.getvalue()


def test_merchant_name():
    assert merchant_name("WWW.AMAZON*W35TW7OT5     rue plaetisL2") == "WWW.AMAZON"
    assert merchant_name("Revolut**5725*            SIR JOHN RD0") == "Revolut"
    assert merchant_name("PAYPAL *DECATHLONPT      tr. Monte d26 (-)") == "PAYPAL DECATHLONPT"
    assert merchant_name("QUEIJO SANTA QUITERICALDAS DA RAINHA") == "QUEIJO SANTA QUITERI"


def test_cofidis_parse_signs_and_skips():
    content = cofidis_file()
    assert isinstance(detect_importer(content, "x.xlsx"), CofidisImporter)
    parsed = CofidisImporter().parse(content, "x.xlsx")
    got = [(r.date.isoformat(), r.amount, r.bank_type, r.description) for r in parsed.rows]
    assert got == [
        ("2026-12-16", -10000, "Compra", "CONTINENTE"),
        ("2026-12-06", -100000, "Compra", "Revolut"),
        ("2026-12-05", -1192, "Compra", "SUP FACULDAD SABORES"),
        ("2026-12-04", 107816, "Pagamento", "Pagamento Cofidis"),
        ("2026-11-29", -525, "Compra", "WWW.AMAZON"),
        ("2026-11-12", 11900, "Anulação", "PAYPAL DECATHLONPT"),
        ("2026-10-15", 3274, "CashBack", "CashBack Cofidis"),
        ("2026-09-17", -4904, "Financiamento", "Financiamento Cofidis"),
        ("2026-09-16", -200, None, "Something New"),
    ]
    assert parsed.bank_account == "Cofidis cartão"
    assert "Something New" in parsed.warnings[0]


def test_cofidis_upload_stages_into_chosen_account(client):
    with client.app.state.session_factory() as session:
        card = Account(name="Cofidis", type="credit_card", purpose="daily", opening_balance=0)
        session.add(card)
        session.commit()
        card_id = card.id
    files = {"file": ("cofidis.xlsx", cofidis_file(), "application/octet-stream")}
    r = client.post(
        "/imports", files=files, data={"account_id": card_id}, follow_redirects=False
    )
    assert r.status_code == 303
    with client.app.state.session_factory() as session:
        rows = session.scalars(select(StagedRow)).all()
        assert len(rows) == 9 and {r.account_id for r in rows} == {card_id}
    # same file again: nothing new, and the account is remembered
    r = client.post("/imports", files=files, follow_redirects=False)
    assert r.status_code == 303
    with client.app.state.session_factory() as session:
        assert len(session.scalars(select(StagedRow)).all()) == 9
