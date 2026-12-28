"""Value formatting (§10, §13.5): money, dates and durations in a locale.

Money keeps every digit it was written with and is padded to the currency's
minor units, never rounded. A duration keeps its digits and takes the plural
of the value shown, and no raw CLDR unit id is ever printed: a locale without
a pattern falls back within its language, and else the value is written as in
the source, never in the format of another language (§10.1).
"""
from __future__ import annotations

import re

import pytest
from conftest import FRONT

from legaldown_render import render
from legaldown_render.resolve import Formatter, parse_locale
from legaldown_render.style.model import Values

#: The units of §10.5, in the singular.
DURATION_UNITS = ("day", "week", "month", "year", "hour", "minute", "second")


def formatter(tag: str, **values: str) -> Formatter:
    locale = parse_locale(tag)
    assert locale is not None
    return Formatter(locale, Values(**values))


# -- Money: exact amounts (§10.3) ------------------------------------------------

def test_money_is_padded_never_rounded() -> None:
    en = formatter("en-US")
    assert en.money("10000", "USD") == "$10,000.00"
    assert en.money("1234.567", "EUR") == "€1,234.567"
    assert en.money("5", "JPY") == "¥5"


@pytest.mark.parametrize("digits", [29, 40, 60])
def test_long_integers_format_exactly(digits: int) -> None:
    value = "1234567890" * 6
    value = value[:digits]
    grouped = f"{int(value):,}"
    en = formatter("en-US")
    assert en.duration(value, "day") == f"{grouped} days"
    assert en.money(value, "USD") == f"${grouped}.00"
    assert formatter("en-US", money="code").money(value, "USD") == f"USD\xa0{grouped}.00"
    assert formatter("en-US", money="name").money(value, "USD") == f"{grouped}.00 US dollars"


def test_long_fraction_keeps_every_digit() -> None:
    fraction = "1234567891" * 4
    en = formatter("en-US")
    assert en.duration("0." + fraction, "day") == f"0.{fraction} days"
    assert en.money("1." + fraction, "EUR") == "€1." + fraction
    assert en.duration("1" * 29 + ".5", "day") == f"{int('1' * 29):,}.5 days"


def test_long_amount_renders_end_to_end() -> None:
    source = "---\ntitle: T\n---\nPay {{money: " + "9" * 29 + " USD}} {{money: 12345678901234567890123456789.1234567890123456789 USD}}.\n"
    output = render(source, format="text", locale="en-US").output
    assert f"{int('9' * 29):,}" in output
    assert "12,345,678,901,234,567,890,123,456,789.1234567890123456789" in output


@pytest.mark.parametrize(("amount", "currency", "expected"), [
    ("1.1230", "EUR", "€1.1230"),
    ("1.500", "EUR", "€1.500"),
    ("1.50", "EUR", "€1.50"),
    ("5", "EUR", "€5.00"),
    ("5.5", "EUR", "€5.50"),
    ("5", "JPY", "¥5"),
    ("0.125", "JPY", "¥0.125"),
    ("5.0", "JPY", "¥5.0"),
    ("1234.5670", "USD", "$1,234.5670"),
])
def test_money_fraction_digits_symbol(amount: str, currency: str, expected: str) -> None:
    assert formatter("en-US").money(amount, currency) == expected


def test_money_fraction_digits_code_and_name() -> None:
    code = formatter("en-US", money="code")
    name = formatter("en-US", money="name")
    assert code.money("1.500", "EUR") == "EUR\xa01.500"
    assert code.money("5", "EUR") == "EUR\xa05.00"
    assert code.money("0.125", "JPY") == "JPY\xa00.125"
    assert code.money("5", "JPY") == "JPY\xa05"
    assert name.money("1.500", "EUR") == "1.500 euros"
    assert name.money("5", "EUR") == "5.00 euros"
    assert name.money("0.125", "JPY") == "0.125 Japanese yen"
    assert name.money("5", "JPY") == "5 Japanese yen"


def test_money_trailing_zeros_in_other_locales_and_long_amounts() -> None:
    assert formatter("cs-CZ").money("1.500", "CZK") == "1,500\xa0Kč"
    assert formatter("de", money="code").money("1.1230", "EUR") == "1,1230\xa0EUR"
    assert formatter("en-US").money("1" * 40 + ".1230", "EUR") == f"€{int('1' * 40):,}.1230"


# -- Money: how the currency is shown --------------------------------------------

def test_money_display_styles() -> None:
    assert formatter("en-US", money="code").money("10", "USD") == "USD\xa010.00"
    assert formatter("en-US", money="name").money("10", "USD") == "10.00 US dollars"


@pytest.mark.parametrize(("tag", "currency", "expected"), [
    ("en", "CZK", "CZK\xa05.00"),
    ("en", "CHF", "CHF\xa05.00"),
    ("en", "USD", "$5.00"),
    ("en", "EUR", "€5.00"),
    ("pt-BR", "BRL", "R$\xa05,00"),
    ("en", "CAD", "CA$5.00"),
    ("cs", "CZK", "5,00\xa0Kč"),
])
def test_symbol_mode_spacing(tag: str, currency: str, expected: str) -> None:
    assert formatter(tag).money("5", currency) == expected


def test_symbol_after_the_digits_is_spaced_too() -> None:
    # Whatever the locale puts after the amount, a letter never touches a digit.
    for tag in ("en", "de", "fr", "cs", "pl", "sv", "ja", "ru", "pt-PT", "es", "nl", "it"):
        for currency in ("CZK", "CHF", "USD", "EUR", "SEK", "PLN", "XAF"):
            text = formatter(tag).money("5", currency)
            assert not re.search(r"[^\W\d_]\d|\d[^\W\d_]", text), (tag, currency, text)


def test_code_mode_still_spaced() -> None:
    assert formatter("en", money="code").money("5", "CZK") == "CZK\xa05.00"
    assert formatter("de", money="code").money("5", "CZK") == "5,00\xa0CZK"


# -- Durations: digits and plural ------------------------------------------------

def test_long_duration_keeps_every_digit() -> None:
    assert formatter("en-US").duration("1" * 40, "day") == f"{int('1' * 40):,} days"
    assert formatter("en-US").duration("0." + "1" * 40, "day") == "0." + "1" * 40 + " days"


@pytest.mark.parametrize(("tag", "value", "unit", "expected"), [
    ("en", "0.0001", "day", "0.0001 days"),
    ("en", "1.23456", "year", "1.23456 years"),
    ("en", "1", "day", "1 day"),
    ("en", "1.0", "day", "1.0 days"),
    ("en", "12", "month", "12 months"),
    ("cs", "1", "year", "1 rok"),
    ("cs", "2", "year", "2 roky"),
    ("cs", "5", "year", "5 let"),
    ("cs", "2.5", "year", "2,5 roku"),
    ("de", "1.50", "week", "1,50 Wochen"),
])
def test_duration_digits_and_plural(tag: str, value: str, unit: str, expected: str) -> None:
    assert formatter(tag).duration(value, unit) == expected


# -- Fractions beyond Python's int/str digit limit: the plural follows the first digits ----

LONG = "2" * 4400


def test_a_duration_with_a_4400_digit_fraction_renders() -> None:
    output = render(FRONT + f"# A\n\n{{{{duration: 1.{LONG} days}}}}", format="text").output
    assert f"1.{LONG} days" in output


def test_a_money_amount_in_name_mode_with_a_4400_digit_fraction_renders() -> None:
    output = render(FRONT + f"# A\n\n{{{{money: 1.{LONG} EUR}}}}", format="text",
                    overrides={"values.money": "name"}).output
    assert f"1.{LONG} euros" in output


def test_a_4400_digit_fraction_uses_the_many_category_in_czech() -> None:
    # The category comes from the first 30 fraction digits, so it is the
    # "many" of "2,5 dne", not "other" (" dnů").
    output = render(FRONT + f"# A\n\n{{{{duration: 1.{LONG} days}}}}", format="text", locale="cs-CZ").output
    assert output.rstrip().endswith(" dne")


@pytest.mark.parametrize("unit", ["day", "year", "week"])
@pytest.mark.parametrize("locale", ["cs", "sk", "lt", "pl", "ru", "en"])
def test_a_huge_fraction_has_the_unit_form_of_its_first_digits(locale: str, unit: str) -> None:
    fmt = formatter(locale)
    huge = fmt.duration("1." + "3" * 4400, unit)
    short = fmt.duration("1." + "3" * 40, unit)
    assert huge.replace("3" * 4400, "") == short.replace("3" * 40, "")


def test_a_huge_fraction_is_many_in_czech() -> None:
    fmt = formatter("cs")
    assert fmt.duration("1." + "3" * 4400, "day").endswith(" dne")
    assert fmt.duration("1." + "3" * 40, "day").endswith(" dne")


def test_a_huge_fraction_of_zeros_ending_in_a_digit_keeps_its_fraction() -> None:
    # Cut to 30 digits it is "1.000...0": still a fraction (v != 0), so "many" in Czech.
    value = "1." + "0" * 4399 + "1"
    assert formatter("cs").duration(value, "day").rsplit(" ", 1)[-1] == "dne"


def test_a_name_mode_money_amount_with_a_huge_fraction_uses_the_form_of_its_first_digits() -> None:
    fmt = formatter("cs", money="name")
    huge = fmt.money("1." + "3" * 4400, "EUR")
    short = fmt.money("1." + "3" * 40, "EUR")
    assert huge.replace("3" * 4400, "") == short.replace("3" * 40, "")
    assert huge.endswith("eura")  # "many", not the "other" form "eur"


def test_an_integer_part_beyond_the_limit_falls_back_to_other() -> None:
    # No category can be computed (not even from the first digits): "other" ("dnů" in Czech).
    other = formatter("cs").duration("1.5", "day").rsplit(" ", 1)[-1]
    assert other == "dne"
    assert formatter("cs").duration("1" * 4400, "day").endswith(" dnů")


# -- CLDR duration patterns and the English fallback -----------------------------

@pytest.mark.parametrize("tag", ["pt-BR", "ja", "zh", "ko", "it", "tr", "nl", "cs", "de", "sk", "pl", "en"])
@pytest.mark.parametrize("length", ["long", "short", "narrow"])
@pytest.mark.parametrize("value", ["1", "2", "5", "1.5"])
def test_no_cldr_unit_id_is_ever_printed(tag: str, length: str, value: str) -> None:
    f = formatter(tag, duration=length)
    for unit in DURATION_UNITS:
        text = f.duration(value, unit)
        assert "duration-" not in text
        assert value.replace(".", f.locale.number_symbols["latn"]["decimal"]) in text


def test_pt_br_long_falls_back_to_the_short_pattern() -> None:
    pt = formatter("pt-BR")
    assert pt.duration("30", "day") == "30 dias"
    assert pt.duration("12", "month") == "12 meses"
    assert pt.duration("1", "year") == "1 ano"


def test_fallback_goes_to_the_other_length_first() -> None:
    # cs has a long and a narrow pattern: narrow is asked, narrow is used.
    assert formatter("cs", duration="narrow").duration("30", "day") == "30 d."
    # zh has only "short": long and narrow fall back to it, still Chinese.
    assert formatter("zh", duration="long").duration("30", "day") == "30天"
    assert formatter("zh", duration="narrow").duration("30", "day") == "30天"


def test_a_unit_without_a_pattern_in_the_language_is_never_formatted_in_another(monkeypatch: pytest.MonkeyPatch) -> None:
    _without_czech_units(monkeypatch)
    f = formatter("cs")
    assert f.duration("5", "day") is None
    assert (f.written_duration("5", "day"), f.written_duration("1", "day")) == ("5 days", "1 day")
    assert f.written_duration("1.5", "year") == "1.5 years"


def _without_czech_units(monkeypatch: pytest.MonkeyPatch) -> None:
    from legaldown_render.resolve import values

    real = values._unit_patterns
    # A Czech locale without any duration pattern (Babel's data has none such).
    monkeypatch.setattr(values, "_unit_patterns",
                        lambda locale, unit, length: {} if locale.language == "cs" else real(locale, unit, length))


def test_a_missing_pattern_is_reported_once_for_each_unit_by_the_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    _without_czech_units(monkeypatch)
    source = ("---\ntitle: T\nlanguage: cs\n---\n"
              "Lhůta {{duration: 5 days}} a {{duration: 6 days}} a {{duration: 2 months}}.\n")
    result = render(source, format="text")
    fallbacks = [d for d in result.diagnostics if d.rule == "render-locale-fallback"]
    assert len(fallbacks) == 2 and "day" in fallbacks[0].message and "month" in fallbacks[1].message
    assert all(d.level == "warning" for d in fallbacks)
    assert "5 days a 6 days a 2 months" in result.output


def test_normal_locales_emit_no_fallback_warning() -> None:
    for language in ("cs", "pt-BR", "ja", "en"):
        source = f"---\ntitle: T\nlanguage: {language}\n---\nX {{{{duration: 5 days}}}}.\n"
        result = render(source, format="text")
        assert not [d for d in result.diagnostics if d.rule == "render-locale-fallback"], language


# -- Locales ---------------------------------------------------------------------

def test_locales() -> None:
    cs = formatter("cs-CZ")
    assert cs.date("2026-06-01") == "1. června 2026"
    assert cs.duration("12", "month") == "12 měsíců"
    assert cs.money("10000", "CZK") == "10\xa0000,00\xa0Kč"
    assert formatter("de").duration("1", "year") == "1 Jahr"
    assert formatter("en-GB", date="short").date("2026-06-01") == "01/06/2026"


def test_unknown_locale() -> None:
    assert parse_locale("xx-YY") is None


def test_without_a_locale_a_value_is_written_as_its_source_has_it() -> None:
    f = Formatter(None, Values())
    assert (f.date("2026-06-01"), f.money("10000.5", "EUR")) == ("2026-06-01", "10000.5 EUR")
    assert (f.duration("1", "month"), f.duration("1.0", "month"), f.duration("12", "month")) == (
        "1 month", "1.0 months", "12 months")


def test_a_language_babel_does_not_know_prints_values_as_written_and_says_so() -> None:
    source = ("---\ntitle: T\nlanguage: tlh\n---\n{{date: 2026-06-01}}, {{money: 10000.5 EUR}}, {{duration: 1 month}}, "
              "{{duration: 30 days}}\n")
    result = render(source, format="text")
    assert "2026-06-01, 10000.5 EUR, 1 month, 30 days" in result.output
    assert [d.level for d in result.diagnostics if d.rule == "render-locale-fallback"] == ["warning"]


@pytest.mark.parametrize(("locale", "expected"), [("en-GB", "1 June 2026"), ("de", "June 1, 2026")])
def test_a_locale_formats_the_values_of_its_own_language_only(locale: str, expected: str) -> None:
    # §10.1: a German date in an English document would be one in the format of another language.
    result = render("---\ntitle: T\nlanguage: en\n---\nOn {{date: 2026-06-01}}.\n", format="text", locale=locale)
    assert expected in result.output
    assert ("render-locale-fallback" in {d.rule for d in result.diagnostics}) == (locale == "de")


def test_a_document_without_a_language_takes_any_locale_and_english_by_default() -> None:
    source = "---\ntitle: T\n---\nOn {{date: 2026-06-01}}.\n"
    assert "June 1, 2026" in render(source, format="text").output
    assert "1. Juni 2026" in render(source, format="text", locale="de").output


def test_a_code_that_is_not_recognized_stands_after_the_amount_as_written() -> None:
    assert formatter("en").money("1000", "XYZ") == "1,000\xa0XYZ"


def test_a_currency_without_minor_units_takes_no_decimals() -> None:
    assert formatter("en", money="code").money("5", "XAU") == "XAU\xa05"


@pytest.mark.parametrize(("language", "shown"), [
    ("de-CZ", "1. Juni 2026 1.000,00\xa0€"), ("en-EU", "June 1, 2026 €1,000.00"), ("zh-Hant-XX", "2026年6月1日 €1,000.00"),
    ("cs-x-foo", "1. června 2026 1\xa0000,00\xa0€"), ("xx-CZ", "2026-06-01 1000 EUR"),
])
def test_a_region_without_formats_keeps_those_of_the_language(language: str, shown: str) -> None:
    source = f"---\ntitle: T\nlanguage: {language}\n---\n\n# A\n\n{{{{date: 2026-06-01}}}} {{{{money: 1000 EUR}}}}\n"
    result = render(source, format="text")
    assert result.output.splitlines()[-1] == shown
    assert ("render-locale-fallback" in {d.rule for d in result.diagnostics}) is (language == "xx-CZ")
