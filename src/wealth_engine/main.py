"""FastAPI application factory.

Run with:  uv run uvicorn wealth_engine.main:app --reload
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from wealth_engine import __version__
from wealth_engine.config import PACKAGE_DIR, Settings, get_settings
from wealth_engine.db import make_engine, make_session_factory, run_migrations
from wealth_engine.i18n import COOKIE as LANG_COOKIE
from wealth_engine.i18n import reset_language, set_language
from wealth_engine.logging_setup import attach_file_log, detach_file_log
from wealth_engine.routes import (
    accounts,
    expenses,
    health,
    imports,
    investments,
    pages,
    portfolio,
    spending,
)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log_handler = attach_file_log(settings.log_path)
        logging.getLogger("wealth_engine").info(
            "Starting %s v%s, database %s", settings.app_name, __version__, settings.db_path
        )
        run_migrations(settings)
        engine = make_engine(settings)
        app.state.engine = engine
        app.state.session_factory = make_session_factory(engine)
        yield
        engine.dispose()
        logging.getLogger("wealth_engine").info("Stopped")
        detach_file_log(log_handler)

    app = FastAPI(title=settings.app_name, version=__version__, lifespan=lifespan)
    app.state.settings = settings

    @app.middleware("http")
    async def language(request: Request, call_next):
        token = set_language(request.cookies.get(LANG_COOKIE))
        try:
            return await call_next(request)
        finally:
            reset_language(token)

    app.mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static")
    app.include_router(health.router)
    app.include_router(accounts.router)
    app.include_router(expenses.router)
    app.include_router(imports.router)
    app.include_router(spending.router)
    app.include_router(investments.router)
    app.include_router(portfolio.router)
    app.include_router(pages.router)  # last: it has a catch-all /{section} route
    return app


app = create_app()
