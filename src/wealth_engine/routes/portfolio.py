"""Portfolio: investment accounts and real estate, with value and P/L."""

from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services.portfolio import CLASSES, summary, timeline

router = APIRouter(prefix="/portfolio")


@router.get("", response_class=HTMLResponse)
def portfolio_page(request: Request):
    chosen = [c for c in request.query_params.getlist("cls") if c in dict(CLASSES)]
    with request.app.state.session_factory() as session:
        s = summary(session, chosen or None)
        year = date.today().year
        context = base_context(request, "portfolio") | {
            "s": s,
            "year": year,
            "classes": CLASSES,
            "chosen": chosen,
            "series": timeline(session, s.rows),
        }
        return templates.TemplateResponse(request, "portfolio/index.html", context)
