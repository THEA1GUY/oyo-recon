"""Unit tests for the money + date normalization utilities."""
from datetime import date, datetime
from decimal import Decimal

from oyorecon.money import parse_money, format_naira
from oyorecon.dates import parse_date, period_key, is_date_like


# --- money -------------------------------------------------------------------
def test_plain_and_commas():
    assert parse_money("1,234,567.89") == Decimal("1234567.89")
    assert parse_money(1234.56) == Decimal("1234.56")


def test_float_dust_removed():
    assert parse_money(33447444.290000004) == Decimal("33447444.29")
    assert parse_money(45542.13370666667) == Decimal("45542.13")


def test_dr_cr_suffix():
    assert parse_money("₦1,234,567.89 DR") == Decimal("-1234567.89")
    assert parse_money("1234.56 CR") == Decimal("1234.56")


def test_accounting_parentheses():
    assert parse_money("(45,000.00)") == Decimal("-45000.00")


def test_currency_symbols_stripped():
    assert parse_money("$1,234.56") == Decimal("1234.56")
    assert parse_money("₦500") == Decimal("500.00")


def test_already_negative():
    assert parse_money("-144.00") == Decimal("-144.00")


def test_blanks_are_none():
    assert parse_money(None) is None
    assert parse_money("") is None
    assert parse_money("   ") is None
    assert parse_money("-") is None


def test_zero_is_not_none():
    assert parse_money(0) == Decimal("0.00")
    assert parse_money("0.00") == Decimal("0.00")


def test_format_money_uses_the_tenants_currency(monkeypatch):
    """Formatting is accounting-style and currency-agnostic: the symbol comes
    from the tenant's configuration, never from the code. Asserting a specific
    currency here is what let ₦ leak into a multi-tenant product."""
    import dataclasses

    from oyorecon import config, money

    for symbol in ("₦", "KSh", "$"):
        # Settings is frozen on purpose — swap the whole object, don't mutate it.
        monkeypatch.setattr(
            config, "settings",
            dataclasses.replace(config.settings, currency_symbol=symbol))
        assert money.format_money(Decimal("1234567.89")) == f"{symbol}1,234,567.89"
        # negatives in parentheses, accounting convention
        assert money.format_money(Decimal("-45000")) == f"({symbol}45,000.00)"
    assert money.format_money(None) == ""


# --- dates -------------------------------------------------------------------
def test_statement_date_format():
    assert parse_date("03-Jan-2025") == date(2025, 1, 3)


def test_excel_datetime_object():
    assert parse_date(datetime(2024, 12, 31, 0, 0)) == date(2024, 12, 31)


def test_iso_and_with_time():
    assert parse_date("2025-01-03") == date(2025, 1, 3)
    assert parse_date("2025-02-01 00:00:00") == date(2025, 2, 1)


def test_garbage_is_none():
    assert parse_date("Bal b/f") is None
    assert parse_date(None) is None


def test_is_date_like():
    assert is_date_like(datetime(2025, 1, 1)) is True
    assert is_date_like("2025-02-01 00:00:00") is True
    assert is_date_like("Office Running") is False


def test_period_key():
    assert period_key(date(2025, 1, 3)) == "2025-01"
    assert period_key(None) is None
