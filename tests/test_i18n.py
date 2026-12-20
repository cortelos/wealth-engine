import re
from datetime import date
from decimal import Decimal

from wealth_engine.config import PACKAGE_DIR
from wealth_engine.i18n import (
    LOCALES_DIR,
    catalog,
    format_date,
    gettext,
    ngettext,
    parse_po,
    reset_language,
    set_language,
)
from wealth_engine.models import Account, Transaction
from wealth_engine.money import format_money, format_money_whole, format_number
from wealth_engine.services.investments import fmt_price, fmt_qty

PLACEHOLDER = re.compile(r"%\(\w+\)s|%%|%s")


def test_parse_po_reads_messages_and_plurals():
    cat = parse_po(
        'msgid ""\nmsgstr "Language: pt\\n"\n\n'
        'msgid "Save"\nmsgstr "Guardar"\n\n'
        'msgid "Long"\nmsgstr ""\n"Uma "\n"frase"\n\n'
        'msgid "Empty"\nmsgstr ""\n\n'
        'msgid "%(num)s day"\nmsgid_plural "%(num)s days"\n'
        'msgstr[0] "%(num)s dia"\nmsgstr[1] "%(num)s dias"\n'
    )
    assert cat.messages == {"Save": "Guardar", "Long": "Uma frase"}
    assert cat.plurals == {"%(num)s day": ["%(num)s dia", "%(num)s dias"]}


def test_portuguese_texts_numbers_and_dates():
    token = set_language("pt")
    try:
        assert gettext("Net worth") == "Património líquido"
        assert gettext("Edit %(name)s", name="Conta") == "Editar Conta"
        assert gettext("Not in the catalog") == "Not in the catalog"
        assert ngettext("%(num)s day ago", "%(num)s days ago", 1) == "há 1 dia"
        assert ngettext("%(num)s day ago", "%(num)s days ago", 5) == "há 5 dias"
        assert format_money(123456) == "1.234,56 €"
        assert format_money(-5) == "−0,05 €"
        assert format_money_whole(123456) == "1.235 €"
        assert format_date(date(2026, 8, 3)) == "03 ago 2026"
        assert format_date(date(2026, 8, 3), "%d %B %Y") == "03 agosto 2026"
        assert format_number(30.94, "%+.1f") == "+30,9"
        assert format_number(5821, "{:,}") == "5.821"
        assert fmt_qty(Decimal("1234.5")) == "1.234,5"
        assert fmt_price(Decimal("0.5")) == "0,5 €"
    finally:
        reset_language(token)
    assert format_money(123456) == "€1,234.56"
    assert format_date(date(2026, 8, 3)) == "03 Aug 2026"
    assert format_number(30.94, "%+.1f") == "+30.9"
    assert fmt_price(Decimal("1234")) == "€1,234.00"


def test_every_translation_is_filled_in_and_keeps_its_placeholders():
    cat = parse_po((LOCALES_DIR / "pt" / "messages.po").read_text(encoding="utf-8"))
    text = (LOCALES_DIR / "pt" / "messages.po").read_text(encoding="utf-8")
    assert text.count("\nmsgid ") - 1 == len(cat.messages) + len(cat.plurals)  # none empty
    for msgid, msgstr in cat.messages.items():
        assert sorted(PLACEHOLDER.findall(msgid)) == sorted(PLACEHOLDER.findall(msgstr)), msgid
    for msgid, forms in cat.plurals.items():
        assert all("%(num)s" in form for form in forms), msgid


def test_template_texts_are_translated():
    """Every literal _("...") in the templates has a Portuguese translation."""
    known = set(catalog("pt").messages) | set(catalog("pt").plurals)
    literal = re.compile(r'\b_\(\s*"((?:[^"\\]|\\.)*)"')
    missing = []
    for path in (PACKAGE_DIR / "templates").rglob("*.html"):
        for text in literal.findall(path.read_text(encoding="utf-8")):
            text = text.replace('\\"', '"')
            if text not in known:
                missing.append(f"{path.name}: {text}")
    assert missing == []


def _data(client):
    with client.app.state.session_factory() as session:
        bank = Account(name="Conta", type="current", purpose="daily", opening_balance=100000)
        house = Account(name="Casa", type="real_estate", purpose="investment")
        session.add_all([bank, house])
        session.flush()
        session.add(
            Transaction(account_id=bank.id, date=date(2026, 3, 1), amount=-2500, source="manual")
        )
        session.commit()
        return bank.id, house.id


def test_pages_render_in_portuguese(client):
    bank, house = _data(client)
    client.cookies.set("lang", "pt")
    pages = {
        "/": "Património líquido",
        "/accounts": "Contas do dia a dia",
        f"/accounts/{bank}": "Saldo",
        f"/accounts/{house}": "Palavras de correspondência",
        "/accounts/new": "Adicionar uma conta",
        "/portfolio": "Valor do portefólio",
        "/investments": "Investimentos",
        "/investments/assets": "Ativos e preços",
        "/transactions": "Movimentos",
        "/spending": "Gastos",
        "/imports": "Carregar um ficheiro do banco",
        "/imports/rules": "Regras de importação",
    }
    for url, text in pages.items():
        response = client.get(url)
        assert response.status_code == 200, url
        assert text in response.text, url
        assert '<html lang="pt-PT"' in response.text
        assert 'window.I18N_LOCALE = "pt-PT"' in response.text


def test_language_switch_sets_the_cookie_and_goes_back(client):
    response = client.get(
        "/lang/pt", headers={"referer": "http://testserver/accounts"}, follow_redirects=False
    )
    assert response.status_code in (302, 303, 307)
    assert response.headers["location"].endswith("/accounts")
    assert "lang=pt" in response.headers["set-cookie"]
    assert "Ainda sem contas" in client.get("/accounts").text

    # an outside referer is not followed, and an unknown language changes nothing
    response = client.get(
        "/lang/en", headers={"referer": "https://example.com/"}, follow_redirects=False
    )
    assert response.headers["location"] == "/"
    assert client.get("/lang/xx", follow_redirects=False).status_code in (302, 303, 307, 404)


def test_default_language_is_portuguese(client):
    client.cookies.clear()
    assert "Património líquido" in client.get("/").text
