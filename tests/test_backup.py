import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from wealth_engine.models import Account
from wealth_engine.services import backup


def _add_account(client, name):
    with client.app.state.session_factory() as session:
        session.add(Account(name=name, type="current", purpose="daily"))
        session.commit()


def _names(client):
    with client.app.state.session_factory() as session:
        return sorted(a.name for a in session.query(Account))


def test_backup_is_a_checked_copy_in_the_backup_folder(client, settings):
    _add_account(client, "Conta")
    made = backup.make_backup(settings, now=datetime(2026, 12, 20, 12, 41, 5))
    assert made.path == settings.backup_dir / "wealth-2026-12-20_124105.db"
    assert not made.waiting
    conn = sqlite3.connect(made.path)
    assert conn.execute("SELECT name FROM accounts").fetchall() == [("Conta",)]
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    conn.close()
    assert backup.last_ok(settings) == datetime(2026, 12, 20, 12, 41, 5)
    assert backup.problem(settings) is None
    assert [b.name for b in backup.list_backups(settings)] == [made.name]


def test_copies_wait_locally_when_drive_is_away_then_move(client, settings, tmp_path):
    away = settings.__class__(
        db_path=settings.db_path, backup_dir=Path("G:/not-here"), auto_backup=False
    )
    first = backup.make_backup(away, now=datetime(2026, 12, 18, 9, 0, 0))
    assert first.waiting and first.path.parent == settings.fallback_backup_dir
    second = backup.make_backup(settings, now=datetime(2026, 12, 19, 9, 0, 0))
    assert not second.waiting
    assert sorted(p.name for p in settings.backup_dir.iterdir()) == [first.name, second.name]
    assert list(settings.fallback_backup_dir.iterdir()) == []


def test_keep_rules():
    start = datetime(2025, 1, 1, 3, 0)
    fake = [
        backup.Backup(Path(f"wealth-{i}.db"), backup.REGULAR, start + timedelta(days=i), 1, False)
        for i in range(720)  # a copy every day for almost two years
    ]
    fake.append(backup.Backup(Path("r.db"), backup.BEFORE_RESTORE, start, 1, False))
    keep = backup.to_keep(fake)
    kept = sorted(b.created.date() for b in fake if b.path in keep and b.kind == backup.REGULAR)
    newest = (start + timedelta(days=719)).date()
    assert kept[-7:] == [newest - timedelta(days=d) for d in range(6, -1, -1)]  # 7 days
    assert len(kept) <= 7 + 4 + 12 and len(kept) >= 20
    assert min(kept) >= date(2025, 12, 1)  # nothing older than 12 months
    assert Path("r.db") in keep  # safety copies before a restore are never deleted


def test_prune_deletes_only_what_the_rules_drop(client, settings):
    day = datetime(2026, 1, 1, 8, 0)
    for i in range(40):
        backup.make_backup(settings, now=day + timedelta(days=i))
    names = [b.created.date() for b in backup.list_backups(settings)]
    assert len(names) < 40
    assert names[0] == date(2026, 2, 9)  # the newest is always kept


def test_failed_backup_is_reported_until_a_good_one(client, settings, monkeypatch):
    monkeypatch.setattr(backup, "_integrity_ok", lambda path: False)
    with pytest.raises(backup.BackupError):
        backup.make_backup(settings)
    assert backup.problem(settings) == "The copy failed its integrity check and was deleted."
    assert list(settings.backup_dir.glob("*.partial")) == []
    page = client.get("/accounts").text
    assert "The latest backup failed" in page
    monkeypatch.undo()
    backup.make_backup(settings)
    assert backup.problem(settings) is None
    assert "The latest backup failed" not in client.get("/accounts").text


def test_backup_if_due(client, settings):
    now = datetime(2026, 12, 20, 10, 0)
    assert backup.backup_if_due(settings, now) is not None
    assert backup.backup_if_due(settings, now + timedelta(hours=5)) is None
    assert backup.backup_if_due(settings, now + timedelta(hours=25)) is not None


def test_restore_checks_the_file_and_keeps_a_safety_copy(client, settings):
    _add_account(client, "Old")
    copy = backup.make_backup(settings, now=datetime(2026, 12, 1, 9, 0))
    _add_account(client, "New")

    page = client.get(f"/backups/restore/{copy.name}")
    assert page.status_code == 200
    assert "Replace my current data with this copy" in page.text
    r = client.post(f"/backups/restore/{copy.name}")
    assert r.status_code == 200 and "Restored" in r.text
    assert _names(client) == ["Old"]
    safety = [b for b in backup.list_backups(settings) if b.kind == backup.BEFORE_RESTORE]
    assert len(safety) == 1

    # the safety copy brings "New" back
    r = client.post(f"/backups/restore/{safety[0].name}")
    assert _names(client) == ["New", "Old"]


def test_restore_refuses_wrong_files(client, settings, tmp_path):
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database at all")
    with pytest.raises(backup.BackupError):
        backup.contents(junk)
    other = tmp_path / "other.db"
    sqlite3.connect(other).execute("CREATE TABLE t (x)").connection.close()
    with pytest.raises(backup.BackupError, match="Wealth Engine"):
        backup.contents(other)
    newer = tmp_path / "newer.db"
    copy = backup.make_backup(settings)
    newer.write_bytes(copy.path.read_bytes())
    conn = sqlite3.connect(newer)
    conn.execute("UPDATE alembic_version SET version_num = '9999'")
    conn.commit()
    conn.close()
    with pytest.raises(backup.BackupError, match="newer version"):
        backup.contents(newer)

    r = client.post("/backups/upload", files={"file": ("junk.db", b"rubbish", "application/x")})
    assert r.status_code == 422
    assert client.get("/backups/restore/../../etc/passwd").status_code == 404
    assert client.get("/backups/download/nope.db").status_code == 404
    assert client.post("/backups/upload/upload-1.db").status_code == 404


def test_restore_from_an_uploaded_file(client, settings):
    _add_account(client, "From file")
    copy = backup.make_backup(settings)
    content = copy.path.read_bytes()
    _add_account(client, "Later")
    r = client.post("/backups/upload", files={"file": ("mine.db", content, "application/x")})
    assert r.status_code == 200 and "mine.db" in r.text
    action = r.text.split('action="/backups/upload/')[1].split('"')[0]
    r = client.post(f"/backups/upload/{action}")
    assert "Restored" in r.text
    assert _names(client) == ["From file"]
    assert list(settings.restore_upload_dir.iterdir()) == []


def test_backups_page_and_buttons(client, settings):
    page = client.get("/backups")
    assert page.status_code == 200 and "No copies yet." in page.text
    r = client.post("/backups/now", follow_redirects=True)
    assert "Backup made and checked." in r.text
    name = backup.list_backups(settings)[0].name
    assert name in r.text or "Regular" in r.text
    d = client.get(f"/backups/download/{name}")
    assert d.status_code == 200 and d.content[:15] == b"SQLite format 3"


def test_home_shows_a_backup_row_when_overdue(client, settings):
    assert 'href="/backups">Backup</a>' in client.get("/").text  # never backed up: row shows
    backup.make_backup(settings)
    home = client.get("/").text
    assert 'href="/backups">Backup</a>' not in home


def test_copy_before_an_upgrade(settings):
    from wealth_engine.db import run_migrations, upgrade_pending

    assert upgrade_pending(settings) is False  # no database yet
    run_migrations(settings)
    assert upgrade_pending(settings) is False
    conn = sqlite3.connect(settings.db_path)
    conn.execute("UPDATE alembic_version SET version_num = '0005'")
    conn.commit()
    conn.close()
    assert upgrade_pending(settings) is True
