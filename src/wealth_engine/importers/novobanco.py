"""Novo Banco: "Consulta de Saldos e Movimentos" export (Excel 2003 XML, saved as .xls).

Layout: a few header lines (Conta, Moeda, Data, Contabilístico, ...), then a table with
Data Operação | Data Valor | Tipo | Descrição | Débito | Crédito | Saldo Controlo.
Débito is negative, Crédito positive, and "-" means empty.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from defusedxml import ElementTree

from wealth_engine.importers.base import BankImporter, BankRow, ImportFormatError, ParsedFile

SS = "{urn:schemas-microsoft-com:office:spreadsheet}"
HEADER = ["Data Operação", "Data Valor", "Tipo", "Descrição", "Débito", "Crédito"]


def _cells(row) -> list[str | None]:
    """Cell values of a SpreadsheetML row, honouring ss:Index gaps."""
    values: list[str | None] = []
    for cell in row.findall(f"{SS}Cell"):
        index = cell.get(f"{SS}Index")
        if index:
            while len(values) < int(index) - 1:
                values.append(None)
        data = cell.find(f"{SS}Data")
        values.append(data.text.strip() if data is not None and data.text else None)
    return values


def _cents(text: str | None) -> int | None:
    if text is None or text.strip() in ("", "-"):
        return None
    try:
        return int((Decimal(text.strip()) * 100).to_integral_value())
    except InvalidOperation as exc:
        raise ImportFormatError(f"Not a number: {text!r}") from exc


def _date(text: str | None) -> date | None:
    if not text:
        return None
    return datetime.fromisoformat(text[:19]).date()


class NovoBancoImporter(BankImporter):
    key = "novobanco"
    name = "Novo Banco (Excel export)"
    extensions = (".xls", ".xml")

    def detect(self, content: bytes, filename: str) -> bool:
        head = content[:4000]
        return b"urn:schemas-microsoft-com:office:spreadsheet" in head and (
            b"ConsultaSaldosMovimentos" in head or b"Data Opera" in content[:20000]
        )

    def parse(self, content: bytes, filename: str) -> ParsedFile:
        try:
            root = ElementTree.fromstring(content)
        except Exception as exc:  # defusedxml raises several error types
            raise ImportFormatError(f"Could not read the Excel XML file: {exc}") from exc

        parsed = ParsedFile(rows=[])
        header_seen = False
        for row in root.iter(f"{SS}Row"):
            cells = _cells(row)
            if not any(cells):
                continue
            if not header_seen:
                label = (cells[0] or "").rstrip(":")
                value = cells[1] if len(cells) > 1 else None
                if label == "Conta":
                    parsed.bank_account = value
                elif label == "Data" and value:
                    parsed.bank_balance_date = _date(value)
                elif label == "Contabilístico":
                    parsed.bank_balance = _cents(value)
                elif [c for c in cells[: len(HEADER)]] == HEADER:
                    header_seen = True
                continue
            cells += [None] * (7 - len(cells))
            op_date, value_date, kind, description, debit, credit, balance = cells[:7]
            if not op_date:
                continue
            amount = (_cents(credit) or 0) + (_cents(debit) or 0)
            if (_cents(debit) or 0) > 0:  # some exports show debits as positive numbers
                amount = (_cents(credit) or 0) - (_cents(debit) or 0)
            parsed.rows.append(
                BankRow(
                    date=_date(op_date),
                    value_date=_date(value_date),
                    bank_type=kind,
                    description=" ".join((description or "").split()),
                    amount=amount,
                    balance_after=_cents(balance),
                )
            )
        if not header_seen:
            raise ImportFormatError(
                "This doesn't look like a Novo Banco movements export: the table header "
                "(Data Operação, Data Valor, Tipo, Descrição, Débito, Crédito) was not found."
            )
        return parsed
