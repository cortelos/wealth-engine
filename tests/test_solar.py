from datetime import date

from sqlalchemy import select

from wealth_engine.models import SolarReading, SolarSystem, SolarTariff
from wealth_engine.services import solar


def _tariff(**kw):
    base = dict(
        valid_from=date(2025, 5, 1),
        offpeak=0.0945,
        peak=0.1846,
        vat_pct=23.0,
        summer_offpeak=0.55,
        winter_offpeak=0.25,
        sale_price=0.04,
    )
    return SolarTariff(**(base | kw))


def test_grid_price_by_season_matches_the_sheet():
    t = _tariff()
    assert round(solar.grid_price(t, "2026-07"), 3) == 0.166
    assert round(solar.grid_price(t, "2026-11"), 3) == 0.199
    assert solar.is_summer("2026-04") and not solar.is_summer("2026-03")


def test_summary_break_even():
    system = SolarSystem(name="P", start=date(2025, 5, 21), investment=540000)
    system.tariffs = [_tariff()]
    system.readings = [
        SolarReading(
            month="2025-06", used_kwh=466, sold_kwh=169, used_price=0.154, sale_price=0.05
        ),
        SolarReading(month="2025-11", used_kwh=190, sold_kwh=14),  # tariff prices
    ]
    s = solar.summary(system, today=date(2025, 12, 15))
    june, nov = s.rows
    assert round(june.total, 2) == round(466 * 0.154 + 169 * 0.05, 2)
    assert nov.used_price == solar.grid_price(system.tariffs[0], "2025-11")
    assert round(nov.earned, 2) == 0.56
    assert s.days == (date(2025, 12, 15) - date(2025, 5, 21)).days
    assert abs(s.per_year - s.total / s.days * 365) < 1e-9
    assert abs(s.break_even_years - 5400 / s.per_year) < 1e-9
    assert s.chart()["cumulative"][-1] == round(s.total, 2)


def test_parse_number():
    assert solar.parse_number("0,0945") == 0.0945
    assert solar.parse_number("1.037,5") == 1037.5
    assert solar.parse_number("466") == 466
    assert solar.parse_number("") is None


def test_solar_page_flow_no_duplicate_months(client):
    assert client.get("/solar").status_code == 200
    r = client.post(
        "/solar/system",
        data={"name": "Painéis", "start": "2025-05-21", "investment": "5.400,00"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    client.post(
        "/solar/tariffs",
        data={
            "valid_from": "2025-05-01",
            "offpeak": "0,0945",
            "peak": "0,1846",
            "vat_pct": "23",
            "summer_offpeak": "55",
            "winter_offpeak": "25",
            "sale_price": "0,04",
        },
    )
    client.post("/solar/readings", data={"month": "2025-06", "used_kwh": "466", "sold_kwh": "169"})
    client.post("/solar/readings", data={"month": "2025-06", "used_kwh": "470", "sold_kwh": "169"})
    with client.app.state.session_factory() as session:
        rows = session.scalars(select(SolarReading)).all()
        assert len(rows) == 1 and rows[0].used_kwh == 470
        t = session.scalar(select(SolarTariff))
        assert t.summer_offpeak == 0.55
    body = client.get("/solar").text
    assert "Painéis" in body and "Break even" in body and "solar-total" in body


def test_chart_12_month_average_skips_the_partial_month():
    system = SolarSystem(name="P", start=date(2025, 1, 1), investment=100000)
    system.tariffs = [_tariff()]
    system.readings = [
        SolarReading(month=f"2025-{m:02d}", used_kwh=0, sold_kwh=100, sale_price=1.0)
        for m in range(1, 13)
    ] + [SolarReading(month="2026-01", used_kwh=0, sold_kwh=10, sale_price=1.0)]
    avg = solar.summary(system, today=date(2026, 1, 10)).chart()["avg12"]
    assert avg[10] is None and avg[11] == 100 and avg[12] is None
