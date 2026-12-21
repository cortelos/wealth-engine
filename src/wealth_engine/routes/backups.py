"""Backups page: back up now, download, and restore a copy (from the list or a file)."""

import re
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy import func, select

from wealth_engine.db import run_migrations
from wealth_engine.i18n import N_, _, gettext
from wealth_engine.models import Account, Transaction
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services import backup

router = APIRouter(prefix="/backups")

MAX_UPLOAD = 500 * 1024 * 1024
UPLOAD_NAME = re.compile(r"^upload-\d{8}-\d{6}\.db$")
KIND_LABELS = {
    backup.REGULAR: N_("Regular"),
    backup.BEFORE_UPGRADE: N_("Before an upgrade"),
    backup.BEFORE_RESTORE: N_("Before a restore"),
    backup.BEFORE_CHANGE: N_("Before a category change"),
}


def _settings(request: Request):
    return request.app.state.settings


def _current(request: Request) -> backup.Contents:
    with request.app.state.session_factory() as session:
        return backup.Contents(
            accounts=session.scalar(select(func.count()).select_from(Account)) or 0,
            transactions=session.scalar(select(func.count()).select_from(Transaction)) or 0,
            latest=session.scalar(select(func.max(Transaction.date))),
            revision=None,
        )


def _page(request: Request, message: str | None = None, error: str | None = None, status=200):
    settings = _settings(request)
    drive = backup.drive_dir(settings)
    context = {
        **base_context(request, "settings"),
        "backups": backup.list_backups(settings),
        "last_ok": backup.last_ok(settings),
        "problem": backup.problem(settings),
        "drive": drive,
        "folder": settings.backup_dir,
        "fallback": settings.fallback_backup_dir,
        "kind_labels": KIND_LABELS,
        "message": message,
        "error": error,
    }
    return templates.TemplateResponse(request, "backups/index.html", context, status_code=status)


@router.get("", response_class=HTMLResponse)
def index(request: Request, done: str = ""):
    message = None
    if done == "backup":
        message = _("Backup made and checked.")
    return _page(request, message)


@router.post("/now")
def backup_now(request: Request):
    try:
        backup.make_backup(_settings(request))
    except backup.BackupError as exc:
        return _page(request, error=gettext(str(exc)), status=500)
    return RedirectResponse("/backups?done=backup", status_code=303)


@router.get("/download/{name}")
def download(request: Request, name: str):
    found = backup.find_backup(_settings(request), name)
    if found is None:
        raise HTTPException(404)
    return FileResponse(found.path, filename=found.name, media_type="application/octet-stream")


def _confirm(request: Request, path: Path, name: str, action: str, created=None):
    try:
        incoming = backup.contents(path)
    except backup.BackupError as exc:
        return _page(request, error=gettext(str(exc)), status=422)
    context = {
        **base_context(request, "settings"),
        "name": name,
        "created": created,
        "action": action,
        "incoming": incoming,
        "current": _current(request),
    }
    return templates.TemplateResponse(request, "backups/confirm.html", context)


def _do_restore(request: Request, path: Path, name: str):
    settings = _settings(request)
    try:
        safety = backup.restore(settings, path, request.app.state.engine)
    except backup.BackupError as exc:
        return _page(request, error=gettext(str(exc)), status=422)
    run_migrations(settings)  # an older copy is brought up to date
    request.app.state.engine.dispose()
    note = _(
        "Restored %(name)s. Your data from before is kept in %(safety)s.",
        name=name,
        safety=safety.name,
    )
    return _page(request, message=note)


@router.get("/restore/{name}", response_class=HTMLResponse)
def confirm_restore(request: Request, name: str):
    found = backup.find_backup(_settings(request), name)
    if found is None:
        raise HTTPException(404)
    return _confirm(request, found.path, found.name, f"/backups/restore/{name}", found.created)


@router.post("/restore/{name}", response_class=HTMLResponse)
def restore(request: Request, name: str):
    found = backup.find_backup(_settings(request), name)
    if found is None:
        raise HTTPException(404)
    return _do_restore(request, found.path, found.name)


@router.post("/upload", response_class=HTMLResponse)
async def upload(request: Request):
    form = await request.form()
    upload_file = form.get("file")
    if not isinstance(upload_file, UploadFile) and not hasattr(upload_file, "read"):
        return _page(request, error=_("Choose a file to upload."), status=422)
    content = await upload_file.read()
    if not content:
        return _page(request, error=_("The file is empty."), status=422)
    if len(content) > MAX_UPLOAD:
        return _page(request, error=_("The file is too large."), status=422)
    folder = _settings(request).restore_upload_dir
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("upload-*.db"):  # only the latest upload is kept
        old.unlink(missing_ok=True)
    name = f"upload-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    (folder / name).write_bytes(content)
    return _confirm(request, folder / name, upload_file.filename or name, f"/backups/upload/{name}")


@router.post("/upload/{name}", response_class=HTMLResponse)
def restore_upload(request: Request, name: str):
    path = _settings(request).restore_upload_dir / name
    if not UPLOAD_NAME.match(name) or not path.is_file():
        raise HTTPException(404)
    response = _do_restore(request, path, name)
    path.unlink(missing_ok=True)
    return response
