import pytest


def test_welcome_page(client):
    response = client.get("/")
    assert response.status_code == 200
    body = response.text
    assert "Welcome to Wealth Engine" in body
    assert "Net worth" in body
    assert "€0.00" in body
    assert "Get started" in body


def test_welcome_greets_user_by_name(client):
    from wealth_engine.models import AppSettings

    with client.app.state.session_factory() as session:
        session.get(AppSettings, 1).user_name = "André"
        session.commit()

    assert "Welcome back, André" in client.get("/").text


@pytest.mark.parametrize("section", ["portfolio", "investments", "expenses"])
def test_coming_soon_pages(client, section):
    response = client.get(f"/{section}")
    assert response.status_code == 200
    assert "Coming soon" in response.text


def test_unknown_page_is_404(client):
    assert client.get("/nope").status_code == 404


def test_static_assets_served(client):
    assert client.get("/static/vendor/htmx.min.js").status_code == 200
    assert client.get("/static/css/app.css").status_code == 200
