"""Settings: categories (create, rename, move, delete with "move to") and a link to Backups."""

from datetime import date, datetime
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from wealth_engine.i18n import N_, gettext
from wealth_engine.models import Account, Category
from wealth_engine.models.settings import AppSettings
from wealth_engine.routes.accounts import holder_names
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services import backup, report
from wealth_engine.services import categories as cats
from wealth_engine.services.loans import refresh as split_installments

router = APIRouter(prefix="/settings")

DONE = {
    "created": N_("Created %(name)s."),
    "renamed": N_("Renamed to %(name)s."),
    "moved": N_("Moved %(name)s."),
    "deleted": N_("Deleted %(name)s."),
}


@router.get("")
def settings_home():
    return RedirectResponse("/settings/categories", status_code=303)


@router.get("/general", response_class=HTMLResponse)
def general_page(request: Request, done: str = ""):
    with request.app.state.session_factory() as session:
        prefs = session.scalar(select(AppSettings).limit(1))
        context = base_context(request, "settings") | {
            "tab": "general",
            "charts_from": (prefs.charts_from if prefs else None) or "",
            "spending_from": (prefs.spending_from if prefs else None) or "",
            "portfolio_from": (prefs.portfolio_from if prefs else None) or "",
            "saved": bool(done),
        }
        return templates.TemplateResponse(request, "settings/general.html", context)


@router.post("/general")
async def save_general(request: Request):
    form = await request.form()

    def month(key: str) -> str | None:
        text = str(form.get(key, "")).strip()[:7]
        ok = len(text) == 7 and text[4] == "-" and text.replace("-", "").isdigit()
        return text if ok else None

    with request.app.state.session_factory() as session:
        prefs = session.scalar(select(AppSettings).limit(1))
        if prefs is None:
            prefs = AppSettings()
            session.add(prefs)
        prefs.charts_from = month("charts_from")
        prefs.spending_from = month("spending_from")
        prefs.portfolio_from = month("portfolio_from")
        session.commit()
    return RedirectResponse("/settings/general?done=1", status_code=303)


def _used_by(role: str | None) -> str | None:
    return str(cats.USED_BY[role]) if role in cats.USED_BY else None


@router.get("/categories", response_class=HTMLResponse)
def categories_page(request: Request, done: str = "", name: str = "", error: str = ""):
    with request.app.state.session_factory() as session:
        groups, none_count, none_last = cats.overview(session)
        context = base_context(request, "settings") | {
            "tab": "categories",
            "groups": groups,
            "none_count": none_count,
            "none_last": none_last,
            "used_by": _used_by,
            "message": gettext(DONE[done], name=name) if done in DONE else None,
            "error": error or None,
        }
        return templates.TemplateResponse(request, "settings/categories.html", context)


def _back(done: str, name: str, cat_id: int | None = None) -> RedirectResponse:
    url = "/settings/categories?" + urlencode({"done": done, "name": name})
    if cat_id:
        url += f"#cat-{cat_id}"
    return RedirectResponse(url, status_code=303)


@router.post("/categories")
async def create_category(request: Request):
    form = await request.form()
    parent = str(form.get("parent_id") or "")
    with request.app.state.session_factory() as session:
        try:
            cat = cats.create(session, str(form.get("name", "")), int(parent) if parent else None)
        except (cats.CategoryError, ValueError) as err:
            return RedirectResponse(
                "/settings/categories?" + urlencode({"error": str(err)}), status_code=303
            )
        session.commit()
        return _back("created", cat.full_name, cat.id)


def _get(session, cat_id: int) -> Category:
    cat = session.get(Category, cat_id)
    if cat is None:
        raise HTTPException(status_code=404)
    return cat


def _edit_page(request: Request, session, cat: Category, error: str | None = None, status=200):
    all_cats = session.scalars(select(Category)).all()
    groups = sorted((c for c in all_cats if c.parent_id is None), key=lambda c: c.name.lower())
    subs = sorted(
        (c for c in all_cats if c.parent_id is not None and c.id != cat.id),
        key=lambda c: c.full_name.lower(),
    )
    role = cats.role_of(cat)
    context = base_context(request, "settings") | {
        "tab": "categories",
        "cat": cat,
        "role": role,
        "locked": cats.locked(session, cat),
        "used_by": _used_by(role),
        "impact": cats.impact(session, cat),
        "groups": [g for g in groups if g.id != cat.id],
        "subs": subs,
        "error": error,
    }
    return templates.TemplateResponse(
        request, "settings/category.html", context, status_code=status
    )


@router.get("/categories/{cat_id}", response_class=HTMLResponse)
def edit_category(request: Request, cat_id: int):
    with request.app.state.session_factory() as session:
        return _edit_page(request, session, _get(session, cat_id))


@router.post("/categories/{cat_id}/rename")
async def rename_category(request: Request, cat_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        cat = _get(session, cat_id)
        try:
            cats.rename(session, cat, str(form.get("name", "")))
        except cats.CategoryError as err:
            session.rollback()
            return _edit_page(request, session, _get(session, cat_id), str(err), 400)
        session.commit()
        return _back("renamed", cat.full_name, cat.id)


@router.post("/categories/{cat_id}/move")
async def move_category(request: Request, cat_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        cat = _get(session, cat_id)
        try:
            target = int(form.get("parent_id") or 0)
            clash = cats.clash_on_move(session, cat, target) if target else None
            if clash:
                raise cats.CategoryError(
                    gettext(
                        "%(group)s already has %(name)s. To join them, use Delete below and "
                        "move its transactions to %(target)s.",
                        group=clash.parent.name,
                        name=cat.name,
                        target=clash.full_name,
                    )
                )
            cats.move(session, cat, target)
        except cats.CategoryError as err:
            session.rollback()
            return _edit_page(request, session, _get(session, cat_id), str(err), 400)
        session.flush()
        split_installments(session)  # an installment category may now sit under another group
        session.commit()
        session.refresh(cat)
        return _back("moved", cat.full_name, cat.id)


@router.post("/categories/{cat_id}/delete")
async def delete_category(request: Request, cat_id: int):
    form = await request.form()
    target = str(form.get("target_id") or "")
    with request.app.state.session_factory() as session:
        cat = _get(session, cat_id)
        name = cat.full_name
        impact = cats.impact(session, cat)
        if not cats.locked(session, cat) and (
            impact.transactions or impact.rules or impact.children
        ):
            try:  # a copy to go back to, in case the wrong target was picked
                backup.make_backup(request.app.state.settings, backup.BEFORE_CHANGE)
            except backup.BackupError:
                pass  # logged and shown on every page; the change itself is still fine
        try:
            cats.delete(session, cat, int(target) if target else None)
        except cats.CategoryError as err:
            session.rollback()
            return _edit_page(request, session, _get(session, cat_id), str(err), 400)
        session.commit()
        return _back("deleted", name)


# ---- family asset report ----


@router.get("/report", response_class=HTMLResponse)
def report_page(request: Request, done: str = "", error: str = ""):
    settings = request.app.state.settings
    with request.app.state.session_factory() as session:
        prefs = session.scalar(select(AppSettings).limit(1))
        accounts = session.scalars(
            select(Account)
            .where(Account.archived.is_(False))
            .options(selectinload(Account.institution))
            .order_by(Account.name)
        ).all()
        status = report.read_status(settings)
        path = report.folder(session) / report.FILE_NAME
        context = base_context(request, "settings") | {
            "tab": "report",
            "prefs": prefs,
            "owner": (prefs.user_name if prefs else None) or "",
            "report_dir": (prefs.report_dir if prefs else None) or "",
            "default_dir": report.DEFAULT_DIR,
            "report_auto": prefs.report_auto if prefs else True,
            "notes": (prefs.report_notes if prefs else None) or "",
            "accounts": accounts,
            "holders": holder_names(session),
            "status": status,
            "last_ok": _parse_dt(status.get("last_ok")),
            "path": path,
            "done": done,
            "error": error,
        }
        return templates.TemplateResponse(request, "settings/report.html", context)


def _parse_dt(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


@router.post("/report")
async def save_report(request: Request):
    form = await request.form()
    with request.app.state.session_factory() as session:
        prefs = session.scalar(select(AppSettings).limit(1))
        if prefs is None:
            prefs = AppSettings()
            session.add(prefs)
        prefs.user_name = str(form.get("owner", "")).strip() or None
        prefs.report_dir = str(form.get("report_dir", "")).strip() or None
        prefs.report_auto = form.get("report_auto") == "1"
        prefs.report_notes = str(form.get("notes", "")).replace("\r\n", "\n").strip() or None
        for acc in session.scalars(select(Account).where(Account.archived.is_(False))):
            if f"number_{acc.id}" in form:
                acc.account_number = str(form.get(f"number_{acc.id}", "")).strip() or None
            if f"holder_{acc.id}" in form:
                acc.holder = str(form.get(f"holder_{acc.id}", "")).strip() or None
        session.commit()
    return RedirectResponse("/settings/report?done=saved", status_code=303)


@router.get("/report.pdf")
def report_pdf(request: Request):
    with request.app.state.session_factory() as session:
        try:
            data = report.render(report.collect(session))
        except ModuleNotFoundError:
            return RedirectResponse("/settings/report?error=deps", status_code=303)
    name = f"Patrimonio {date.today():%Y-%m-%d}.pdf"
    return Response(
        data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{name}"'},
    )


@router.post("/report/write")
def report_write(request: Request):
    with request.app.state.session_factory() as session:
        try:
            report.write(request.app.state.settings, session)
        except OSError:
            return RedirectResponse("/settings/report?error=1", status_code=303)
        except ModuleNotFoundError:
            return RedirectResponse("/settings/report?error=deps", status_code=303)
    return RedirectResponse("/settings/report?done=written", status_code=303)
