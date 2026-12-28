"""Numbering and labels (§13.1–§13.3): counter formats, filling a label
template (an empty ``{section}`` drops its field and its dot, so that a count
without a section number reads "1", not ".1"), and the preamble, whose lists
take no section-qualified numbers."""
from __future__ import annotations

import pytest
from conftest import html, text

from legaldown_render.resolve.numbering import extend, fill, format_counter

# -- Counters and templates ------------------------------------------------------

@pytest.mark.parametrize(("value", "counter", "expected"), [
    (1, "lower-alpha", "a"), (26, "lower-alpha", "z"), (27, "lower-alpha", "aa"), (3, "upper-alpha", "C"),
    (4, "lower-roman", "iv"), (14, "upper-roman", "XIV"), (7, "decimal", "7"),
])
def test_counters(value: int, counter: str, expected: str) -> None:
    assert format_counter(value, counter) == expected


def test_fill_and_extend() -> None:
    assert fill("{section}.{n} {other}", n="2", section="5") == "5.2 {other}"
    assert extend("", ".1", spaced=False) == "1"
    assert extend("2.1", "(b)", spaced=False) == "2.1(b)"
    assert extend("Termination", "(a)", spaced=True) == "Termination (a)"


def test_fill_drops_an_empty_section_with_one_following_dot() -> None:
    assert fill("{section}.{n}", n="1", section="") == "1"
    assert fill("{section}.{n}", n="1", section="2") == "2.1"
    # Only ONE dot goes with the field.
    assert fill("{section}..{n}", n="1", section="") == ".1"


def test_fill_keeps_other_text_of_an_empty_section_as_written() -> None:
    # No dot right after the field: the field alone is removed, as before.
    assert fill("({section}){n}", n="a", section="") == "()a"
    assert fill("{section}", n="1", section="") == ""


def test_fill_without_a_section_value_keeps_the_dot() -> None:
    # The rule applies only when the section value is given and empty.
    assert fill("{section}.{n}", n="1") == ".1"


# -- Preamble list items ----------------------------------------------------------

PREAMBLE_AND_SECTION = (
    "\nPreamble.\n\n- first pre\n- second pre\n\n# A {#a}\n\n- in a\n"
)


def test_a_preamble_list_takes_no_section_number_in_text() -> None:
    output = text(PREAMBLE_AND_SECTION, style="continental")
    assert "a) first pre" in output
    assert "b) second pre" in output
    assert not any(line.startswith(".") for line in output.splitlines())


def test_a_preamble_list_takes_no_section_number_in_html() -> None:
    output = html(PREAMBLE_AND_SECTION, style="continental")
    assert '<span class="ld-label">a)</span><div class="ld-item"><p class="ld-p">first pre</p>' in output
    assert '<span class="ld-label">b)</span><div class="ld-item"><p class="ld-p">second pre</p>' in output
    assert 'class="ld-label">.1<' not in output


def test_a_list_in_a_section_keeps_its_section_prefix() -> None:
    output = text(PREAMBLE_AND_SECTION, style="continental")
    assert "1.1 in a" in output
    html_output = html(PREAMBLE_AND_SECTION, style="continental")
    assert '<span class="ld-label">1.1</span><div class="ld-item"><p class="ld-p">in a</p>' in html_output


def test_a_count_without_a_section_number_stands_alone() -> None:
    # §13.2: under the none scheme there is no number to put before the count.
    output = text("# A {#a}\n\n- in a {#i}\n- b\n\nSee {{ref: i}}.\n", style="continental",
                  overrides={"numbering.scheme": "none"})
    assert "1 in a" in output and "See A 1." in output


def test_section_qualified_items_count_through_the_whole_section() -> None:
    output = text("# A\n\n- one\n  - deep\n\nText.\n\n- two\n\n# B\n\n- own\n\n## C\n\n- sub\n", style="continental")
    for label in ("1.1 one", "a) deep", "1.2 two", "a) own", "2.1.1 sub"):  # 2.1 is a subsection's number
        assert label in output


def test_a_list_goes_on_after_the_level_of_its_heading_under_the_mixed_scheme() -> None:
    output = text("# A\n\n- one\n\n## B\n\n- two\n  - deep\n", overrides={"numbering.scheme": "mixed"})
    for label in ("(a) one", "(i) two", "(A) deep"):
        assert label in output


@pytest.mark.parametrize(("depth", "label"), list(enumerate(["(a)", "(i)", "(A)", "(1)", "(I)", "(a)"])))
def test_the_default_enumeration_by_level(depth: int, label: str) -> None:
    source = "# A\n\n" + "".join("  " * level + f"- level {level}\n" for level in range(6))
    assert f"{label} level {depth}" in text(source)
