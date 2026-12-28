"""Locale formatting of the values of §10 with Babel's CLDR data
(docs/decisions/0005).

Values are stored canonically in the source — ISO dates, decimal amounts with
a period — and only their display varies by locale. Amounts are handled as
``Decimal`` from the source text and are never rounded or truncated (§10.3):
money is padded to its currency's minor units, and every digit written in
the source is kept (the fraction shows the larger of the two). A duration keeps every digit it is written with too,
and its plural follows the digits it displays (§10.5).

Where Babel does not know the document's language, a value is written as its
source has it, "2026-06-01", "10000 EUR", "30 days", and never in the format of
another language (§10.1).
"""
from __future__ import annotations

import datetime
import decimal
import re
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal

from babel import Locale, UnknownLocaleError
from babel.dates import format_date
from babel.numbers import (
    NumberPattern,
    format_currency,
    get_currency_name,
    get_currency_precision,
    get_currency_unit_pattern,
    parse_pattern,
)
from legaldown.grammar import KNOWN_CURRENCIES

from ..style.model import Values

#: The recognized currencies without a minor unit on the ISO 4217 list, to which no decimals are added (§10.3).
_NO_MINOR_UNIT = frozenset({"XAD", "XAG", "XAU", "XBA", "XBB", "XBC", "XBD", "XDR", "XPD", "XPT", "XSU", "XUA"})

#: CLDR unit-pattern lengths, in the order a missing length is replaced.
_LENGTHS = ("long", "short", "narrow")

#: A letter directly touching a digit, on either side. CLDR's currency
#: spacing puts a no-break space between an alphabetic currency symbol and
#: the digits ("CZK 5.00", "5,00 Kč"); Babel's patterns do not apply it, so
#: it is applied here. A symbol that ends in a sign ("$", "R$", "CA$") has no
#: letter next to the digits and is left alone.
_LETTER_DIGIT = re.compile(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])")


def same_language(locale: Locale, language: str) -> bool:
    """Whether *locale* is one of the document's *language* (§10.1), both as Babel reads them: ``no`` is Norwegian
    in either of its written forms."""
    known = parse_locale(language)
    if known is None:
        return locale.language == re.split(r"[-_]", language)[0].lower()
    norwegian = ("no", "nb", "nn")
    return locale.language == known.language or (language.lower() == "no" and locale.language in norwegian)


def parse_locale(tag: str) -> Locale | None:
    """The Babel locale for a BCP 47 *tag* (``cs-CZ``, ``en``), or None."""
    try:
        return Locale.parse(tag.replace("-", "_"))
    except (UnknownLocaleError, ValueError, TypeError):
        return None


def language_locale(language: str) -> Locale | None:
    """The Babel locale for a document's *language*, without the script or region that Babel does not know with it:
    ``de-CZ`` is German, ``zh-Hant-XX`` Chinese in traditional characters. None for a language there are no formats of."""
    parts = re.split(r"[-_]", language)
    tries = ([language], parts[:2], parts[:1])
    return next((found for each in tries if (found := parse_locale("-".join(each))) is not None), None)


@contextmanager
def _exact(value: str) -> Iterator[None]:
    """A decimal context in which the amount *value* is never rounded (§10.3).

    The default context carries 28 significant digits: Babel's quantizing then
    rounds a longer fraction and raises ``InvalidOperation`` for an integer of
    28 digits or more. ``Decimal(value)`` itself is always exact; the
    precision here covers every digit of the source plus a margin for the
    digits formatting adds (padding to a currency's minor units). With it no
    operation on a valid amount can signal, so no trap is relaxed: one that
    fired would be a bug, and surfaces as ``InternalError``.
    """
    precision = max(28, len(value) + 8)
    context = decimal.Context(prec=precision, rounding=decimal.ROUND_HALF_EVEN,
                              Emin=decimal.MIN_EMIN, Emax=decimal.MAX_EMAX)
    with decimal.localcontext(context):
        yield


def _unit_patterns(locale: Locale, unit_id: str, length: str) -> dict[str, str]:
    """The CLDR patterns of *unit_id* at *length* in *locale*, by plural
    category (``one``, ``few``, ``other``, …), empty when there are none. The
    "per unit" form (``per``) is not a plural category and is left out.

    Babel 2.x has no public API for a pattern by plural category: ``format_unit``
    formats the number itself, rounding it to 3 decimals, and prints the unit
    id when a length has no pattern. ``Locale._data`` is the one place the
    patterns can be read, and it is read only here. Babel has already merged
    the data a regional locale inherits into it, so no parent is looked up.
    """
    lengths = locale._data.get("unit_patterns", {}).get(unit_id, {})  # noqa: SLF001
    patterns = lengths.get(length, {})
    return {category: pattern for category, pattern in patterns.items() if category != "per"}


_PLURAL_FRACTION_DIGITS = 30
"""Fraction digits kept when the plural category of a value with a huge
fraction is computed from a shortened copy (see :func:`_plural_category`)."""


def _truncated_fraction(value: Decimal) -> Decimal:
    """*value* with its fraction cut to its first :data:`_PLURAL_FRACTION_DIGITS`
    digits (cut, not rounded), so the integer part stays exact and a value that
    had a fraction still has one (CLDR's operand ``v`` stays non-zero). The
    digits are rearranged, not computed with, so no precision limit applies."""
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int) or exponent >= -_PLURAL_FRACTION_DIGITS:
        return value
    keep = len(digits) + exponent + _PLURAL_FRACTION_DIGITS
    digits = digits[:keep] if keep > 0 else (0,)
    return Decimal((sign, digits, -_PLURAL_FRACTION_DIGITS))


def _plural_category(locale: Locale, value: Decimal) -> str:
    """The CLDR plural category of *value* in *locale*.

    CLDR's plural operands of a value are its integer and fraction digits read
    as integers, and Python refuses to convert a string of more than 4300 digits
    to an int (``ValueError``). For a value whose fraction is that long the
    category is computed from the same value with its fraction cut to its first
    30 digits: that keeps the integer part and the fact that there is a
    fraction, which is what the category depends on in practice ("1,333..." is
    ``many`` in Czech, Slovak and Lithuanian, not ``other``). A value whose
    integer part is itself too long has no category that can be computed, and
    ``other`` it is. The limit is not raised: ``sys.set_int_max_str_digits`` is
    process-wide.
    """
    for candidate in (value, _truncated_fraction(value)):
        try:
            return locale.plural_form(candidate)
        except ValueError:
            continue
    return "other"


def _duration_pattern(locale: Locale, unit_id: str, length: str, value: Decimal) -> str | None:
    """The CLDR pattern for a duration of *value*, or None when the language has none.

    A raw unit id (``duration-day``) is never the answer. The lookup goes:
    the requested length, then the other lengths (long, short, narrow); then the
    same for the locale's language alone. In each set of
    patterns the plural category of *value* is used, or ``other`` when the set
    has no pattern for that category. The category comes from the locale
    whose pattern is used, because it is that locale's grammar.
    """
    lengths = (length, *(other for other in _LENGTHS if other != length))
    candidates = [locale]
    language = parse_locale(locale.language)
    if language is not None and str(language) != str(locale):
        candidates.append(language)
    for candidate in candidates:
        category = _plural_category(candidate, value)
        for each in lengths:
            patterns = _unit_patterns(candidate, unit_id, each)
            pattern = patterns.get(category) or patterns.get("other")
            if pattern:
                return pattern
    return None


class Formatter:
    """Formats values for one locale and one style's ``values`` settings; without a *locale*, as their source writes
    them (§10.1)."""

    def __init__(self, locale: Locale | None, values: Values) -> None:
        self.locale = locale
        self.values = values

    @property
    def tag(self) -> str:
        return str(self.locale).replace("_", "-") if self.locale is not None else ""

    def date(self, value: str) -> str:
        """An ISO 8601 date (already validated) for display."""
        if self.locale is None:
            return value
        return format_date(datetime.date.fromisoformat(value), format=self.values.date, locale=self.locale)

    def _number(self, value: str, locale: Locale) -> str:
        """A number with the separators of *locale*, keeping every digit written after the decimal point."""
        decimals = len(value.partition(".")[2])
        pattern = parse_pattern(locale.decimal_formats[None].pattern)
        pattern.frac_prec = (decimals, decimals)
        return pattern.apply(Decimal(value), locale, decimal_quantization=False)

    def money(self, amount: str, currency: str) -> str:
        """A money amount (already validated) with its currency. A code that is not a recognized one stands after the
        amount as it is written, and no decimals are added (§10.3)."""
        if self.locale is None:
            return f"{amount} {currency}"
        with _exact(amount):
            if currency not in KNOWN_CURRENCIES:
                return f"{self._number(amount, self.locale)}\u00a0{currency}"
            return self._money(amount, currency, self.locale)

    def _money(self, amount: str, currency: str, locale: Locale) -> str:
        value = Decimal(amount)
        mode = self.values.money
        if mode == "name":
            source = locale.decimal_formats[None].pattern
        else:
            source = locale.currency_formats["standard"].pattern
            if mode == "code" and "¤¤" not in source:
                source = source.replace("¤", "¤¤")
        # Fraction digits shown: the currency's minor units, or every digit
        # written when there are more (§10.3). Babel's own quantizing would
        # drop a trailing zero beyond the minor units ("1.500" EUR), so the
        # digit count is fixed in the pattern, and currency_digits is off.
        pattern = parse_pattern(source)
        minor = 0 if currency in _NO_MINOR_UNIT else get_currency_precision(currency)
        digits = max(minor, len(amount.partition(".")[2]))
        pattern.frac_prec = (digits, digits)
        if mode == "name":
            return self._money_name(value, currency, pattern, locale)
        text = format_currency(value, currency, format=pattern, locale=locale, currency_digits=False,
                               format_type="standard", decimal_quantization=False)
        # CLDR spaces an alphabetic symbol or code from the digits, on
        # whichever side it stands ("USD 10,000.00", "10 000,00 CZK").
        return _LETTER_DIGIT.sub("\u00a0", text)

    def _money_name(self, value: Decimal, currency: str, pattern: NumberPattern, locale: Locale) -> str:
        """*value* with the currency's name ("1,234.50 euros"), through Babel
        unless the plural category of *value* cannot be computed from its own
        digits (see :func:`_plural_category`): Babel's own lookup of the unit
        pattern would then fail, so the pattern and name are put together here,
        the way Babel does it (``_format_currency_long_name``), for the
        category of the value with its fraction shortened (``other`` when even
        that fails)."""
        try:
            locale.plural_form(value)
        except ValueError:
            number = pattern.apply(value, locale, currency=currency, currency_digits=False,
                                   decimal_quantization=False)
            shortened = _truncated_fraction(value)
            try:
                unit_pattern = get_currency_unit_pattern(currency, count=shortened, locale=locale)
            except ValueError:
                unit_pattern = get_currency_unit_pattern(currency, locale=locale)
            return unit_pattern.format(number, get_currency_name(currency, count=shortened, locale=locale))
        return format_currency(value, currency, format=pattern, locale=locale, currency_digits=False,
                               format_type="name", decimal_quantization=False)

    def duration(self, value: str, unit: str) -> str | None:
        """A duration (already validated) of a *unit* in the singular, "month", with every digit as written ("0.0001
        days"), its plural chosen from those digits as CLDR defines it ("1.0 days" in English, "2,5 roku" in Czech). None
        when the language has no pattern for the unit: :meth:`written_duration` stands in."""
        if self.locale is None:
            return self.written_duration(value, unit)
        with _exact(value):
            pattern = _duration_pattern(self.locale, f"duration-{unit}", self.values.duration, Decimal(value))
            return None if pattern is None else pattern.replace("{0}", self._number(value, self.locale))

    @staticmethod
    def written_duration(value: str, unit: str) -> str:
        """A duration as its source writes it, the unit in the singular for exactly ``1`` (§10.1)."""
        return f"{value} {unit}" if value == "1" else f"{value} {unit}s"
