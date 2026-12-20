import pytest
from fastapi.testclient import TestClient

from wealth_engine.config import Settings
from wealth_engine.i18n import reset_language, set_language
from wealth_engine.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(
        db_path=tmp_path / "data" / "test.db", backup_dir=tmp_path / "drive", auto_backup=False
    )


@pytest.fixture(autouse=True)
def english():
    """Tests read the English texts; Portuguese has its own tests."""
    token = set_language("en")
    yield
    reset_language(token)


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as client:
        client.cookies.set("lang", "en")
        yield client
