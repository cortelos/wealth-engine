"""Cofidis credit card: movements export (.xlsx).

One sheet with DESCRITIVO | DATA REALIZACAO | MONTANTE EM EUROS. Every amount is positive;
the kind of movement is in the description:

- "COMP. Cart. 530X/00 - MERCHANT   location"   purchase (money out)
- "Anulação CRED. Cart. ... - MERCHANT ... (-)" refund (money in)
- "Pagamento Confirmado"                        payment into the card (money in)
- "CashBack"                                    cashback (money in)
- "Financiamento"                               financing charge (money out)
- "Emissão Extrato"                             statement issued: not a movement, skipped
- "Alterações Financeiras" with 0               skipped
"""

import io
import re
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from defusedxml import ElementTree

from wealth_engine.importers.base import BankImporter, BankRow, ImportFormatError, ParsedFile

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
HEADER = ["DESCRITIVO", "DATA REALIZACAO", "MONTANTE EM EUROS"]
CARD_LABEL = "Cofidis cartão"

_CARD_LINE = re.compile(
    r"^(?P<kind>COMP\.|Anula\w*\s+CRED\.)\s*Cart\.\s*\S+\s*-\s*(?P<rest>.*)$", re.I
)
_ORDER_ID = re.compile(r"\*+\w*\d\w*\**|\*+")  # "AMAZON*W35TW7OT5", "Revolut**5725*"
_NAME_WIDTH = 20  # the merchant name field; the town follows straight after it

SKIP = ("emissao extrato", "alteracoes financeiras")
MONEY_IN = {"pagamento confirmado": "Pagamento", "cashback": "CashBack"}
MONEY_OUT = {"financiamento": "Financiamento"}


def _plain(text: str) -> str:
    table = str.maketrans("áàâãéêíóôõúçÁÀÂÃÉÊÍÓÔÕÚÇ", "aaaaeeiooouc" + "AAAAEEIOOOUC")
    return " ".join(text.translate(table).lower().split())


def merchant_name(rest: str) -> str:
    """'WWW.AMAZON*W35TW7OT5     rue plaetisL2' -> 'WWW.AMAZON'; drops the town and ids."""
    rest = rest.replace("(-)", "").rstrip()
    parts = re.split(r"\s{3,}", rest, maxsplit=1)
    name = parts[0] if len(parts) > 1 else rest[:_NAME_WIDTH]
    name = _ORDER_ID.sub(" ", name).replace("*", " ")
    return " ".join(name.split()) or rest.strip()


def _shared_strings(z: zipfile.ZipFile) -> list[str]:
    try:
        root = ElementTree.fromstring(z.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    return ["".join(t.text or "" for t in si.iter(f"{NS}t")) for si in root.findall(f"{NS}si")]


def _sheet_rows(content: bytes) -> list[list[str]]:
    try:
        z = zipfile.ZipFile(io.BytesIO(content))
        strings = _shared_strings(z)
        sheet = next(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))
        root = ElementTree.fromstring(z.read(sheet))
    except (zipfile.BadZipFile, StopIteration, KeyError) as exc:
        raise ImportFormatError(f"Could not read the Excel file: {exc}") from exc
    except Exception as exc:  # defusedxml raises several error types
        raise ImportFormatError(f"Could not read the Excel file: {exc}") from exc
    rows = []
    for row in root.iter(f"{NS}row"):
        values: list[str] = []
        for cell in row.findall(f"{NS}c"):
            col = re.match(r"[A-Z]+", cell.get("r", "")).group(0) if cell.get("r") else None
            if col:  # honour gaps (A, C -> "", "", value)
                index = 0
                for ch in col:
                    index = index * 26 + ord(ch) - 64
                while len(values) < index - 1:
                    values.append("")
            v = cell.find(f"{NS}v")
            text = v.text if v is not None and v.text else ""
            if cell.get("t") == "s" and text:
                text = strings[int(text)]
            elif cell.get("t") == "inlineStr":
                text = "".join(t.text or "" for t in cell.iter(f"{NS}t"))
            values.append(text.strip())
        rows.append(values)
    return rows


def _date(text: str) -> date:
    text = text.strip()
    try:
        if re.fullmatch(r"\d+(\.\d+)?", text):  # Excel serial day number
            return date(1899, 12, 30) + timedelta(days=int(float(text)))
        if re.fullmatch(r"\d{2}[-/]\d{2}[-/]\d{4}", text):
            return datetime.strptime(text.replace("/", "-"), "%d-%m-%Y").date()
        return datetime.fromisoformat(text[:10]).date()
    except ValueError as exc:
        raise ImportFormatError(f"Not a date: {text!r}") from exc


def _cents(text: str) -> int:
    text = text.strip().replace("€", "").replace(" ", "")
    if "," in text:  # 1.234,56
        text = text.replace(".", "").replace(",", ".")
    try:
        return int((Decimal(text) * 100).to_integral_value())
    except InvalidOperation as exc:
        raise ImportFormatError(f"Not a number: {text!r}") from exc


class CofidisImporter(BankImporter):
    key = "cofidis"
    name = "Cofidis credit card (Excel export)"
    extensions = (".xlsx",)

    def detect(self, content: bytes, filename: str) -> bool:
        if not content.startswith(b"PK"):
            return False
        try:
            z = zipfile.ZipFile(io.BytesIO(content))
            text = z.read("xl/sharedStrings.xml")
        except Exception:
            return False
        return b"DESCRITIVO" in text and b"MONTANTE EM EUROS" in text

    def parse(self, content: bytes, filename: str) -> ParsedFile:
        rows = _sheet_rows(content)
        start = next((i for i, r in enumerate(rows) if r[:3] == HEADER), None)
        if start is None:
            raise ImportFormatError(
                "This doesn't look like a Cofidis export: the header "
                "(DESCRITIVO, DATA REALIZACAO, MONTANTE EM EUROS) was not found."
            )
        parsed = ParsedFile(rows=[], bank_account=CARD_LABEL)
        unknown: set[str] = set()
        for cells in rows[start + 1 :]:
            cells = (cells + ["", "", ""])[:3]
            text, day, money = cells
            if not text and not day:
                continue
            amount = abs(_cents(money or "0"))
            plain = _plain(text)
            if amount == 0 or plain.startswith(SKIP):
                continue
            card = _CARD_LINE.match(text.strip())
            if card:
                refund = card.group("kind").lower().startswith("anula")
                description = merchant_name(card.group("rest"))
                kind, sign = ("Anulação", 1) if refund else ("Compra", -1)
            elif plain in MONEY_IN:
                kind = MONEY_IN[plain]
                description, sign = f"{kind} Cofidis", 1
            elif plain in MONEY_OUT:
                kind = MONEY_OUT[plain]
                description, sign = f"{kind} Cofidis", -1
            else:  # something new: treat it as a charge and say so
                description, kind, sign = " ".join(text.split()), None, -1
                unknown.add(" ".join(text.split()))
            parsed.rows.append(
                BankRow(
                    date=_date(day), amount=sign * amount, description=description, bank_type=kind
                )
            )
        if unknown:
            parsed.warnings.append(
                "Lines of an unknown kind were imported as money out, please check them: "
                + ", ".join(sorted(unknown))
            )
        return parsed
