"""Database backups and restore.

A backup is a complete copy of the SQLite database made with SQLite's own backup function, so
it's safe while the app is running. Each copy is checked (PRAGMA integrity_check) before it
counts. Copies go to Google Drive (settings.backup_dir); when that folder can't be reached they
wait in data/backups and move to Drive after the next good backup.

The app never runs on the copy in Drive: SQLite must not live in a synced folder.
"""

import json
import logging
import re
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from alembic.script import ScriptDirectory

from wealth_engine.config import PACKAGE_DIR, Settings
from wealth_engine.i18n import N_

log = logging.getLogger("wealth_engine.backup")

# Regular copies follow the keep rules; the others are kept as described.
REGULAR = "wealth"  # automatic and "Back up now"
BEFORE_UPGRADE = "before-upgrade"  # the last KEEP_UPGRADE are kept
BEFORE_RESTORE = "before-restore"  # never deleted automatically
BEFORE_CHANGE = "before-change"  # before deleting or merging categories; last KEEP_UPGRADE kept
PREFIXES = (REGULAR, BEFORE_UPGRADE, BEFORE_RESTORE, BEFORE_CHANGE)
NAME = re.compile(
    r"^(wealth|before-upgrade|before-restore|before-change)-(\d{4}-\d{2}-\d{2}_\d{6})\.db$"
)
STAMP = "%Y-%m-%d_%H%M%S"

KEEP_DAILY, KEEP_WEEKLY, KEEP_MONTHLY = 7, 4, 12
KEEP_UPGRADE = 5
AUTO_EVERY = timedelta(hours=24)
REQUIRED_TABLES = {"alembic_version", "accounts", "transactions"}


class BackupError(Exception):
    """A backup or restore that could not be done; the message is shown to the person."""


@dataclass
class Backup:
    path: Path
    kind: str  # one of PREFIXES
    created: datetime
    size: int
    waiting: bool  # still in data/backups, not yet in Drive

    @property
    def name(self) -> str:
        return self.path.name


@dataclass
class Contents:
    """What a database file holds, to compare before a restore."""

    accounts: int
    transactions: int
    latest: date | None
    revision: str | None


# --- where copies go -------------------------------------------------------------------------


def drive_dir(settings: Settings) -> Path | None:
    """The Drive folder if it can be reached (created if needed), else None."""
    target = settings.backup_dir
    if not target.is_absolute():  # e.g. the Windows default on another system
        return None
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return target if target.is_dir() else None


def _target_dir(settings: Settings) -> tuple[Path, bool]:
    target = drive_dir(settings)
    if target is not None:
        return target, False
    settings.fallback_backup_dir.mkdir(parents=True, exist_ok=True)
    return settings.fallback_backup_dir, True


def _folders(settings: Settings) -> list[tuple[Path, bool]]:
    folders = []
    target = drive_dir(settings)
    if target is not None:
        folders.append((target, False))
    if settings.fallback_backup_dir.is_dir():
        folders.append((settings.fallback_backup_dir, True))
    return folders


# --- status (kept outside the database, so a restore doesn't change it) -----------------------


def read_status(settings: Settings) -> dict:
    try:
        return json.loads(settings.backup_status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_status(settings: Settings, **changes) -> None:
    status = read_status(settings) | changes
    settings.backup_status_path.parent.mkdir(parents=True, exist_ok=True)
    settings.backup_status_path.write_text(json.dumps(status, indent=2), encoding="utf-8")


def last_ok(settings: Settings) -> datetime | None:
    value = read_status(settings).get("last_ok")
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def problem(settings: Settings) -> str | None:
    """The reason the latest backup failed, while no good backup has been made since."""
    status = read_status(settings)
    error, error_at, ok = (
        status.get("last_error"),
        status.get("last_error_at"),
        status.get("last_ok"),
    )
    if error and error_at and (not ok or error_at > ok):
        return error
    return None


# --- making a copy ---------------------------------------------------------------------------


def _copy_db(source: Path, target: Path, journal_delete: bool = True) -> None:
    src = sqlite3.connect(source)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
            if journal_delete:  # a backup file is one self-contained file, no -wal/-shm
                dst.execute("PRAGMA journal_mode=DELETE")
        finally:
            dst.close()
    finally:
        src.close()


def _integrity_ok(path: Path) -> bool:
    try:
        conn = sqlite3.connect(path)
        try:
            return conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return False


def make_backup(settings: Settings, kind: str = REGULAR, now: datetime | None = None) -> Backup:
    """Copy the database, check the copy and apply the keep rules. Raises BackupError."""
    assert kind in PREFIXES
    now = now or datetime.now()
    if not settings.db_path.exists():
        raise BackupError(N_("There is no database to back up yet."))
    try:
        folder, waiting = _target_dir(settings)
        final = folder / f"{kind}-{now.strftime(STAMP)}.db"
        while final.exists():  # two copies in the same second never overwrite each other
            now += timedelta(seconds=1)
            final = folder / f"{kind}-{now.strftime(STAMP)}.db"
        partial = final.with_suffix(".partial")
        _copy_db(settings.db_path, partial)
        if not _integrity_ok(partial):
            partial.unlink(missing_ok=True)
            raise BackupError(N_("The copy failed its integrity check and was deleted."))
        partial.replace(final)
    except BackupError as exc:
        _failed(settings, str(exc))
        raise
    except (OSError, sqlite3.Error) as exc:
        _failed(settings, f"Couldn't write the backup: {exc}")
        raise BackupError(f"Couldn't write the backup: {exc}") from exc
    backup = Backup(final, kind, now, final.stat().st_size, waiting)
    _write_status(settings, last_ok=now.isoformat(timespec="seconds"), last_file=str(final))
    log.info("Backup %s (%s bytes)%s", final, backup.size, " in data/backups" if waiting else "")
    if not waiting:
        _move_waiting(settings, folder)
    prune(settings)
    return backup


def _failed(settings: Settings, message: str) -> None:
    log.error("Backup failed: %s", message)
    _write_status(
        settings, last_error=message, last_error_at=datetime.now().isoformat(timespec="seconds")
    )


def _move_waiting(settings: Settings, drive: Path) -> None:
    """Copies made while Drive was away move to Drive once it's back."""
    for backup in _scan(settings.fallback_backup_dir, waiting=True):
        try:
            shutil.move(str(backup.path), drive / backup.name)
        except OSError as exc:
            log.warning("Couldn't move %s to %s: %s", backup.path, drive, exc)


def backup_if_due(settings: Settings, now: datetime | None = None) -> Backup | None:
    """The automatic backup: only when the last good one is older than a day."""
    now = now or datetime.now()
    last = last_ok(settings)
    if last is not None and now - last < AUTO_EVERY:
        return None
    try:
        return make_backup(settings, REGULAR, now)
    except BackupError:
        return None  # already logged and shown on every page


# --- listing and keep rules ------------------------------------------------------------------


def _scan(folder: Path, waiting: bool) -> list[Backup]:
    if not folder.is_dir():
        return []
    found = []
    for path in folder.iterdir():
        m = NAME.match(path.name)
        if m and path.is_file():
            created = datetime.strptime(m.group(2), STAMP)
            found.append(Backup(path, m.group(1), created, path.stat().st_size, waiting))
    return found


def list_backups(settings: Settings) -> list[Backup]:
    """Every copy in Drive and in data/backups, newest first."""
    found = [b for folder, waiting in _folders(settings) for b in _scan(folder, waiting)]
    return sorted(found, key=lambda b: b.created, reverse=True)


def find_backup(settings: Settings, name: str) -> Backup | None:
    if not NAME.match(name):
        return None
    return next((b for b in list_backups(settings) if b.name == name), None)


def to_keep(backups: list[Backup]) -> set[Path]:
    """The newest copy of each of the last 7 days, 4 weeks and 12 months that have copies."""
    regular = sorted((b for b in backups if b.kind == REGULAR), key=lambda b: b.created)
    keep: set[Path] = set()
    for key, count in (
        (lambda d: d.date(), KEEP_DAILY),
        (lambda d: d.isocalendar()[:2], KEEP_WEEKLY),
        (lambda d: (d.year, d.month), KEEP_MONTHLY),
    ):
        newest: dict = {}
        for b in regular:  # oldest first, so the last one seen per period is its newest
            newest[key(b.created)] = b
        for period in sorted(newest, reverse=True)[:count]:
            keep.add(newest[period].path)
    for kind in (BEFORE_UPGRADE, BEFORE_CHANGE):
        copies = sorted((b for b in backups if b.kind == kind), key=lambda b: b.created)
        keep.update(b.path for b in copies[-KEEP_UPGRADE:])
    keep.update(b.path for b in backups if b.kind == BEFORE_RESTORE)
    return keep


def prune(settings: Settings) -> list[Path]:
    """Delete the copies the keep rules don't need. Only called after a good backup."""
    backups = list_backups(settings)
    keep = to_keep(backups)
    deleted = []
    for b in backups:
        if b.path not in keep:
            try:
                b.path.unlink()
                deleted.append(b.path)
            except OSError as exc:
                log.warning("Couldn't delete old backup %s: %s", b.path, exc)
    if deleted:
        log.info("Deleted %s old backups", len(deleted))
    return deleted


# --- restore ---------------------------------------------------------------------------------


def known_revisions() -> set[str]:
    script = ScriptDirectory(str(PACKAGE_DIR / "migrations"))
    return {rev.revision for rev in script.walk_revisions()}


def contents(path: Path) -> Contents:
    """Check that a file is a healthy Wealth Engine database this version can open."""
    if not _integrity_ok(path):
        raise BackupError(N_("This file isn't a healthy SQLite database."))
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED_TABLES <= tables:
            raise BackupError(N_("This file isn't a Wealth Engine database."))
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        revision = row[0] if row else None
        accounts = conn.execute("SELECT count(*) FROM accounts").fetchone()[0]
        transactions = conn.execute("SELECT count(*) FROM transactions").fetchone()[0]
        latest = conn.execute("SELECT max(date) FROM transactions").fetchone()[0]
    except sqlite3.Error as exc:
        raise BackupError(f"Couldn't read this database: {exc}") from exc
    finally:
        conn.close()
    if revision is not None and revision not in known_revisions():
        raise BackupError(
            N_("This copy comes from a newer version of the app. Update the app first.")
        )
    return Contents(
        accounts, transactions, date.fromisoformat(latest) if latest else None, revision
    )


def restore(settings: Settings, source: Path, engine=None) -> Backup:
    """Replace the database with `source`, after a safety copy of the current data.

    Returns the safety copy. The caller runs the migrations afterwards (for older copies)."""
    contents(source)  # refuses wrong, broken or newer files before anything changes
    safety = make_backup(settings, BEFORE_RESTORE)
    if engine is not None:
        engine.dispose()  # close pooled connections; new ones open on the restored data
    try:
        _copy_db(source, settings.db_path, journal_delete=False)
    except (OSError, sqlite3.Error) as exc:
        raise BackupError(f"Couldn't restore: {exc}. Your data is in {safety.name}.") from exc
    log.info("Restored %s (safety copy %s)", source, safety.path)
    return safety
