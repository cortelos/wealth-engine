import pytest

from wealth_engine.money import MoneyError, cents_to_input, format_money, parse_money


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("0", 0),
        ("12", 1200),
        ("12.5", 1250),
        ("12,50", 1250),
        ("1234.56", 123456),
        ("1.234,56", 123456),
        ("1,234.56", 123456),
        ("€ 200.000,00", 20000000),
        ("-42,10", -4210),
        ("200000", 20000000),
    ],
)
def test_parse_money(text, cents):
    assert parse_money(text) == cents


@pytest.mark.parametrize("text", ["", "abc", "12,3,4,5x", "€"])
def test_parse_money_rejects_garbage(text):
    with pytest.raises(MoneyError):
        parse_money(text)


def test_format_money():
    assert format_money(123456) == "€1,234.56"
    assert format_money(-20000000) == "−€200,000.00"
    assert format_money(0) == "€0.00"
    assert cents_to_input(123456) == "1234.56"
