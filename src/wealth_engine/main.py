"""FastAPI application factory.

Run with:  uv run uvicorn wealth_engine.main:app --reload
"""

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from wealth_engine import __version__
from wealth_engine.config import PACKAGE_DIR, Settings, get_settings
from wealth_engine.db import make_engine, make_session_factory, run_migrations, upgrade_pending
from wealth_engine.i18n import COOKIE as LANG_COOKIE
from wealth_engine.i18n import reset_language, set_language
from wealth_engine.logging_setup import attach_file_log, detach_file_log
from wealth_engine.routes import (
    accounts,
    backups,
    expenses,
    health,
    imports,
    investments,
    loans,
    pages,
    portfolio,
    spending,
)
from wealth_engine.routes import cars as cars_routes
from wealth_engine.routes import rents as rents_routes
from wealth_engine.routes import settings as settings_routes
from wealth_engine.routes import solar as solar_routes
from wealth_engine.services import backup, report


async def _auto_backups(settings: Settings) -> None:
    """A backup at startup if the last one is over a day old, then checked every hour."""
    while True:
        await asyncio.to_thread(backup.backup_if_due, settings)
        await asyncio.sleep(3600)


async def _auto_reports(app: FastAPI, settings: Settings) -> None:
    """The family asset report: written once a day, checked every hour (after startup)."""
    await asyncio.sleep(60)  # let the startup backup go first
    while True:
        await asyncio.to_thread(report.write_if_due, settings, app.state.session_factory)
        await asyncio.sleep(3600)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log_handler = attach_file_log(settings.log_path)
        logging.getLogger("wealth_engine").info(
            "Starting %s v%s, database %s", settings.app_name, __version__, settings.db_path
        )
        if upgrade_pending(settings):  # keep a copy of the data as it was before the upgrade
            try:
                backup.make_backup(settings, backup.BEFORE_UPGRADE)
            except backup.BackupError:
                pass  # logged; the upgrade still runs, as it always did
        run_migrations(settings)
        engine = make_engine(settings)
        app.state.engine = engine
        app.state.session_factory = make_session_factory(engine)
        tasks = (
            [
                asyncio.create_task(_auto_backups(settings)),
                asyncio.create_task(_auto_reports(app, settings)),
            ]
            if settings.auto_backup
            else []
        )
        yield
        for task in tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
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
    app.include_router(backups.router)
    app.include_router(expenses.router)
    app.include_router(imports.router)
    app.include_router(spending.router)
    app.include_router(investments.router)
    app.include_router(loans.router)
    app.include_router(portfolio.router)
    app.include_router(settings_routes.router)
    app.include_router(rents_routes.router)
    app.include_router(solar_routes.router)
    app.include_router(cars_routes.router)
    app.include_router(pages.router)  # last: it has a catch-all /{section} route
    return app


app = create_app()
