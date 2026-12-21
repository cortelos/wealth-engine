"""Portfolio: investment accounts and real estate, with value and P/L."""

from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from wealth_engine.models.settings import AppSettings
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services.portfolio import CLASSES, summary, timeline

router = APIRouter(prefix="/portfolio")


@router.get("", response_class=HTMLResponse)
def portfolio_page(request: Request):
    chosen = [c for c in request.query_params.getlist("cls") if c in dict(CLASSES)]
    with request.app.state.session_factory() as session:
        s = summary(session, chosen or None)
        year = date.today().year
        series = timeline(session, s.rows)
        prefs = session.scalar(select(AppSettings).limit(1))
        start = prefs.portfolio_from if prefs else None
        if start and series["months"]:
            cut = next((i for i, m in enumerate(series["months"]) if m >= start), 0)
            series["months"] = series["months"][cut:]
            series["put_in"] = series["put_in"][cut:]
            for c in series["classes"]:
                c["values"] = c["values"][cut:]
        context = base_context(request, "portfolio") | {
            "s": s,
            "year": year,
            "classes": CLASSES,
            "chosen": chosen,
            "series": series,
        }
        return templates.TemplateResponse(request, "portfolio/index.html", context)
