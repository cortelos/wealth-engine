from datetime import date

from sqlalchemy import select

from wealth_engine.importers import detect_importer
from wealth_engine.importers.revolut import RevolutImporter
from wealth_engine.models import Account, RowStatus, StagedRow, Transaction
from wealth_engine.services.imports import stage_file

HEADER = (
    "Tipo,Produto,Data de início,Data de Conclusão,Descrição,Montante,Comissão,Moeda,Estado,Saldo\n"
)
D1, D2 = "2026-01-24 14:37:14", "2026-01-26 12:49:58"
LINES = [
    f"Carregamento,Atual,{D1},{D1},Carregamento de FULANO,250.00,0.00,EUR,CONCLUÍDA,250.00",
    f"Pagamento com cartão,Atual,2026-01-25 16:53:02,{D2},Loja,-23.15,0.24,EUR,CONCLUÍDA,226.61",
    f"Pagamento com cartão,Atual,2026-01-30 14:35:25,{D2},Voo,-13.49,0.00,EUR,REVERTIDA,",
    f"Pagamento com cartão,Atual,2026-01-30 14:35:43,{D2},Voo,13.49,0.00,EUR,REVERTIDA,",
    "Cobrança,Atual,2026-02-01 10:00:00,2026-02-01 10:00:00,Comissão de cartão,"
    "0.00,7.27,EUR,CONCLUÍDA,219.34",
    "REVX_TRANSFER,Atual,2026-02-02 21:40:39,2026-02-02 21:40:39,EUR → Revolut X,"
    "-200.00,0.00,EUR,CONCLUÍDA,19.34",
]
SAMPLE = (HEADER + "\n".join(LINES) + "\n").encode()


def test_revolut_parse():
    assert isinstance(detect_importer(SAMPLE, "revolut.csv"), RevolutImporter)
    parsed = RevolutImporter().parse(SAMPLE, "revolut.csv")
    got = [(r.date, r.amount, r.description) for r in parsed.rows]
    assert got == [
        (date(2026, 1, 24), 25000, "Carregamento de FULANO"),
        (date(2026, 1, 25), -2315, "Loja"),
        (date(2026, 1, 25), -24, "Comissão: Loja"),  # the fee is its own line
        (date(2026, 2, 1), -727, "Comissão: Comissão de cartão"),
        (date(2026, 2, 2), -20000, "EUR → Revolut X"),
    ]
    assert sum(r.amount for r in parsed.rows) == 1934  # matches the last balance
    assert parsed.bank_balance == 1934 and parsed.bank_balance_date == date(2026, 2, 2)
    assert any("REVERTIDA" in w for w in parsed.warnings)


def test_revolut_not_detected_for_other_csv():
    assert not RevolutImporter().detect(b"Date;Amount\n2026-01-01;1\n", "x.csv")


def test_transfer_side_a_few_days_off_is_not_duplicated(client):
    """Novo Banco line marked as a transfer creates the Revolut side on its own date;
    Revolut books it two days later and the import recognises that side."""
    with client.app.state.session_factory() as session:
        bank = Account(name="Bank", type="current", purpose="daily", opening_balance=0)
        rev = Account(name="Revolut", type="current", purpose="daily", opening_balance=0)
        session.add_all([bank, rev])
        session.flush()
        mirror = Transaction(
            account_id=rev.id,
            date=date(2026, 1, 22),
            amount=25000,
            source="transfer",
            transfer_id="t-1",
        )
        session.add_all(
            [
                Transaction(
                    account_id=bank.id,
                    date=date(2026, 1, 22),
                    amount=-25000,
                    source="import",
                    transfer_id="t-1",
                    description="TRF Revolut",
                ),
                mirror,
            ]
        )
        session.commit()
        parsed = RevolutImporter().parse(SAMPLE, "revolut.csv")
        result = stage_file(session, rev, RevolutImporter(), parsed, "revolut.csv", "h1")
        rows = session.scalars(select(StagedRow)).all()
        top_up = next(r for r in rows if r.amount == 25000)
        assert top_up.status == RowStatus.DUPLICATE and top_up.duplicate_of_id == mirror.id
        assert result.in_transactions == 1
