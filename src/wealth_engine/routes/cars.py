"""Cars: list, one page per car, and the readings and costs you add there."""

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from wealth_engine.i18n import _
from wealth_engine.models import (
    Car,
    CarCost,
    CarOdometer,
    CarRange,
    CarValue,
    Category,
    Transaction,
)
from wealth_engine.money import MoneyError, parse_money
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services import cars as svc
from wealth_engine.services.solar import parse_number

router = APIRouter(prefix="/cars")

READINGS = {"odometer": CarOdometer, "values": CarValue, "ranges": CarRange, "costs": CarCost}


def _date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _car(session: Session, car_id: int) -> Car:
    car = next((c for c in svc.load_cars(session) if c.id == car_id), None)
    if car is None:
        raise HTTPException(404)
    return car


def _back(car_id: int | None, error: str = "", anchor: str = "") -> RedirectResponse:
    path = f"/cars/{car_id}" if car_id else "/cars"
    query = f"?error={quote(error)}" if error else ""
    return RedirectResponse(f"{path}{query}{anchor}", status_code=303)


def _transport_categories(session: Session) -> list[Category]:
    """Sub-categories to pick a car cost's type from: Transportes first, then the rest."""
    subs = session.scalars(select(Category).where(Category.parent_id.is_not(None))).all()
    return sorted(subs, key=lambda c: (c.parent.name.lower() != "transportes", c.full_name))


@router.get("", response_class=HTMLResponse)
def cars_page(request: Request, error: str = ""):
    with request.app.state.session_factory() as session:
        rows = [svc.summary(session, c) for c in svc.load_cars(session)]
        context = base_context(request, "cars") | {"rows": rows, "error": error}
        return templates.TemplateResponse(request, "cars/index.html", context)


def _fill(car: Car, form) -> str | None:
    car.name = (form.get("name") or "").strip()
    if not car.name:
        return _("Enter the car's name.")
    car.keywords = (form.get("keywords") or "").strip() or None
    car.bought_on = _date(form.get("bought_on"))
    car.sold_on = _date(form.get("sold_on"))
    car.electric = form.get("electric") == "1"
    car.notes = (form.get("notes") or "").strip() or None
    try:
        car.purchase_price = parse_money(form.get("purchase_price") or "0")
    except MoneyError:
        return _("Enter the purchase price as an amount, e.g. 9.065,00.")
    return None


@router.post("/new")
async def new_car(request: Request):
    form = await request.form()
    car = Car()
    error = _fill(car, form)
    if error:
        return _back(None, error)
    with request.app.state.session_factory() as session:
        session.add(car)
        session.commit()
        return _back(car.id)


@router.get("/{car_id}", response_class=HTMLResponse)
def car_page(request: Request, car_id: int, error: str = "", saved: str = ""):
    with request.app.state.session_factory() as session:
        car = _car(session, car_id)
        s = svc.summary(session, car)
        years, types = s.by_type()
        purchase = session.get(Transaction, car.purchase_tx_id) if car.purchase_tx_id else None
        context = base_context(request, "cars") | {
            "car": car,
            "s": s,
            "years": years,
            "types": types,
            "year_totals": s.year_totals(years),
            "matches": svc.untagged_matches(session, car),
            "categories": _transport_categories(session),
            "purchase": purchase,
            "range_chart": {
                "dates": [r.date.isoformat() for r in car.ranges],
                "km": [r.km for r in car.ranges],
            },
            "charts": svc.charts(s),
            "error": error,
            "saved": bool(saved),
        }
        return templates.TemplateResponse(request, "cars/detail.html", context)


@router.post("/{car_id}")
async def save_car(request: Request, car_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        car = _car(session, car_id)
        error = _fill(car, form)
        if error:
            return _back(car_id, error, "#details")
        tx_id = form.get("purchase_tx_id")
        if tx_id is not None:
            car.purchase_tx_id = int(tx_id) if str(tx_id).isdigit() else None
        session.commit()
    return RedirectResponse(f"/cars/{car_id}?saved=1#details", status_code=303)


@router.post("/{car_id}/delete")
def delete_car(request: Request, car_id: int):
    with request.app.state.session_factory() as session:
        car = _car(session, car_id)
        for t in session.scalars(select(Transaction).where(Transaction.car_id == car_id)):
            t.car_id = None
        session.delete(car)
        session.commit()
    return _back(None)


@router.post("/{car_id}/tag")
async def tag_lines(request: Request, car_id: int):
    """Tags the ticked lines (from the keyword matches) with this car."""
    form = await request.form()
    ids = [int(v) for v in form.getlist("tx") if str(v).isdigit()]
    with request.app.state.session_factory() as session:
        _car(session, car_id)
        for t in session.scalars(select(Transaction).where(Transaction.id.in_(ids or [-1]))):
            if t.car_id is None:
                t.car_id = car_id
        session.commit()
    return _back(car_id, anchor="#costs-list")


@router.post("/{car_id}/untag/{tx_id}")
def untag_line(request: Request, car_id: int, tx_id: int):
    with request.app.state.session_factory() as session:
        t = session.get(Transaction, tx_id)
        if t is not None and t.car_id == car_id:
            t.car_id = None
            session.commit()
    return _back(car_id, anchor="#costs-list")


@router.post("/{car_id}/{kind}")
async def add_reading(request: Request, car_id: int, kind: str):
    model = READINGS.get(kind)
    if model is None:
        raise HTTPException(404)
    form = await request.form()
    day = _date(form.get("date"))
    if not day:
        return _back(car_id, _("Enter the date."), f"#{kind}")
    with request.app.state.session_factory() as session:
        car = _car(session, car_id)
        try:
            if kind == "odometer":
                km = (form.get("km") or "").replace(".", "").replace(" ", "").split(",")[0]
                row = CarOdometer(km=int(km))  # whole km: "74.420" is 74420
            elif kind == "ranges":
                row = CarRange(km=parse_number(form.get("km")) or 0.0)
            elif kind == "values":
                row = CarValue(value=parse_money(form.get("value") or ""))
            else:
                cid = form.get("category_id")
                row = CarCost(
                    amount=abs(parse_money(form.get("amount") or "")),
                    category_id=int(cid) if cid and cid.isdigit() else None,
                    notes=(form.get("notes") or "").strip() or None,
                )
        except (ValueError, MoneyError):
            return _back(car_id, _("Enter a number, e.g. 74.420 or 9.065,00."), f"#{kind}")
        existing = getattr(car, kind)
        same = next((r for r in existing if r.date == day), None) if kind != "costs" else None
        if same is not None:  # one reading per day: saving the same day again updates it
            for col in ("km", "value"):
                if hasattr(row, col) and getattr(row, col) is not None:
                    setattr(same, col, getattr(row, col))
        else:
            row.car_id, row.date = car.id, day
            session.add(row)
        session.commit()
    return _back(car_id, anchor=f"#{kind}")


@router.post("/{car_id}/{kind}/{row_id}/delete")
def delete_reading(request: Request, car_id: int, kind: str, row_id: int):
    model = READINGS.get(kind)
    if model is None:
        raise HTTPException(404)
    with request.app.state.session_factory() as session:
        row = session.get(model, row_id)
        if row is None or row.car_id != car_id:
            raise HTTPException(404)
        session.delete(row)
        session.commit()
    return _back(car_id, anchor=f"#{kind}")
