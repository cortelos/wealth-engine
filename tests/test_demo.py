from datetime import date

from fastapi.testclient import TestClient

from wealth_engine.config import Settings
from wealth_engine.db import make_engine, make_session_factory
from wealth_engine.demo import build
from wealth_engine.main import create_app
from wealth_engine.services.history import History


def test_demo_database(tmp_path):
    path = build(tmp_path / "demo.db")
    settings = Settings(db_path=path, backup_dir=tmp_path / "drive", auto_backup=False)
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        history = History(session)
        start = history.position(date(2017, 1, 31)).net_worth
        end = history.position(date(2026, 11, 30)).net_worth
    engine.dispose()
    assert 100_000_00 < start < 200_000_00
    assert 900_000_00 < end < 1_100_000_00  # ends close to a million
    with TestClient(create_app(settings)) as client:
        for url in ["/", "/accounts", "/portfolio", "/investments", "/transactions", "/spending"]:
            assert client.get(url).status_code == 200, url
