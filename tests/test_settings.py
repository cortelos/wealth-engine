from datetime import date

from sqlalchemy import select

from wealth_engine.models import Account, Category, CategoryRule, Transaction
from wealth_engine.services import categories as cats


def _setup(client):
    with client.app.state.session_factory() as session:
        conta = Account(name="Conta", type="current", purpose="daily", opening_balance=0)
        casa = Category(name="Casa")
        lazer = Category(name="Lazer")
        food = Category(name="Supermercado", parent=casa)
        gifts = Category(name="Prendas", parent=lazer)
        old = Category(name="Prendas", parent=casa)  # same name as one in Lazer
        loan = Category(name="Prestação", parent=casa)
        unused = Category(name="Nada", parent=lazer)
        session.add_all([conta, casa, lazer, food, gifts, old, loan, unused])
        session.flush()
        for day, cat in [
            (date(2026, 1, 5), food),
            (date(2026, 3, 9), food),
            (date(2026, 2, 1), old),
        ]:
            session.add(Transaction(account_id=conta.id, date=day, amount=-500, category_id=cat.id))
        session.add(Transaction(account_id=conta.id, date=date(2026, 4, 1), amount=-1))
        session.add(CategoryRule(keyword="loja", category_id=old.id))
        session.commit()
        return {
            c.name if c.parent is None else f"{c.parent.name}/{c.name}": c.id
            for c in [casa, lazer, food, gifts, old, loan, unused]
        }


def _cat(client, cat_id):
    with client.app.state.session_factory() as session:
        return session.get(Category, cat_id)


def test_categories_page_counts_latest_rules_and_lock(client):
    ids = _setup(client)
    page = client.get("/settings/categories").text
    assert "Settings" in page and 'href="/backups"' in page
    assert f'href="/transactions?category={ids["Casa/Supermercado"]}">2</a>' in page
    assert "09 Mar 2026" in page  # latest Supermercado line
    assert "used by: mortgage split" in page  # Prestação is locked
    assert 'href="/transactions?category=none">1</a>' in page
    assert "Settings" in client.get("/backups").text
    assert '<a href="/backups">Backups</a></small>' not in client.get("/").text  # footer


def test_create_and_rename_keeps_role(client):
    ids = _setup(client)
    r = client.post(
        "/settings/categories",
        data={"name": "Viagens", "parent_id": ids["Lazer"]},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "Lazer+%E2%80%BA+Viagens" in r.headers["location"]
    r = client.post(
        "/settings/categories",
        data={"name": "viagens", "parent_id": ids["Lazer"]},
        follow_redirects=True,
    )
    assert "already a category with that name" in r.text
    client.post(f"/settings/categories/{ids['Casa/Prestação']}/rename", data={"name": "Hipoteca"})
    loan = _cat(client, ids["Casa/Prestação"])
    assert loan.name == "Hipoteca" and cats.role_of(loan) == cats.INSTALLMENT


def test_move_and_clash(client):
    ids = _setup(client)
    r = client.post(
        f"/settings/categories/{ids['Casa/Prendas']}/move", data={"parent_id": ids["Lazer"]}
    )
    assert r.status_code == 400 and "To join them, use Delete" in r.text
    client.post(
        f"/settings/categories/{ids['Casa/Supermercado']}/move", data={"parent_id": ids["Lazer"]}
    )
    assert _cat(client, ids["Casa/Supermercado"]).parent_id == ids["Lazer"]


def test_delete_with_move_to_and_locked(client):
    ids = _setup(client)
    r = client.post(
        f"/settings/categories/{ids['Lazer/Nada']}/delete", data={}, follow_redirects=False
    )
    assert r.status_code == 303 and _cat(client, ids["Lazer/Nada"]) is None
    # join Casa › Prendas into Lazer › Prendas: its line and rule follow
    client.post(
        f"/settings/categories/{ids['Casa/Prendas']}/delete",
        data={"target_id": ids["Lazer/Prendas"]},
    )
    with client.app.state.session_factory() as session:
        assert session.get(Category, ids["Casa/Prendas"]) is None
        moved = session.scalars(
            select(Transaction).where(Transaction.category_id == ids["Lazer/Prendas"])
        ).all()
        assert len(moved) == 1
        assert session.scalar(select(CategoryRule.category_id)) == ids["Lazer/Prendas"]
    r = client.post(f"/settings/categories/{ids['Casa/Prestação']}/delete", data={})
    assert r.status_code == 400 and "can't be deleted" in r.text
    assert _cat(client, ids["Casa/Prestação"]) is not None


def test_delete_group_moves_children(client):
    ids = _setup(client)
    r = client.post(f"/settings/categories/{ids['Lazer']}/delete", data={})
    assert r.status_code == 400 and "Move its sub-categories" in r.text
    client.post(f"/settings/categories/{ids['Lazer']}/delete", data={"target_id": ids["Casa"]})
    with client.app.state.session_factory() as session:
        assert session.get(Category, ids["Lazer"]) is None
        casa = session.get(Category, ids["Casa"])
        names = sorted(c.name for c in casa.children)
        assert names == ["Nada", "Prendas", "Prestação", "Supermercado"]  # Prendas joined
        assert session.get(Category, ids["Casa/Prendas"]) is not None


def test_a_second_installment_category_can_be_deleted(client):
    ids = _setup(client)
    client.post("/settings/categories", data={"name": "Prestação", "parent_id": ids["Lazer"]})
    with client.app.state.session_factory() as session:
        extra = session.scalar(
            select(Category).where(Category.parent_id == ids["Lazer"], Category.name == "Prestação")
        )
        assert cats.role_of(extra) == cats.INSTALLMENT
        extra_id = extra.id
    r = client.post(f"/settings/categories/{extra_id}/delete", data={}, follow_redirects=False)
    assert r.status_code == 303 and _cat(client, extra_id) is None
    r = client.post(f"/settings/categories/{ids['Casa/Prestação']}/delete", data={})
    assert r.status_code == 400  # now the last one


def test_home_charts_start_from_setting(client):
    from wealth_engine.routes.pages import trim_chart

    chart = {"months": ["2022-11", "2022-12", "2023-01"], "values": [1, 2, 3], "label": "x"}
    trim_chart(chart, "2023-01")
    assert chart == {"months": ["2023-01"], "values": [3], "label": "x"}
    page = client.get("/settings/general")
    assert page.status_code == 200 and "Home charts start from" in page.text
    r = client.post(
        "/settings/general",
        data={"charts_from": "2023-01", "spending_from": "2024-02", "portfolio_from": "2025-03"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    text = client.get("/settings/general").text
    assert 'value="2023-01"' in text and 'value="2024-02"' in text
    assert 'value="2025-03"' in text
    assert client.get("/spending").status_code == 200
    assert client.get("/portfolio").status_code == 200
    client.post("/settings/general", data={"charts_from": ""})
    assert 'value=""' in client.get("/settings/general").text
    assert client.get("/").status_code == 200
