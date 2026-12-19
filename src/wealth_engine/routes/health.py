from fastapi import APIRouter, Request

from wealth_engine import __version__
from wealth_engine.db import database_ok

router = APIRouter()


@router.get("/health")
def health(request: Request) -> dict:
    db_ok = database_ok(request.app.state.engine)
    return {
        "status": "ok" if db_ok else "degraded",
        "version": __version__,
        "database": "ok" if db_ok else "unreachable",
    }
