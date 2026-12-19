from sqlalchemy import inspect

from wealth_engine.models import AppSettings


def test_database_file_created_on_startup(client, settings):
    assert settings.db_path.exists()


def test_schema_and_default_settings(client):
    engine = client.app.state.engine
    assert "app_settings" in inspect(engine).get_table_names()
    with client.app.state.session_factory() as session:
        prefs = session.get(AppSettings, 1)
    assert prefs.base_currency == "EUR"
    assert prefs.user_name is None


def test_migrations_are_idempotent(settings):
    from wealth_engine.db import run_migrations

    run_migrations(settings)
    run_migrations(settings)
    assert settings.db_path.exists()
