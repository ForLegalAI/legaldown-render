"""Designations under the ``none`` scheme (§13.3): a section is designated by its heading, which is
plain text (§4.1), and its items and paragraphs follow, set off by a space; what a reference shows of a
heading that is too long; and terms that refer to each other, which are cut at the same limits under
every scheme."""
from __future__ import annotations

import pytest
from conftest import FRONT

from legaldown_render import RenderResult, render

NONE = {"numbering.scheme": "none"}


def rules(result: RenderResult) -> list[str]:
    return [d.rule for d in result.diagnostics if d.rule.startswith("render-")]


def run(body: str, **overrides: object) -> RenderResult:
    return render(FRONT + body, format="text", overrides={**NONE, **overrides})


def designations(body: str, **overrides: object) -> list[str]:
    return [s.designation for s in run(body, **overrides).tree.sections]


def shown(result: RenderResult) -> str:
    return next(line for line in result.output.splitlines() if line.startswith("See "))


# -- What a heading designates ---------------------------------------------------

def test_a_section_is_designated_by_its_heading() -> None:
    body = "# Overview {#ov}\n\n## Fees &amp; Costs {#fees}\n\nSee {{ref: ov}} and {{ref: fees}}.\n"
    assert designations(body) == ["Overview", "Fees & Costs"]
    assert shown(run(body)) == "See Overview and Fees & Costs."


def test_a_reference_format_applies_to_the_heading_text() -> None:
    result = run("# A {#a}\n\nSee {{ref: a}}.\n", **{"references.format": "'{designation}'"})
    assert shown(result) == "See 'A'."


def test_a_directive_in_a_heading_is_designated_by_its_marker_and_never_resolved() -> None:
    # A heading that names another cannot lead back to itself: it is an Error, and only its marker is shown.
    result = run("# A {{ref: b}} {#a}\n\n# B {{ref: a}} {#b}\n\nSee {{ref: a}}.\n")
    assert [s.designation for s in result.tree.sections] == ["A [INVALID DIRECTIVE: ref]", "B [INVALID DIRECTIVE: ref]"]
    assert shown(result) == "See A [INVALID DIRECTIVE: ref]."
    assert [d.level for d in result.diagnostics if d.rule == "heading-not-plain"] == ["error", "error"]
    assert rules(result) == []


def test_white_space_in_a_heading_is_collapsed() -> None:
    assert designations("# Pay  by   now {#a}\n") == ["Pay by now"]


# -- Items and paragraphs follow their section -------------------------------------

def test_a_space_sets_off_only_what_follows_the_heading_text() -> None:
    body = ("# Termination {#t}\n\n- one {#i}\n- two\n  - nested {#j}\n\n1. first\n2. second {#n}\n\n"
            "See {{ref: i}}, {{ref: j}} and {{ref: n}}.\n")
    assert shown(run(body)) == "See Termination (a), Termination (b)(i) and Termination (2)."


def test_paragraphs_and_the_lists_after_them() -> None:
    body = "# T {#a}\n\nOne. {#p}\n\n- item {#i}\n\nSee {{ref: p}} and {{ref: i}}.\n"
    formats = {"paragraphs.format": {"counter": "decimal", "label": "({n})", "ref": "({n})"}}
    result = run(body, **{"paragraphs.numbered": True}, **formats)
    assert "See T (1) and T (1)(a)." in result.output
    qualified = run(body, **{"paragraphs.numbered": True})
    assert "See T 1 and T 1(a)." in qualified.output  # there is no section number to put before the count


def test_a_preamble_list_has_no_heading_before_it() -> None:
    assert "(a) pre" in run("- pre\n- two\n\n# A\n").output


def test_references_and_labels_link_to_the_anchors_of_every_scheme() -> None:
    body = "# A {#a}\n\n- one {#it}\n- two\n\nSee {{ref: it}} and {{ref: a}}.\n"
    out = render(FRONT + body, standalone=False, overrides=NONE).output
    assert '<a class="ld-ref" href="#it">A (a)</a>' in out and '<a class="ld-ref" href="#a">A</a>' in out
    assert out.count('id="a"') == out.count('id="it"') == 1


# -- Ambiguity ---------------------------------------------------------------------------

def test_headings_with_the_same_text_are_ambiguous() -> None:
    result = run("# Fee {#f1}\n\n# Fee {#f2}\n\nSee {{ref: f1}}.\n")
    assert [(d.level, d.line) for d in result.diagnostics if d.rule == "ref-ambiguous"] == [
        ("warning", len(FRONT.splitlines()) + 5)]
    assert "ref-ambiguous" not in {d.rule for d in run("# Fee {#f1}\n\n# Fees {#f2}\n\nSee {{ref: f1}}.\n").diagnostics}


def test_alternative_headings_are_not_ambiguous_and_the_first_is_referenced() -> None:
    questions = FRONT.replace("---\n", "---\nquestions:\n  forum:\n    type: choice\n    choices:\n      courts: Courts\n"
                              "      arbitration: Arbitration\n", 1)
    body = ("# Courts {#d when=forum:courts}\n\n# Arbitration {#d when=forum:arbitration}\n\n"
            "# Last\n\nSee {{ref: d}}.\n")
    result = render(questions + body, format="text", overrides=NONE)
    assert shown(result) == "See Courts."
    assert "ref-ambiguous" not in {d.rule for d in result.diagnostics}


# -- Length -------------------------------------------------------------------------------

def test_a_long_heading_is_whole_where_it_stands_and_cut_in_a_reference() -> None:
    heading = "word " * 300
    unreferenced = run(f"# {heading}{{#a}}\n\nText.\n")
    assert rules(unreferenced) == []
    assert ("word " * 300).strip() in unreferenced.output
    referenced = run(f"# {heading}{{#a}}\n\nSee {{{{ref: a}}}}.\n")
    assert rules(referenced) == ["render-text-limit"]
    assert shown(referenced).endswith("\u2026.")
    assert 990 < len(shown(referenced)) - len("See \u2026.") <= 1000


def test_a_reference_to_an_item_under_a_long_heading_keeps_the_item_piece() -> None:
    result = run("# " + "word " * 300 + "{#a}\n\n- one {#i}\n- two\n\nSee {{ref: i}}.\n")
    assert shown(result).endswith("\u2026 (a).")
    assert len(shown(result)) < 1010
    message = next(d.message for d in result.diagnostics if d.rule == "render-text-limit")
    assert "'word word" in message


def test_thousands_of_references_to_a_long_heading_paste_a_bounded_text() -> None:
    result = run("# " + "x" * 5000 + " {#a}\n\n" + "{{ref: a}} " * 2000 + "\n")
    assert len(result.output) < 2000 * 1100
    assert rules(result) == ["render-text-limit"]


# -- Terms in formatting, under every scheme ---------------------------------------------------

def _wrap(depth: int, inner: str) -> str:
    out = inner
    for i in range(depth):
        mark = ("*", "_", "**", "__")[i % 4]
        out = f"{mark}x {out} x{mark}"
    return out


@pytest.mark.parametrize("scheme", ["decimal", "none"])
def test_terms_with_nested_formatting_do_not_exhaust_the_stack(scheme: str) -> None:
    n = 40
    for used, wrapped in (("{{term: t0}}", 60), (_wrap(98, "{{term: t0}}"), 40)):
        defs = "".join(f'"T{i} {_wrap(wrapped, "{{term: t" + str(i + 1) + "}}")}" {{{{def: t{i}}}}}\n\n' for i in range(n))
        body = f'# A\n\nUsed: {used}\n\n{defs}"End" {{{{def: t{n}}}}}\n'
        result = render(FRONT + body, format="text", overrides={"numbering.scheme": scheme})
        assert "{{" not in result.output
        assert "render-term-limit" in {d.rule for d in result.diagnostics}


@pytest.mark.parametrize("scheme", ["decimal", "none"])
@pytest.mark.parametrize("depth", [58, 98])
def test_a_term_in_one_blocks_deepest_formatting_is_still_a_term(scheme: str, depth: int) -> None:
    # The levels a block has where its first term opens are its own: only those added inside count.
    body = f'# H\n\n{_wrap(depth, "{{term: a}}")}\n\n"A {{{{term: b}}}}" {{{{def: a}}}}\n\n"B" {{{{def: b}}}}\n'
    result = render(FRONT + body, format="text", overrides={"numbering.scheme": scheme})
    assert " A B " in next(line for line in result.output.splitlines() if line.startswith("x "))
    assert "render-term-limit" not in {d.rule for d in result.diagnostics}


# -- Findings are reported once -----------------------------------------------------------------

def test_a_finding_in_a_heading_is_reported_once_however_often_it_is_shown() -> None:
    source = FRONT + "# A {{include: f.lgd}} {#a}\n\nSee {{ref: a}} and {{ref: a}}.\n"
    result = render(source, format="text", overrides=NONE)
    assert [d.rule for d in result.diagnostics if d.line == len(FRONT.splitlines()) + 1].count("heading-not-plain") == 1
