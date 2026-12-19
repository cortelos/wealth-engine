from wealth_engine import __version__


def test_health_reports_database_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__, "database": "ok"}


def test_log_file_written(client, settings):
    client.get("/health")
    client.get("/nope")
    text = settings.log_path.read_text(encoding="utf-8")
    assert "Starting Wealth Engine" in text
