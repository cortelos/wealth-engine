"""Application settings.

Values can be overridden with environment variables, which is mainly useful for tests:
  WEALTH_DB_PATH      path to the SQLite file (default: data/wealth.db in the current folder)
  WEALTH_BACKUP_DIR   folder for database backups (default: the Google Drive folder below)
  WEALTH_AUTO_BACKUP  set to 0 to turn off the automatic daily backups
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent


def _default_db_path() -> Path:
    return Path(os.environ.get("WEALTH_DB_PATH", "data/wealth.db"))


DEFAULT_BACKUP_DIR = r"G:\O meu disco\Backups\Wealth Engine"


def _default_backup_dir() -> Path:
    return Path(os.environ.get("WEALTH_BACKUP_DIR", DEFAULT_BACKUP_DIR))


def _default_auto_backup() -> bool:
    return os.environ.get("WEALTH_AUTO_BACKUP", "1") != "0"


@dataclass(frozen=True)
class Settings:
    app_name: str = "Wealth Engine"
    currency: str = "EUR"
    currency_symbol: str = "€"
    db_path: Path = field(default_factory=_default_db_path)
    # Backups go to Google Drive; if it isn't available they wait in data/backups.
    backup_dir: Path = field(default_factory=_default_backup_dir)
    auto_backup: bool = field(default_factory=_default_auto_backup)

    @property
    def log_path(self) -> Path:
        return self.db_path.parent / "wealth-engine.log"

    @property
    def fallback_backup_dir(self) -> Path:
        return self.db_path.parent / "backups"

    @property
    def backup_status_path(self) -> Path:
        return self.db_path.parent / "backup-status.json"

    @property
    def restore_upload_dir(self) -> Path:
        return self.db_path.parent / "restore-uploads"

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.db_path.resolve().as_posix()}"


def get_settings() -> Settings:
    return Settings()
