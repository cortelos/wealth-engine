"""Application settings.

Values can be overridden with environment variables, which is mainly useful for tests:
  WEALTH_DB_PATH   path to the SQLite file (default: data/wealth.db in the current folder)
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent


def _default_db_path() -> Path:
    return Path(os.environ.get("WEALTH_DB_PATH", "data/wealth.db"))


@dataclass(frozen=True)
class Settings:
    app_name: str = "Wealth Engine"
    currency: str = "EUR"
    currency_symbol: str = "€"
    db_path: Path = field(default_factory=_default_db_path)

    @property
    def log_path(self) -> Path:
        return self.db_path.parent / "wealth-engine.log"

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.db_path.resolve().as_posix()}"


def get_settings() -> Settings:
    return Settings()
