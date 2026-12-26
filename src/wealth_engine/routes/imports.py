from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.i18n import L_, _
from wealth_engine.importers import REGISTRY, ImportFormatError, detect_importer
from wealth_engine.models import (
    Account,
    Car,
    Category,
    CategoryRule,
    ImportBatch,
    RowStatus,
    StagedRow,
)
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services.accounts import balance_for
from wealth_engine.services.imports import (
    account_for_bank_number,
    approve,
    file_hash,
    remember,
    stage_file,
)
from wealth_engine.services.properties import normalise
from wealth_engine.services.reconcile import reconcile
from wealth_engine.services.suggest import refresh_suggestions

router = APIRouter(prefix="/imports")
MAX_UPLOAD = 20 * 1024 * 1024

STATUS_TABS = [
    (RowStatus.PENDING, L_("To review")),
    (RowStatus.DUPLICATE, L_("Already imported")),
    (RowStatus.IGNORED, L_("Ignored")),
    (RowStatus.APPROVED, L_("Approved")),
]


def _matches(description: str | None, q: str) -> bool:
    """Every word of the search appears in the bank description (accents and case ignored)."""
    text = normalise(description)
    return all(word in text for word in normalise(q).split())


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _choices(session: Session) -> dict:
    categories = session.scalars(select(Category).options(selectinload(Category.parent))).all()
    return {
        "categories": sorted(categories, key=lambda c: c.full_name.lower()),
        "properties": session.scalars(
            select(Account).where(Account.type == "real_estate").order_by(Account.name)
        ).all(),
        "cars": session.scalars(select(Car).order_by(Car.name)).all(),
        "transfer_accounts": session.scalars(
            select(Account)
            .where(Account.type != "real_estate", Account.archived.is_(False))
            .order_by(Account.name)
        ).all(),
    }


def _batch_counts(session: Session) -> dict[int, dict[str, int]]:
    counts: dict[int, dict[str, int]] = {}
    for batch_id, status, n in session.execute(
        select(StagedRow.batch_id, StagedRow.status, func.count()).group_by(
            StagedRow.batch_id, StagedRow.status
        )
    ):
        counts.setdefault(batch_id, {})[status] = n
    return counts


def _index_page(request: Request, session: Session, error: str | None = None, status=200):
    batches = session.scalars(
        select(ImportBatch)
        .options(selectinload(ImportBatch.account))
        .order_by(ImportBatch.id.desc())
    ).all()
    context = base_context(request, "imports") | {
        "batches": batches,
        "counts": _batch_counts(session),
        "accounts": session.scalars(
            select(Account).where(Account.archived.is_(False)).order_by(Account.name)
        ).all(),
        "importers": list(REGISTRY.values()),
        "error": error,
    }
    return templates.TemplateResponse(request, "imports/index.html", context, status_code=status)


@router.get("", response_class=HTMLResponse)
def imports_index(request: Request):
    with request.app.state.session_factory() as session:
        return _index_page(request, session)


@router.post("", response_class=HTMLResponse)
async def upload(request: Request):
    form = await request.form()
    upload_file = form.get("file")
    with request.app.state.session_factory() as session:
        if not isinstance(upload_file, UploadFile) and not hasattr(upload_file, "read"):
            return _index_page(request, session, _("Choose a file to upload."), 422)
        content = await upload_file.read()
        filename = upload_file.filename or "upload"
        if not content:
            return _index_page(request, session, _("The file is empty."), 422)
        if len(content) > MAX_UPLOAD:
            return _index_page(request, session, _("The file is larger than 20 MB."), 422)

        importer = REGISTRY.get(form.get("importer") or "") or detect_importer(content, filename)
        if importer is None:
            names = ", ".join(i.name for i in REGISTRY.values())
            return _index_page(
                request,
                session,
                _("Couldn't recognise this file. Supported formats: %(names)s.", names=names),
                422,
            )
        try:
            parsed = importer.parse(content, filename)
        except ImportFormatError as exc:
            return _index_page(request, session, str(exc), 422)
        if not parsed.rows:
            return _index_page(request, session, _("No transactions found in this file."), 422)

        account = session.get(Account, _int(form.get("account_id")) or 0)
        if account is None:
            account = account_for_bank_number(session, parsed.bank_account)
        if account is None:
            return _index_page(
                request,
                session,
                "Choose which account this file belongs to (the app will remember it "
                "for next time).",
                422,
            )
        result = stage_file(session, account, importer, parsed, filename, file_hash(content))
        return RedirectResponse(f"/imports/{result.batch.id}?new=1", status_code=303)


def _load_batch(session: Session, batch_id: int) -> ImportBatch:
    batch = session.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404)
    return batch


@router.get("/rules", response_class=HTMLResponse)
def rules_page(request: Request, msg: str = "", error: str = ""):
    with request.app.state.session_factory() as session:
        rules = session.scalars(
            select(CategoryRule)
            .options(
                selectinload(CategoryRule.category).selectinload(Category.parent),
                selectinload(CategoryRule.property),
            )
            .order_by(CategoryRule.keyword)
        ).all()
        context = (
            base_context(request, "imports")
            | _choices(session)
            | {"rules": rules, "message": msg, "error": error}
        )
        return templates.TemplateResponse(request, "imports/rules.html", context)


def _save_rule(session: Session, rule: CategoryRule, form) -> str | None:
    """Fill a rule from the form; returns an error message or None."""
    keyword = " ".join((form.get("keyword") or "").split())
    if not normalise(keyword):
        return _("Type at least one word for the rule.")
    clash = session.scalar(
        select(CategoryRule).where(
            func.lower(CategoryRule.keyword) == keyword.lower(), CategoryRule.id != rule.id
        )
    )
    if clash:
        return f'There is already a rule for "{clash.keyword}".'
    category = session.get(Category, _int(form.get("category_id")) or 0)
    prop = session.get(Account, _int(form.get("property_id")) or 0)
    rule.keyword = keyword
    rule.category_id = category.id if category else None
    rule.property_id = prop.id if prop and prop.type == "real_estate" else None
    rule.ignore = bool(form.get("ignore"))
    if not rule.ignore and rule.category_id is None and rule.property_id is None:
        return _("Pick a category or a house, or tick Ignore.")
    return None


def _rules_redirect(msg: str = "", error: str = "") -> RedirectResponse:
    query = f"?error={quote(error)}" if error else f"?msg={quote(msg)}"
    return RedirectResponse(f"/imports/rules{query}", status_code=303)


@router.post("/rules")
async def create_rule(request: Request):
    form = await request.form()
    with request.app.state.session_factory() as session:
        rule = CategoryRule()
        error = _save_rule(session, rule, form)
        if error:
            return _rules_redirect(error=error)
        session.add(rule)
        session.commit()
        return _rules_redirect(f'Rule "{rule.keyword}" added.')


@router.post("/rules/{rule_id}")
async def update_rule(request: Request, rule_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        rule = session.get(CategoryRule, rule_id)
        if rule is None:
            raise HTTPException(status_code=404)
        error = _save_rule(session, rule, form)
        if error:
            session.rollback()
            return _rules_redirect(error=error)
        session.commit()
        return _rules_redirect(f'Rule "{rule.keyword}" saved.')


@router.post("/rules/{rule_id}/delete")
def delete_rule(request: Request, rule_id: int):
    with request.app.state.session_factory() as session:
        rule = session.get(CategoryRule, rule_id)
        if rule:
            session.delete(rule)
            session.commit()
    return RedirectResponse("/imports/rules", status_code=303)


@router.get("/{batch_id}", response_class=HTMLResponse)
def batch_page(
    request: Request, batch_id: int, status: str = RowStatus.PENDING, msg: str = "", q: str = ""
):
    if status not in {s.value for s, _ in STATUS_TABS}:
        status = RowStatus.PENDING
    with request.app.state.session_factory() as session:
        batch = _load_batch(session, batch_id)
        counts = _batch_counts(session).get(batch.id, {})
        rows = session.scalars(
            select(StagedRow)
            .where(StagedRow.batch_id == batch.id, StagedRow.status == status)
            .options(
                selectinload(StagedRow.category).selectinload(Category.parent),
                selectinload(StagedRow.property),
                selectinload(StagedRow.car),
                selectinload(StagedRow.duplicate_of),
            )
            .order_by(StagedRow.date.desc(), StagedRow.id)
        ).all()
        q = q.strip()
        if q:
            rows = [r for r in rows if _matches(r.description, q)]
        account_balance = balance_for(session, batch.account)
        check = reconcile(session, batch)
        context = (
            base_context(request, "imports")
            | _choices(session)
            | {
                "batch": batch,
                "rows": rows,
                "status": status,
                "tabs": [(s.value, label, counts.get(s.value, 0)) for s, label in STATUS_TABS],
                "account_balance": account_balance,
                "check": check,
                "message": msg,
                "q": q,
            }
        )
        return templates.TemplateResponse(request, "imports/batch.html", context)


def _set_transfer(session: Session, row: StagedRow, value: str | None) -> None:
    """A transfer has no category or house: the other account says where the money went."""
    other = session.get(Account, _int(value or "") or 0)
    if other is None or other.type == "real_estate" or other.id == row.account_id:
        row.transfer_account_id = None
        return
    row.transfer_account_id = other.id
    row.category_id = row.property_id = None


@router.post("/rows/{row_id}", response_class=HTMLResponse)
async def update_row(request: Request, row_id: int):
    """Inline edit of one row (category, house, notes); saved as you change a field."""
    form = await request.form()
    with request.app.state.session_factory() as session:
        row = session.get(StagedRow, row_id)
        if row is None:
            raise HTTPException(status_code=404)
        if row.status in (RowStatus.PENDING, RowStatus.IGNORED):
            if "category_id" in form:
                row.category_id = _int(form.get("category_id"))
                if row.category_id:
                    row.transfer_account_id = None  # a category means it isn't a transfer
            if "property_id" in form:
                prop = session.get(Account, _int(form.get("property_id")) or 0)
                row.property_id = prop.id if prop and prop.type == "real_estate" else None
            if "car_id" in form:
                car_id = _int(form.get("car_id"))
                row.car_id = car_id if car_id and session.get(Car, car_id) else None
            if "notes" in form:
                row.notes = (form.get("notes") or "").strip() or None
            if "transfer_account_id" in form:
                _set_transfer(session, row, form.get("transfer_account_id"))
            row.suggestion = "manual"
            session.commit()
        session.expire_all()
        row = session.get(StagedRow, row_id)
        context = _choices(session) | {"r": row, "status": row.status}
        return templates.TemplateResponse(request, "imports/_row.html", context)


@router.post("/{batch_id}/bulk")
async def bulk(request: Request, batch_id: int):
    form = await request.form()
    action = form.get("action") or ""
    status = form.get("status") or RowStatus.PENDING
    q = (form.get("q") or "").strip()
    with request.app.state.session_factory() as session:
        batch = _load_batch(session, batch_id)
        if action == "refresh":
            pending = session.scalars(
                select(StagedRow).where(
                    StagedRow.batch_id == batch.id, StagedRow.status == RowStatus.PENDING
                )
            ).all()
            refresh_suggestions(session, list(pending))
            session.commit()
            msg = _("Suggestions refreshed. Rows you edited by hand were kept.")
            target = f"/imports/{batch.id}?status=pending&msg={quote(msg)}"
            return RedirectResponse(target, status_code=303)
        if action == "approve_all":
            rows = session.scalars(
                select(StagedRow).where(
                    StagedRow.batch_id == batch.id, StagedRow.status == RowStatus.PENDING
                )
            ).all()
            if q:
                rows = [r for r in rows if _matches(r.description, q)]
        else:
            ids = [i for i in (_int(v) for v in form.getlist("row_ids")) if i]
            rows = session.scalars(
                select(StagedRow).where(StagedRow.batch_id == batch.id, StagedRow.id.in_(ids))
            ).all()
        if not rows:
            msg = _("Select at least one row first.")
        elif action in ("approve", "approve_all"):
            if form.get("remember") and action == "approve":
                created = remember(session, [r for r in rows if r.status == RowStatus.PENDING])
            n = approve(session, rows)
            msg = _("Approved %(n)s rows: they are now in Transactions.", n=n)
            if form.get("remember") and action == "approve":
                msg += f" Saved {created} new rules for next time."
        elif action == "ignore":
            for r in rows:
                if r.status == RowStatus.PENDING:
                    r.status = RowStatus.IGNORED
            if form.get("remember"):
                remember(session, rows, ignore=True)
            session.commit()
            msg = _("Ignored %(n)s rows.", n=len(rows))
            if form.get("remember"):
                msg += " These merchants will be ignored automatically next time."
        elif action == "restore":
            n = 0
            for r in rows:
                if r.status in (RowStatus.IGNORED, RowStatus.DUPLICATE):
                    r.status = RowStatus.PENDING
                    n += 1
            session.commit()
            msg = _("Moved %(n)s rows back to To review.", n=n)
        elif action == "set":
            category_id = form.get("bulk_category_id") or ""
            property_choice = form.get("bulk_property_id") or ""
            for r in rows:
                if r.status not in (RowStatus.PENDING, RowStatus.IGNORED):
                    continue
                if category_id:
                    r.category_id = _int(category_id) if category_id != "none" else None
                if property_choice:
                    r.property_id = _int(property_choice) if property_choice != "none" else None
                car_choice = form.get("bulk_car_id") or ""
                if car_choice:
                    r.car_id = _int(car_choice) if car_choice != "none" else None
                if form.get("bulk_notes"):
                    r.notes = form.get("bulk_notes").strip()
                if form.get("bulk_transfer_account_id"):
                    _set_transfer(session, r, form.get("bulk_transfer_account_id"))
                r.suggestion = "manual"
            session.commit()
            msg = _("Updated %(n)s rows.", n=len(rows))
            if form.get("remember"):
                created = remember(session, rows)
                msg += f" Saved {created} new rules for next time."
        else:
            msg = _("Unknown action.")
        target = f"/imports/{batch.id}?status={quote(str(status))}&msg={quote(msg)}"
        if q:
            target += f"&q={quote(q)}"
    return RedirectResponse(target, status_code=303)


@router.post("/{batch_id}/delete")
def delete_batch(request: Request, batch_id: int):
    """Remove an upload and its rows that were not approved (approved transactions stay)."""
    with request.app.state.session_factory() as session:
        batch = _load_batch(session, batch_id)
        approved = [r for r in batch.rows if r.status == RowStatus.APPROVED]
        if approved:
            for r in list(batch.rows):
                if r.status != RowStatus.APPROVED:
                    session.delete(r)
        else:
            session.delete(batch)
        session.commit()
    return RedirectResponse("/imports", status_code=303)
