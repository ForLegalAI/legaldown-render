"""Counters, numbering schemes, and label templates (§13.1, §13.2)."""
from __future__ import annotations

import re

from ..style.model import Enumeration, LevelFormat, Numbering, Style, enumeration_levels, qualified_items
from ..tree import NumberingFormats

_ROMAN = (
    (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
    (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"),
)


def format_counter(value: int, counter: str) -> str:
    """*value* (1-based) written in the *counter* style."""
    match counter:
        case "lower-alpha" | "upper-alpha":
            # Bijective base 26: a … z, aa, ab, …
            letters = ""
            while value > 0:
                value, remainder = divmod(value - 1, 26)
                letters = chr(ord("a") + remainder) + letters
            return letters.upper() if counter == "upper-alpha" else letters
        case "lower-roman" | "upper-roman" if 0 < value < 4000:
            numeral = ""
            for amount, symbol in _ROMAN:
                while value >= amount:
                    numeral += symbol
                    value -= amount
            return numeral.upper() if counter == "upper-roman" else numeral
        case _:
            return str(value)


def _level(counter: str, label: str, ref: str) -> LevelFormat:
    return LevelFormat(counter, label, ref)  # type: ignore[arg-type]


#: The built-in heading schemes of §13.1, one format per heading level
#: (LegalDown has five, §4.1).
SCHEMES: dict[str, tuple[LevelFormat, ...]] = {
    "decimal": (
        _level("decimal", "{path}.", "{n}"),
        *(_level("decimal", "{path}", ".{n}") for _ in range(4)),
    ),
    "legal-outline": (
        _level("upper-roman", "{n}.", "{n}"),
        _level("upper-alpha", "{n}.", ".{n}"),
        _level("decimal", "{n}.", ".{n}"),
        _level("lower-alpha", "{n}.", ".{n}"),
        _level("lower-roman", "({n})", "({n})"),
    ),
    "mixed": (
        _level("decimal", "{n}.", "{n}"),
        _level("lower-alpha", "({n})", "({n})"),
        _level("lower-roman", "({n})", "({n})"),
        _level("upper-alpha", "({n})", "({n})"),
        _level("decimal", "({n})", "({n})"),
    ),
}

#: The paragraphs of a section with subsections, in a style that numbers paragraphs "5.1" elsewhere (§13.2).
PLAIN_PARAGRAPH = _level("decimal", "({n})", "({n})")

#: Ordered lists under ``enumeration.ordered: renumber``.
RENUMBERED = _level("decimal", "{n}.", "({n})")


def heading_levels(numbering: Numbering) -> tuple[LevelFormat, ...]:
    """The five level formats for *numbering*: the style's ``levels`` first,
    the scheme's for the rest."""
    preset = SCHEMES.get(numbering.scheme, SCHEMES["decimal"])
    return tuple(numbering.levels[:5]) + preset[len(numbering.levels[:5]):]


_FIELD_RE = re.compile(r"\{(n|path|section)\}")
_EMPTY_SECTION_RE = re.compile(r"\{section\}\.")


def fill(template: str, **values: str) -> str:
    """*template* with ``{n}``, ``{path}``, and ``{section}`` replaced. Any
    other braces are kept as written. When *section* is given as the empty
    string (there is no section number, §13.2), ``{section}`` and ONE
    immediately following ``.`` are removed first, so "{section}.{n}" gives
    "1", the same as the item's designation."""
    if values.get("section") == "":
        template = _EMPTY_SECTION_RE.sub("", template)
    return _FIELD_RE.sub(lambda match: values.get(match.group(1), ""), template)


def extend(designation: str, piece: str, *, spaced: bool) -> str:
    """*designation* followed by *piece*, set off by a space where the
    designation is heading text ("Termination (a)", §13.3)."""
    if not designation:
        return piece.lstrip(".")
    if spaced:
        return f"{designation} {piece.lstrip('.')}"
    return designation + piece


def formats_of(style: Style) -> NumberingFormats:
    """The numbering formats *style* gives (``RenderTree.formats``): those the resolver writes labels and
    designations with, and the DOCX planner builds its numbering from."""
    enumeration = style.enumeration
    if not enumeration.enabled and enumeration.ordered == "renumber":
        # Only a list that a reference needs is enumerated, in the default formats (§13.2).
        enumeration = Enumeration()
    return NumberingFormats(
        scheme=style.numbering.scheme,
        headings=() if style.numbering.scheme == "none" else heading_levels(style.numbering),
        enumerated=enumeration_levels(enumeration),
        qualified=qualified_items(enumeration),
        renumber=RENUMBERED if style.enumeration.ordered == "renumber" else None,
        paragraphs=style.paragraphs.format if style.paragraphs.numbered else None,
        reference=style.references.format,
    )
