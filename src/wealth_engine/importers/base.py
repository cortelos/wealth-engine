"""Shared pieces for bank file importers.

Each bank importer reads its own file format and returns a ParsedFile made of standard
BankRow objects. Everything after that (dedup, suggestions, review, approve) is shared.
To add a bank: write a module with a class that subclasses BankImporter and add it to
REGISTRY in importers/__init__.py.
"""

from dataclasses import dataclass, field
from datetime import date


class ImportFormatError(ValueError):
    """The file is not in the format this importer expects."""


@dataclass
class BankRow:
    date: date
    amount: int  # cents: positive is money in, negative is money out
    description: str
    value_date: date | None = None
    bank_type: str | None = None
    balance_after: int | None = None  # cents, if the bank gives a running balance


@dataclass
class ParsedFile:
    rows: list[BankRow]
    bank_account: str | None = None
    bank_balance: int | None = None  # cents
    bank_balance_date: date | None = None
    warnings: list[str] = field(default_factory=list)


class BankImporter:
    key: str = ""
    name: str = ""
    extensions: tuple[str, ...] = ()

    def detect(self, content: bytes, filename: str) -> bool:
        """Return True if this importer recognises the file."""
        raise NotImplementedError

    def parse(self, content: bytes, filename: str) -> ParsedFile:
        raise NotImplementedError
