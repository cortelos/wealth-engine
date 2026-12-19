import pytest
from fastapi.testclient import TestClient

from wealth_engine.config import Settings
from wealth_engine.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(db_path=tmp_path / "data" / "test.db")


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as client:
        yield client
