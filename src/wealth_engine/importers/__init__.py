"""Bank file importers. Add new banks to REGISTRY."""

from wealth_engine.importers.base import BankImporter, ImportFormatError
from wealth_engine.importers.cofidis import CofidisImporter
from wealth_engine.importers.edenred import EdenredImporter
from wealth_engine.importers.novobanco import NovoBancoImporter
from wealth_engine.importers.revolut import RevolutImporter

REGISTRY: dict[str, BankImporter] = {
    imp.key: imp
    for imp in [NovoBancoImporter(), CofidisImporter(), EdenredImporter(), RevolutImporter()]
}


def detect_importer(content: bytes, filename: str) -> BankImporter | None:
    for importer in REGISTRY.values():
        if importer.detect(content, filename):
            return importer
    return None


__all__ = ["REGISTRY", "BankImporter", "ImportFormatError", "detect_importer"]
