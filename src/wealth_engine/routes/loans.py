"""Mortgage installments: preview and switch on the interest / capital split."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services import backup, loans

router = APIRouter(prefix="/loans")


@router.get("/split", response_class=HTMLResponse)
def split_preview(request: Request, done: int | None = None):
    with request.app.state.session_factory() as session:
        rows = loans.payments(session)
        todo = [p for p in rows if p.state in (loans.NEW, loans.UPDATE)]
        context = base_context(request, "accounts") | {
            "rows": sorted(rows, key=lambda p: (p.tx.date, p.loan.name), reverse=True),
            "todo": len(todo),
            "enabled": loans.enabled(session),
            "done": done,
            "interest": sum(p.interest or 0 for p in rows if p.capital and p.state != loans.ODD),
            "capital": sum(p.capital or 0 for p in rows if p.capital and p.state != loans.ODD),
            "states": {
                state: sum(1 for p in rows if p.state == state)
                for state in (loans.NEW, loans.UPDATE, loans.DONE, loans.WAITING, loans.ODD)
            },
        }
        return templates.TemplateResponse(request, "loans/split.html", context)


@router.post("/split")
def split_apply(request: Request):
    settings = request.app.state.settings
    try:  # a copy of the data as it was, in case the result isn't what you expected
        backup.make_backup(settings, backup.BEFORE_UPGRADE)
    except backup.BackupError:
        pass  # logged, and shown on every page; the split can still be undone from a backup
    with request.app.state.session_factory() as session:
        loans.switch_on(session)
        session.flush()
        count = loans.apply(session, loans.payments(session))
        session.commit()
    return RedirectResponse(f"/loans/split?done={count}", status_code=303)
