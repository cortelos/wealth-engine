"""Solar panels page: savings, break even, monthly readings and grid tariffs."""

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.i18n import _
from wealth_engine.models import SolarReading, SolarSystem, SolarTariff
from wealth_engine.money import MoneyError, parse_money
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services import solar

router = APIRouter(prefix="/solar")


def _system(session: Session) -> SolarSystem | None:
    return session.scalar(
        select(SolarSystem)
        .options(selectinload(SolarSystem.tariffs), selectinload(SolarSystem.readings))
        .order_by(SolarSystem.id)
        .limit(1)
    )


def _month(text: str | None) -> str | None:
    text = (text or "").strip()
    try:
        date.fromisoformat(text + "-01")
    except ValueError:
        return None
    return text


def _back(error: str = "", anchor: str = "") -> RedirectResponse:
    query = f"?error={quote(error)}" if error else ""
    return RedirectResponse(f"/solar{query}{anchor}", status_code=303)


@router.get("", response_class=HTMLResponse)
def solar_page(request: Request, edit: str = "", tariff: int = 0, error: str = ""):
    with request.app.state.session_factory() as session:
        system = _system(session)
        s = solar.summary(system) if system else None
        editing = None
        if system and edit:
            editing = next((r for r in system.readings if r.month == edit), None)
        if system and not editing:
            # next month to fill in: the one after the latest reading
            last = system.readings[-1].month if system.readings else system.start.strftime("%Y-%m")
            y, m = int(last[:4]), int(last[5:7])
            nxt = f"{y + (m == 12):04d}-{m % 12 + 1:02d}" if system.readings else last
            editing = SolarReading(month=nxt)
        tariff_edit = None
        if system and tariff:
            tariff_edit = next((t for t in system.tariffs if t.id == tariff), None)
        context = base_context(request, "solar") | {
            "system": system,
            "s": s,
            "chart": s.chart() if s else None,
            "editing": editing,
            "tariff_edit": tariff_edit,
            "error": error,
            "grid_price": solar.grid_price,
        }
        return templates.TemplateResponse(request, "solar/index.html", context)


@router.post("/system")
async def save_system(request: Request):
    form = await request.form()
    name = (form.get("name") or "").strip() or _("Solar panels")
    try:
        start = date.fromisoformat(form.get("start") or "")
    except ValueError:
        return _back(_("Enter the start date."), "#system")
    try:
        investment = parse_money(form.get("investment") or "0")
    except MoneyError:
        return _back(_("Enter the investment as an amount, e.g. 5.400,00."), "#system")
    with request.app.state.session_factory() as session:
        system = _system(session) or SolarSystem()
        system.name, system.start, system.investment = name, start, investment
        system.notes = (form.get("notes") or "").strip() or None
        session.add(system)
        session.commit()
    return _back()


@router.post("/readings")
async def save_reading(request: Request):
    form = await request.form()
    month = _month(form.get("month"))
    if not month:
        return _back(_("Enter the month."), "#readings")
    try:
        used = solar.parse_number(form.get("used_kwh")) or 0.0
        sold = solar.parse_number(form.get("sold_kwh")) or 0.0
        used_price = solar.parse_number(form.get("used_price"))
        sale_price = solar.parse_number(form.get("sale_price"))
    except ValueError:
        return _back(_("Enter numbers, e.g. 466 or 0,154."), "#readings")
    with request.app.state.session_factory() as session:
        system = _system(session)
        if system is None:
            return _back(_("Set up the system first."), "#system")
        # one reading per month: saving the same month again updates it (no duplicates)
        r = next((x for x in system.readings if x.month == month), None)
        if r is None:
            r = SolarReading(system_id=system.id, month=month)
        r.used_kwh, r.sold_kwh, r.used_price, r.sale_price = used, sold, used_price, sale_price
        session.add(r)
        session.commit()
    return _back(anchor="#readings")


@router.post("/readings/{reading_id}/delete")
def delete_reading(request: Request, reading_id: int):
    with request.app.state.session_factory() as session:
        r = session.get(SolarReading, reading_id)
        if r is None:
            raise HTTPException(404)
        session.delete(r)
        session.commit()
    return _back(anchor="#readings")


@router.post("/tariffs")
async def save_tariff(request: Request):
    form = await request.form()
    try:
        valid_from = date.fromisoformat(form.get("valid_from") or "")
    except ValueError:
        return _back(_("Enter the date the tariff starts."), "#tariffs")
    try:
        values = {
            k: solar.parse_number(form.get(k))
            for k in (
                "offpeak",
                "peak",
                "vat_pct",
                "summer_offpeak",
                "winter_offpeak",
                "sale_price",
            )
        }
    except ValueError:
        return _back(_("Enter numbers, e.g. 0,0945 or 55."), "#tariffs")
    if any(v is None for v in values.values()):
        return _back(_("Fill in every tariff field."), "#tariffs")
    with request.app.state.session_factory() as session:
        system = _system(session)
        if system is None:
            return _back(_("Set up the system first."), "#system")
        tid = int(form.get("id") or 0)
        t = next((x for x in system.tariffs if x.id == tid), None) or next(
            (x for x in system.tariffs if x.valid_from == valid_from), None
        )
        if t is None:
            t = SolarTariff(system_id=system.id)
        t.valid_from = valid_from
        t.offpeak, t.peak, t.vat_pct = values["offpeak"], values["peak"], values["vat_pct"]
        t.summer_offpeak = values["summer_offpeak"] / 100  # typed as %
        t.winter_offpeak = values["winter_offpeak"] / 100
        t.sale_price = values["sale_price"]
        session.add(t)
        session.commit()
    return _back(anchor="#tariffs")


@router.post("/tariffs/{tariff_id}/delete")
def delete_tariff(request: Request, tariff_id: int):
    with request.app.state.session_factory() as session:
        t = session.get(SolarTariff, tariff_id)
        if t is None:
            raise HTTPException(404)
        session.delete(t)
        session.commit()
    return _back(anchor="#tariffs")
