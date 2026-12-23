"""The content of LegalDown attachment files (§12.4, §13.8, docs/decisions/0009): what is read and what is refused, one
numbering and one namespace over several files, references across them, and the three writers."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from conftest import DOCUMENTS, GOLDEN, run_cli, run_cli_text, spec_root
from docx_support import (
    W,
    libreoffice_export,
    parts,
    require_libreoffice,
    require_schemas,
    tool_missing,
    validation_errors,
)
from legaldown import file_loader, parse, serializer, validate
from test_docx_acceptance import STYLES, Shown, check
from test_docx_plan import VARIANTS, assert_planned_as_resolved

from legaldown_render import DocumentError, OptionsError, RenderOptions, RenderRefused, StyleError, render
from legaldown_render.annexes import AnnexReader, read_annexes
from legaldown_render.resolve.docx_plan import plan_docx
from legaldown_render.resolve.resolver import Resolver
from legaldown_render.tree import (
    CrossRef,
    Link,
    TermRef,
    Value,
    assert_resolved,
    iter_tree_inlines,
    plain_text,
    tree_anchors,
)

ANNEXES = (DOCUMENTS / "annexes.lgd").read_text(encoding="utf-8")
READ = file_loader(DOCUMENTS)
CONTINUE = {"attachments.numbering": "continue"}
NONE = {"numbering.scheme": "none"}


#: Whether the validator reads what is before an attachment's first heading as text of a section, so that its assembler
#: decides every condition there and an anchor there needs no heading above (0.6.0 does not).
HEADED = not any(d.rule == "anchor-misplaced" for d in validate(
    parse("- a {when=opt}\n"), fragment=True, fragment_kind="attachment").diagnostics)


def front(*attachments: tuple[str, ...], extra: str = "", title: str = "Main") -> str:
    """Frontmatter that declares *attachments*, each ``(id, title, file)`` or ``(id, title, file, when)``."""
    declared = "".join(f'  - id: {a[0]}\n    title: "{a[1]}"\n    file: {a[2]}\n' + (f'    when: "{a[3]}"\n' if a[3:] else "")
                       for a in attachments)
    return f'---\ntitle: "{title}"\n{extra}attachments:\n{declared}---\n\n'


ONE = front(("a", "Annex A", "a.lgd"))
TWO = front(("a", "Annex A", "a.lgd"), ("b", "Annex B", "b.lgd"))
QUESTION = "questions:\n  opt:\n    type: boolean\n    prompt: Opt?\n  who:\n    type: text\n    prompt: Who?\n"


def made(source: str, files: dict[str, str] | None = None, output_format: str = "text", **settings: object):  # noqa: ANN201
    return render(source, format=output_format, resolve=(files or {}).get, filename="main.lgd", **settings)


def lines(source: str, files: dict[str, str], **settings: object) -> list[str]:
    return [line for line in made(source, files, **settings).output.split("\n") if line]


def found(result: object, rule: str) -> list:
    return [d for d in result.diagnostics if d.rule == rule]  # type: ignore[attr-defined]


# -- What is read -----------------------------------------------------------------


def test_without_a_reader_nothing_changes() -> None:
    """An attachment is the placeholder it always was, and nothing says that a file is missing."""
    result = render(ANNEXES, format="text")
    assert "File: schedules/pricing.lgd" in result.output and "Rates" not in result.output
    assert not found(result, "attachment-file-missing")
    assert all(not a.preamble and not a.sections for a in result.tree.attachments)


def test_only_declared_legaldown_files_are_asked_for_and_each_once() -> None:
    asked: list[str] = []
    files = {"a.lgd": "## P\n\n{{include: inc.lgd}}\n", "s/b.lgd": "## Q\n", "inc.lgd": "secret", "old.lgd": "old"}

    def read(path: str) -> str | None:
        asked.append(path)
        return files.get(path)

    source = front(("a", "A", "./x/../a.lgd"), ("b", "B", "s/b.lgd"), ("c", "C", "s/b.lgd"), ("d", "D", "d.pdf"),
                   ("e", "E", "../up.lgd"), extra="amends:\n  title: Old\n  date: 2020-01-01\n  file: old.lgd\n")
    result = render(source + "# One\n\n{{include: inc.lgd}}\n", format="text", resolve=read)
    assert sorted(asked) == ["a.lgd", "s/b.lgd"]
    assert "secret" not in result.output and result.output.count("[NOT PROCESSED: include inc.lgd]") == 2
    assert not found(result, "include-file-missing")
    # The file two attachments declare is shown under each, and a file outside the directory is a placeholder.
    assert [len(a.sections) for a in result.tree.attachments] == [1, 1, 1, 0, 0]
    assert [a.file for a in result.tree.attachments] == ["", "", "", "File: d.pdf", "File: ../up.lgd"]


def test_a_missing_file_is_an_error_and_is_marked() -> None:
    result = made(ONE + "# One\n")
    assert "[NOT PROCESSED: attachment a.lgd]" in result.output
    [missing] = found(result, "attachment-file-missing")
    assert (missing.level, missing.file, missing.line) == ("error", "main.lgd", 6)
    with pytest.raises(RenderRefused):
        made(ONE + "# One\n", strict=True)


def test_an_empty_file_is_an_annex_with_nothing_in_it() -> None:
    result = made(ONE + "# One\n", {"a.lgd": ""})
    assert not found(result, "attachment-file-missing") and "NOT PROCESSED" not in result.output
    assert result.output.rstrip().endswith("Annex A")


@pytest.mark.parametrize("text", ["---\ntitle: x\n---\n\n## P\n", "# P\n\ntext\n", "text\n\n# P {#p}\n"])
def test_a_file_that_is_no_attachment_file_is_marked_and_not_drawn(text: str) -> None:
    result = made(ONE + "# One\n", {"a.lgd": text})
    assert "[NOT PROCESSED: attachment a.lgd]" in result.output and "\n1. P" not in result.output
    [marked] = [d for d in found(result, "render-not-processed") if "attachment file" in d.message]
    assert (marked.level, marked.file, marked.line) == ("error", "main.lgd", 6)
    assert any(d.level == "error" and d.file == "a.lgd" for d in result.diagnostics)


def test_the_marker_shows_even_where_the_style_omits_placeholders() -> None:
    source = front(("a", "Annex A", "a.lgd"), ("b", "Annex B", "b.pdf"), ("c", "Annex C", "c.lgd")) + "# One\n"
    output = made(source, {"a.lgd": "## P\n"}, overrides={"attachments.render": "omit"}).output
    assert "Annex A" in output and "1. P" in output and "Annex B" not in output
    assert "Annex C" in output and "[NOT PROCESSED: attachment c.lgd]" in output


def test_what_the_reader_raises_is_the_callers() -> None:
    def broken(path: str) -> str | None:
        raise PermissionError(path)

    with pytest.raises(PermissionError):
        render(ONE + "# One\n", resolve=broken)
    with pytest.raises(TypeError, match="must return the text"):
        render(ONE + "# One\n", resolve=lambda path: b"bytes")  # type: ignore[arg-type,return-value]


def test_the_text_of_the_annexes_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """One long file declared many times cannot make the output long without end."""
    monkeypatch.setattr("legaldown_render.annexes.MAX_ANNEX_TEXT", 250)
    source = front(*((f"a{n}", f"A{n}", "a.lgd") for n in range(5))) + "# One\n"
    result = made(source, {"a.lgd": "## P\n\n" + "x" * 94})
    assert "x" * 94 not in result.output and result.output.count("[NOT PROCESSED: attachment a.lgd]") == 5
    assert len(found(result, "render-not-processed")) == 5 and not found(result, "attachment-file-missing")
    source = front(("a", "A", "a.lgd"), ("b", "B", "b.lgd"), ("c", "C", "c.lgd")) + "# One\n"
    result = made(source, {"a.lgd": "## P\n\n" + "x" * 94, "b.lgd": "## Q\n\n" + "y" * 194, "c.lgd": "## R\n\n" + "z" * 94})
    assert "x" * 94 in result.output and "z" * 94 in result.output and "[NOT PROCESSED: attachment b.lgd]" in result.output


def test_line_endings_and_a_byte_order_mark_are_read_as_in_the_document() -> None:
    result = made(ONE + "# One\n", {"a.lgd": "\ufeffintro\r\n\r\n## P\r\n\r\n{{ref: gone}}\r\n"})
    assert "\ufeff" not in result.output and "\r" not in result.output
    assert [(d.file, d.line) for d in found(result, "ref-broken")] == [("a.lgd", 5)]


# -- Findings ---------------------------------------------------------------------


def test_a_finding_names_the_file_it_is_in_and_the_documents_come_first() -> None:
    files = {"a.lgd": "## P {#p}\n\n- one {#i}\n\n{{include: x.lgd}}\n", "b.lgd": "{{include: x.lgd}}\n\n## Q\n"}
    result = made(TWO + "# One\n\ntext\n\ntext\n\n{{include: x.lgd}}\n", files)
    where = [(d.file, d.line) for d in found(result, "render-not-processed")]
    assert where == [("main.lgd", 18), ("a.lgd", 5), ("b.lgd", 1)]
    assert all(type(d.line) is int for d in result.diagnostics if d.line is not None)


def test_the_same_finding_in_two_files_is_two() -> None:
    files = {"a.lgd": "## P\n\n![x](https://example.com/x.png)\n", "b.lgd": "## Q\n\n![x](https://example.com/x.png)\n"}
    result = made(TWO + "# One\n", files)
    assert sorted(d.file for d in result.diagnostics if d.line == 3 and d.file != "main.lgd") == ["a.lgd", "b.lgd"]


# -- Numbers and references -----------------------------------------------------------


FILES = {"a.lgd": "## P {#p}\n\n- one {#item}\n\n### Q {#q}\n\n{{ref: p}} {{ref: r}} {{ref: one}}\n",
         "b.lgd": "opening {#start}\n\n- first {#first}\n\n## R {#r}\n\n{{ref: item}} {{ref: first}}\n"}
BODY = TWO + "# One {#one}\n\n# Two\n\n{{ref: p}} / {{ref: item}} / {{ref: q}} / {{ref: r}} / {{ref: start}} / {{ref: first}}\n"


@pytest.mark.parametrize(("overrides", "body", "in_a", "in_b"), [
    ({}, "Annex A, 1 / Annex A, 1(a) / Annex A, 1.1 / Annex B, 1 / Annex B / Annex B, (a)",
     "1 Annex B, 1 Main, 1", "Annex A, 1(a) (a)"),
    (CONTINUE, "3 / 3(a) / 3.1 / 4 / Annex B / Annex B, (a)", "3 4 1", "3(a) (a)"),
    (NONE, "Annex A, P / Annex A, P (a) / Annex A, Q / Annex B, R / Annex B / Annex B, (a)",
     "P Annex B, R Main, One", "Annex A, P (a) (a)"),
    ({"references.format": "§ {designation}", "references.scoped": "{reference} of {scope}"},
     "§ 1 of Annex A / § 1(a) of Annex A / § 1.1 of Annex A / § 1 of Annex B / Annex B / § (a) of Annex B",
     "§ 1 § 1 of Annex B § 1 of Main", "§ 1(a) of Annex A § (a)"),
])
def test_a_reference_reads_from_where_it_stands(overrides: dict, body: str, in_a: str, in_b: str) -> None:
    output = lines(BODY, FILES, overrides=overrides)
    assert body in output and in_a in output and in_b in output


def test_each_annex_is_numbered_from_one_or_goes_on() -> None:
    def labels(**settings: object) -> list[list[str | None]]:
        tree = made(BODY, FILES, **settings).tree
        return [[s.label for s in part.sections] for part in (tree, *tree.attachments)]

    assert labels() == [["1.", "2."], ["1.", "1.1"], ["1."]]
    assert labels(overrides=CONTINUE) == [["1.", "2."], ["3.", "3.1"], ["4."]]


def test_annexes_that_exclude_each_other_go_on_from_the_same_number() -> None:
    source = front(("a", "A", "a.lgd", "opt"), ("b", "B", "b.lgd", "!opt"), ("c", "C", "c.lgd"), extra=QUESTION) + "# One\n"
    files = {"a.lgd": "## P\n\n## P2\n", "b.lgd": "## Q\n", "c.lgd": "## R\n"}
    tree = made(source, files, overrides=CONTINUE).tree
    assert [[s.label for s in a.sections] for a in tree.attachments] == [["2.", "3."], ["2."], ["4."]]


def test_alternative_clauses_in_an_annex_share_a_number() -> None:
    """Which needs the questions, and those are the document's."""
    text = "## Fee {#fee when=opt}\n\na\n\n## Fee {#fee when=!opt}\n\nb\n\n## End\n"
    tree = made(front(("a", "A", "a.lgd"), extra=QUESTION) + "# One\n", {"a.lgd": text}).tree
    assert [s.label for s in tree.attachments[0].sections] == ["1.", "1.", "2."]


def test_two_annexes_of_one_title_cannot_be_told_apart() -> None:
    source = front(("a", "Annex", "a.lgd"), ("b", "Annex", "b.lgd")) + "# One\n\n{{ref: p}}\n"
    files = {"a.lgd": "## P {#p}\n", "b.lgd": "## Q\n"}
    assert len(found(made(source, files), "render-ref-ambiguous")) == 1
    assert not found(made(source.replace("Annex", "Other", 1), files), "render-ref-ambiguous")


def test_a_long_title_is_cut_in_a_reference() -> None:
    source = front(("a", "T" * 5000, "a.lgd")) + "# One\n\n" + "{{ref: p}} " * 50 + "\n"
    assert len(made(source, {"a.lgd": "## P {#p}\n"}).output) < 50 * 1010 + 10000


def test_a_title_with_field_names_in_it_is_text() -> None:
    source = front(("a", "The {reference} {scope}", "a.lgd")) + "# One\n\n{{ref: p}}\n"
    assert "The {reference} {scope}, 1" in lines(source, {"a.lgd": "## P {#p}\n"})


@pytest.mark.parametrize("overrides", [{}, NONE, CONTINUE])
def test_a_title_that_refers_into_its_own_part_ends(overrides: dict) -> None:
    """A reference across parts shows a title, and a title may hold a reference: into the attachment it names, into one
    whose title refers back, into the document, or through a term."""
    source = front(("a", "A to {{ref: r}}", "a.lgd"), ("b", "B to {{ref: p}}, {{ref: one}} and {{ref: start}}", "b.lgd"),
                   ("c", "C with {{term: t}}", "c.lgd"), title="Main of {{ref: p}}")
    files = {"a.lgd": "## P {#p}\n\n{{ref: one}} {{ref: r}}\n", "b.lgd": "opening {#start}\n\n## R {#r}\n\n{{ref: p}}\n",
             "c.lgd": '## Q {#q}\n\nThe "T {{ref: q}}" {{def: t}}.\n'}
    result = made(source + "# One {#one}\n\n{{ref: p}} {{ref: r}} {{ref: q}} {{term: t}}\n", files, overrides=overrides)
    output, rules = result.output, {d.rule for d in result.diagnostics}
    if not overrides:
        # The first two titles are a circle, which is reported.
        assert "A to B to a, 1, 1 and b, 1, 1" in output and "render-title-cycle" in rules
        assert "C with T 1, 1 T C with T 1, 1" in output and "\nC with T 1\n" in output


def test_a_reference_shows_the_title_as_the_heading_reads() -> None:
    source = front(("a", "Prices under {{ref: b1}}, {{ref: one}} and {{ref: a2}}", "a.lgd"), ("b", "Annex B", "b.lgd"))
    files = {"a.lgd": "## A1\n\n## A2 {#a2}\n", "b.lgd": "## B {#b1}\n\n{{ref: a2}} {{attach: a}}\n"}
    title = "Prices under Annex B, 1, 1 and 2"
    for output_format in ("text", "html"):
        output = made(source + "# One {#one}\n\nSee {{ref: a2}} in {{attach: a}}.\n", files, output_format).output
        plain = re.sub(r"<[^>]+>", "", output)
        assert f"See {title}, 2 in {title}." in plain and f"{title}, 2 {title}" in plain
        assert plain.count(title) >= 5 - (output_format == "text")


def test_a_title_with_two_sections_of_one_number_says_so() -> None:
    source = front(("a", "Under {{ref: one}} and {{ref: a1}}", "a.lgd"), ("b", "By {{ref: one}}", "b.lgd")) + "# One {#one}\n"
    files = {"a.lgd": "## A1 {#a1}\n", "b.lgd": "## B1\n"}
    result = made(source, files)
    assert "Under 1 and 1" in result.output
    (warning,) = found(result, "render-ref-ambiguous")
    assert "{{ref: a1}}" in warning.message
    assert not found(made(source, files, overrides=CONTINUE), "render-ref-ambiguous")


@pytest.mark.parametrize("text", ["## P\n\n" + "line\n" * 4_000, "line\n" * 4_000 + "\n## P\n",
                                  "## P\n\n- item\n" + "  more\n" * 4_000, "## P\n\n" + "line\\\n" * 4_000 + "x\n"])
def test_an_attachment_is_never_written_out_to_be_validated(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """The validator writes out a document that was not parsed, in time that grows with the square of a paragraph."""
    written = []
    work = serializer.serialize
    monkeypatch.setattr(serializer, "serialize", lambda document: (written.append(len(work(document))), work(document))[1])
    made(front(("a", "A", "a.lgd")) + "# One\n\n" + "line\n" * 4_000, {"a.lgd": text})
    assert all(length < 1_000 for length in written)


def test_a_term_reads_from_where_it_is_used() -> None:
    files = {"a.lgd": '## Rates {#rates}\n\nThe "Fee under {{ref: rates}}" {{def: fee}}. So the {{term: fee}}.\n',
             "b.lgd": '## Q\n\nA {{term: fee}} and "Double {{term: fee}}" {{def: double}}.\n'}
    output = lines(TWO + "# One\n\nBody {{term: fee}}, {{term: double}}, {{term: fee}}.\n", files)
    away = "Fee under Annex A, 1"
    assert f"Body {away}, Double {away}, {away}." in output
    assert "The Fee under 1. So the Fee under 1." in output and f"A {away} and Double {away}." in output


def test_attachments_that_exclude_each_other_may_share_identifiers() -> None:
    source = front(("a", "Annex A", "a.lgd", "opt"), ("b", "Annex B", "b.lgd", "!opt"), ("c", "Annex C", "c.lgd", "!opt"),
                   extra=QUESTION) + "# One\n\n{{ref: rates}} {when=opt}\n"
    files = {"a.lgd": "## X\n\n## Rates {#rates}\n\n{{ref: rates}} {{ref: i}}\n\n- i {#i}\n",
             "b.lgd": "## Rates {#rates}\n\nsee {{ref: rates}} {{ref: i}}\n\n- i {#i}\n", "c.lgd": "## C\n\nto {{ref: rates}}\n"}
    result = made(source, files, "html")
    refs = [(r.text, r.target) for r in iter_tree_inlines(result.tree) if isinstance(r, CrossRef)]
    assert refs == [("Annex A, 2", "rates"), ("2", "rates"), ("2(a)", "i"), ("1", "ld:b:rates"), ("1(a)", "ld:b:i"),
                    ("Annex B, 1", "ld:b:rates")]
    ids = re.findall(r' id="([^"]+)"', result.output)
    assert len(set(ids)) == len(ids) and {"rates", "ld:b:rates", "ld:b:i"} <= set(ids)
    going_on = made(source, files, overrides=CONTINUE).tree
    assert [r.text for r in iter_tree_inlines(going_on) if isinstance(r, CrossRef)] == ["3", "3", "3(a)", "2", "2(a)", "2"]
    document = parts(made(source, files, "docx").binary)["word/document.xml"].decode()
    names = re.findall(r'w:bookmarkStart w:id="\d+" w:name="([^"]+)"', document)
    assert len({n.lower() for n in names}) == len(names)
    assert set(re.findall(r" REF (\S+) ", document)) <= set(names)


EITHER = front(("a", "Annex A", "a.lgd", "opt"), ("b", "Annex B", "b.lgd", "!opt"), extra=QUESTION) + "# One\n\n"


def test_a_conditional_reference_means_the_unit_that_is_there_with_it() -> None:
    files = {"a.lgd": "## Fees A {#fees}\n", "b.lgd": "## Intro\n\n## Fees B {#fees}\n"}
    source = EITHER + ("{{ref: fees}} always.\n\nUse {{ref: fees}}. {when=!opt}\n\n- if {{ref: fees}} {when=!opt}\n\n"
                       "## Sub {when=!opt}\n\nin {{ref: fees}}\n\n## Then {{ref: fees}} {when=!opt}\n")
    output = lines(source, files)
    assert "Annex A, 1 always." in output and "Use Annex B, 2." in "\n".join(output)
    text = "\n".join(output)
    assert "if Annex B, 2" in text and "in Annex B, 2" in text and "Then Annex B, 2" in text
    # The text of a heading, as the none scheme designates it, is read under the heading's condition too.
    assert "Then Annex B, Fees B" in made(source, files, overrides=NONE).output


def test_a_term_defined_in_attachments_that_exclude_each_other_is_the_one_that_is_there() -> None:
    files = {"a.lgd": '## A\n\nThe "Monthly Fee" {{def: fee}} and {{term: fee}}\n',
             "b.lgd": '## B\n\nThe "Yearly Fee" {{def: fee}} and {{term: fee}}. "Twice {{term: fee}}" {{def: twice}}.\n'}
    result = made(EITHER + "By {{term: fee}}.\n\nOr {{term: fee}} and {{term: twice}}. {when=!opt}\n", files, "html")
    refs = [(r.text, r.target) for r in iter_tree_inlines(result.tree) if isinstance(r, TermRef)]
    yearly = ("Yearly Fee", "ld:b:def:fee")
    assert refs == [("Monthly Fee", "def:fee"), yearly, ("Twice Yearly Fee", "def:twice"), ("Monthly Fee", "def:fee"),
                    yearly, yearly]
    ids = re.findall(r' id="([^"]+)"', result.output)
    assert len(set(ids)) == len(ids) and set(re.findall(r'href="#([^"]+)"', result.output)) <= set(ids)
    document = parts(made(EITHER + "By {{term: fee}}.\n", files, "docx").binary)["word/document.xml"].decode()
    names = re.findall(r'w:bookmarkStart w:id="\d+" w:name="([^"]+)"', document)
    assert len({name.lower() for name in names}) == len(names)
    assert set(re.findall(r'w:anchor="([^"]+)"', document)) <= set(names)


def test_a_condition_in_the_body_chooses_between_the_body_and_an_attachment() -> None:
    """A unit of the body keeps its anchor whatever an attachment that excludes it holds, and a reference means the one
    that is there."""
    body = EITHER + ('Text. {#fee when=opt}\n\nThe "Body Rate" {{def: rate}} {when=opt}\n\n'
                     "{{ref: fee}} {{term: rate}} {when=opt}\n\n{{ref: fee}} {{term: rate}} {when=!opt}\n")
    files = {"a.lgd": "## P\n", "b.lgd": '## Fee {#fee}\n\nThe "Annex Rate" {{def: rate}}\n'}
    result = made(body, files, "html")
    refs = [r.target for r in iter_tree_inlines(result.tree) if isinstance(r, CrossRef)]
    terms = [r.text for r in iter_tree_inlines(result.tree) if isinstance(r, TermRef)]
    assert refs == ["fee", "ld:b:fee"] and terms == ["Body Rate", "Annex Rate"]
    assert re.search(r'<p[^>]* id="fee"', result.output)


CHOICE = """questions:
  c:
    type: choice
    prompt: Which?
    choices: {x: X, y: Y, z: Z}
"""


@pytest.mark.parametrize("fmt", ["html", "docx"])
def test_attachments_that_exclude_each_other_may_share_their_id(fmt: str) -> None:
    source = front(*(("sch", f"T{c}", f"{c}.lgd", f"c:{c}") for c in "xyz"), extra=CHOICE) + "# One\n\n" + "".join(
        f"{{{{attach: sch}}}} {{{{ref: win}}}} {{{{term: foo}}}} [s](#sch) [w](#win) {{when=c:{c}}}\n\n" for c in "xyz")
    files = {f"{c}.lgd": f'## Win {{#win}}\n\n"Foo {c}" {{{{def: foo}}}} {{{{term: foo}}}} {{{{attach: sch}}}}\n' for c in "xyz"}
    result = made(source, files, fmt)
    inlines = list(iter_tree_inlines(replace(result.tree, attachments=())))
    names = ["sch", "ld:sch::2", "ld:sch::3"]
    assert [(v.text, v.href) for v in inlines if isinstance(v, Value)] == [
        (f"T{c}", f"#{name}") for c, name in zip("xyz", names, strict=True)]
    wins = ["win", "ld:sch::2:win", "ld:sch::3:win"]
    assert [(r.text, r.target) for r in inlines if isinstance(r, CrossRef)] == [
        (f"T{c}, 1", win) for c, win in zip("xyz", wins, strict=True)]
    assert [(r.text, r.target) for r in inlines if isinstance(r, TermRef)] == [
        (f"Foo {c}", name) for c, name in zip("xyz", ["def:foo", "ld:sch::2:def:foo", "ld:sch::3:def:foo"], strict=True)]
    assert [link.href for link in inlines if isinstance(link, Link)] == [
        f"#{name}" for pair in zip(names, wins, strict=True) for name in pair]
    for attachment, name in zip(result.tree.attachments, names, strict=True):
        inside = [v for v in iter_tree_inlines(replace(result.tree, preamble=(), sections=(), contents=(),
                                                       attachments=(attachment,))) if isinstance(v, Value)]
        assert attachment.anchor == name and inside[0].href == f"#{name}"
    if fmt == "html":
        ids = re.findall(r' id="([^"]+)"', result.output)
        assert len(set(ids)) == len(ids) and set(re.findall(r'href="#([^"]+)"', result.output)) <= set(ids)
    else:
        document = parts(result.binary)["word/document.xml"].decode()
        marks = re.findall(r'w:bookmarkStart w:id="\d+" w:name="([^"]+)"', document)
        assert len({mark.lower() for mark in marks}) == len(marks)
        assert set(re.findall(r'w:anchor="([^"]+)"', document)) <= set(marks)


@pytest.mark.parametrize("opening", ["", "Text. {#o}\n\n"])
def test_attachments_that_exclude_each_other_share_identifiers_under_a_body_with_no_heading(opening: str) -> None:
    source = front(("x", "AX", "x.lgd", "opt"), ("y", "AY", "y.lgd", "!opt"), extra=QUESTION) + "Intro\n"
    text = opening + "## Win {#win}\n\n{{ref: win}} {{ref: auto}}\n\n## Auto\n"
    result = made(source, {"x.lgd": text, "y.lgd": text})
    refs = [(r.text, r.target) for r in iter_tree_inlines(result.tree) if isinstance(r, CrossRef)]
    assert refs == [("1", "win"), ("2", "auto"), ("1", "ld:y:win"), ("2", "ld:y:auto")]


def test_many_attachments_of_one_title_take_time_in_proportion() -> None:
    """What an ambiguous reference is compared with does not grow with every other attachment."""
    text = "".join(f"## S{n} {{#s{n}}}\n\n{{{{ref: s{(n + 1) % 20}}}}}\n\n" for n in range(20))
    calls = []
    real = Resolver._exclusive

    def rendered(count: int) -> int:
        calls.clear()
        source = front(*((f"a{n}", "Annex", f"{n}.lgd") for n in range(count))) + "# One\n\n" + "".join(
            f"{{{{ref: s{n}x{k}}}}}\n\n" for n in range(count) for k in range(20))
        files = {f"{n}.lgd": re.sub(r"(#s|ref: s)", rf"\g<1>{n}x", text) for n in range(count)}
        assert found(made(source, files), "render-ref-ambiguous")
        return len(calls)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Resolver, "_exclusive", lambda self, a, b: (calls.append(1), real(self, a, b))[1])
        few, many = rendered(5), rendered(20)
    assert many < 6 * few


def test_a_file_past_the_limit_is_not_given_to_the_validator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("legaldown_render.annexes.MAX_ANNEX_TEXT", 1000)
    result = made(ONE + "# One\n\n{{ref: p}}\n", {"a.lgd": "## P {#p}\n\n" + "x" * 1000})
    assert found(result, "ref-broken") and "[BROKEN REF: p]" in result.output


def test_a_title_reads_whole_whatever_asks_for_it_first() -> None:
    source = front(("a", "On the {{term: t}}", "a.lgd"), ("b", "Annex B", "b.lgd"))
    source += '# S {#s}\n\nThe "Deal of {{ref: s}}" {{def: t}}.\n'
    files = {"a.lgd": "## X {#x}\n\nThe {{term: t}}.\n", "b.lgd": "## Y\n\nSee {{ref: x}}.\n"}
    output = made(source, files).output
    assert "On the Deal of 1" in output and "See On the Deal of 1, 1." in output and "On the t" not in output


@pytest.mark.parametrize("overrides", [{}, CONTINUE, NONE])
def test_a_link_to_an_attachment_reads_as_its_heading(overrides: dict) -> None:
    source = front(("a", "Annex to {{ref: s}} and {{ref: y}}", "a.lgd"), ("b", "Annex B by {{ref: y}}", "b.lgd"))
    source += "# S {#s}\n\n{{attach: a}} {{attach: b}}\n"
    files = {"a.lgd": "## X {#x}\n\n{{attach: a}} {{attach: b}}\n", "b.lgd": "## Y {#y}\n\n{{attach: a}} {{attach: b}}\n"}
    tree = made(source, files, overrides=overrides).tree
    titles = [plain_text(attachment.title) for attachment in tree.attachments]
    assert [v.text for v in iter_tree_inlines(tree) if isinstance(v, Value) and v.kind == "attach"] == titles * 3


def test_a_title_that_links_to_an_attachment_whose_title_refers_into_another() -> None:
    source = front(("b", "Schedule to {{attach: a}}", "b.lgd"), ("a", "Rates under {{ref: x}}", "a.lgd"), ("c", "C", "c.lgd"))
    files = {"a.lgd": "## A\n", "b.lgd": "## B\n", "c.lgd": "## X {#x}\n"}
    output = made(source + "# One\n\n{{ref: x}}\n", files).output
    assert "Schedule to Rates under C, 1" in output


@pytest.mark.parametrize("body", ["{{attach: a}} / {{ref: bb}}", "{{ref: bb}} / {{attach: a}}"])
def test_a_title_reads_whole_whatever_is_read_around_it(body: str) -> None:
    source = front(("a", "Rates under {{ref: x}}", "a.lgd"), ("b", "Schedule to {{attach: a}}", "b.lgd"), ("c", "C", "c.lgd"),
                   title="Main with {{attach: a}}")
    files = {"a.lgd": "## A\n\n{{ref: one}}\n", "b.lgd": "## B {#bb}\n", "c.lgd": "## X {#x}\n"}
    output = made(source + f"# One {{#one}}\n\n{body}\n", files).output
    assert "Schedule to Rates under C, 1, 1" in output and "Main with Rates under C, 1, 1" in output
    assert "to a" not in output and "with a" not in output


@pytest.mark.parametrize("body", ["{{ref: bb}} {{attach: a}}", "{{attach: a}} {{ref: bb}}", "{{attach: a}}"])
def test_an_ambiguous_reference_in_a_title_that_is_only_linked_to_is_found(body: str) -> None:
    source = front(("a", "Rates under {{ref: x}}", "a.pdf"), ("b", "Schedule to {{attach: a}}", "b.lgd"),
                   ("c", "C", "c.lgd"), ("d", "C", "d.lgd"))
    files = {"b.lgd": "## B {#bb}\n", "c.lgd": "## X {#x}\n", "d.lgd": "## Y\n"}
    assert found(made(source + f"# One\n\n{body}\n", files, overrides={"attachments.render": "omit"}), "render-ref-ambiguous")


def test_a_document_that_begins_deeper_keeps_the_conditions_of_its_attachments() -> None:
    source = front(("a", "A", "a.lgd"), ("b", "B", "b.lgd"), extra=QUESTION) + "## Body\n"
    files = {"a.lgd": "## P\n\n### R\n\n#### X {when=opt}\n\n##### Fee {#fee}\n",
             "b.lgd": "## P2\n\n### R2\n\n#### Y {when=!opt}\n\n##### Other\n\n##### Fee {#fee}\n\nsee {{ref: fee}}\n"}
    assert "see 1.1.1.2" in made(source, files).output


@pytest.mark.parametrize("text", ["---\ntitle: X\n---\n\n## X {#x}\n", "# X {#x}\n"])
def test_a_file_that_is_included_too_is_no_more_an_attachment_file(text: str) -> None:
    result = made(front(("a", "A", "a.lgd")) + "# One\n\n{{ref: x}}\n\n{{include: a.lgd}}\n", {"a.lgd": text})
    assert "[NOT PROCESSED: attachment a.lgd]" in result.output and "[BROKEN REF: x]" in result.output
    assert any("not a LegalDown attachment file" in d.message for d in found(result, "render-not-processed"))


@pytest.mark.parametrize("path", [".. /secret.lgd", ".. /.. /secret.lgd", ".../secret.lgd", "a/.. /.. /secret.lgd",
                                  "a\\u0001b.lgd", "..\\\\secret.lgd", "C:/secret.lgd", "/secret.lgd", "../secret.lgd",
                                  "%2e%2e/secret.lgd", "..%2fsecret.lgd"])
@pytest.mark.parametrize("answers", [None, {}])
def test_a_reader_is_not_asked_for_a_path_that_may_leave_the_directory(path: str, answers: dict[str, str] | None) -> None:
    """Windows reads ``.. `` as ``..``."""
    asked: list[str] = []

    def reader(name: str) -> str:
        asked.append(name)
        return "## Secret\n"

    source = f'---\ntitle: M\nattachments:\n  - id: a\n    title: A\n    file: "{path}"\n---\n\n# One\n'
    try:
        result = render(source, format="text", resolve=reader, untrusted=True, document_root=".", document_path="main.lgd",
                        answers=answers)
        assert "Secret" not in result.output and any(d.level == "error" for d in result.diagnostics)
    except RenderRefused:
        assert answers is not None
    assert not asked


@pytest.mark.parametrize("path", ["./a:b.lgd", "sub\\\\x.lgd", "sub\\\\x.legaldown", "X.LGD"])
def test_a_file_the_validator_does_not_ask_for_is_an_error(path: str) -> None:
    result = render(front(("a", "A", path)) + "# One\n", format="text", resolve=lambda name: "## P\n")
    assert "[NOT PROCESSED: attachment " in result.output and found(result, "render-not-processed")[0].level == "error"
    assert "File: x.pdf" in render(front(("a", "A", "x.pdf")) + "# One\n", format="text", resolve=lambda name: "").output


@pytest.mark.parametrize("text", ["- a {when=opt}\n- b {when=!opt}\n", "1. x\n   - deep {when=opt}\n", "x {#y when=opt}\n"])
@pytest.mark.parametrize("body", ["# One\n", "Text.\n"])
def test_a_condition_the_assembler_leaves_is_not_in_the_contract(body: str, text: str) -> None:
    """Its files' openings are preambles to legaldown-validator 0.6.0: both alternatives would be in the contract."""
    source = front(("a", "A", "a.lgd"), extra=QUESTION) + body
    answers = {"opt": False, "who": "W"}
    if HEADED:
        assert "when" not in made(source, {"a.lgd": text + "\n## P\n"}, answers=answers).output
    else:
        with pytest.raises(RenderRefused) as refused:
            made(source, {"a.lgd": text + "\n## P\n"}, answers=answers)
        (error,) = [d for d in refused.value.diagnostics if d.level == "error"]
        assert error.rule == "render-not-processed" and "when=" in error.message and error.file == "main.lgd"
    assert "when" not in made(source, {"a.lgd": "## P\n\n" + text}, answers=answers).output
    assert ("Only if" if "#" in body or HEADED else "{") in made(source, {"a.lgd": text + "\n## P\n"}).output


def test_a_condition_the_assembler_decides_is_no_error() -> None:
    source = front(("a", "A", "a.lgd"), extra=QUESTION) + "# One\n"
    text = "Para A {when=opt}\n\nPara B {when=!opt}\n\n## P {when=opt}\n\n## Q {when=!opt}\n\n- i {when=opt}\n- j {#j}\n"
    output = made(source, {"a.lgd": text}, answers={"opt": False, "who": "W"}).output
    assert "Para B" in output and "Para A" not in output and "1. Q" in output and "Only if" not in output


def test_a_document_that_attaches_itself_says_so() -> None:
    source = front(("a", "A", "main.lgd"), ("b", "B", "./main.lgd"), ("c", "C", "main.pdf")) + "# One\n"
    result = made(source, {"main.lgd": source})
    assert result.output.count("[NOT PROCESSED: attachment main.lgd]") == 2 and "File: main.pdf" in result.output
    assert ["the document itself" in d.message for d in found(result, "render-not-processed")] == [True, True]
    assert "File: main.lgd" in render(source, format="text", filename="main.lgd").output  # without a reader: a placeholder
    with pytest.raises(RenderRefused):
        made(source, {"main.lgd": source}, strict=True)


@pytest.mark.parametrize("text", ["## P\n" + "x\n\n" * 25_100, "## P\n\n" + "*a **b " * 60 + "x" + "** c*" * 60 + "\n"])
def test_a_strict_render_does_not_go_on_without_an_attachment(text: str) -> None:
    source = ONE + "# One\n\n{{attach: a}}\n"
    assert not made(source, {"a.lgd": text}).ok
    with pytest.raises(RenderRefused):
        made(source, {"a.lgd": text}, strict=True)


def test_titles_that_name_one_attachment_through_the_next_end() -> None:
    count = 400
    source = front(*((f"a{n}", f"T{n} {{{{ref: o{n + 1}}}}}", f"{n}.lgd") for n in range(count)),
                   (f"a{count}", "Last", f"{count}.lgd")) + "# One\n\n{{ref: o0}}\n"
    files = {f"{n}.lgd": f"text {{#o{n}}}\n" for n in range(count + 1)}
    assert "T0 T1 T2" in made(source, files).output


def test_attachment_titles_that_link_to_each_other_end() -> None:
    """Without a reader too: each title is worked out once, and reads as its id inside itself."""
    source = front(("a", "X {{attach: a}}", "a.pdf"), ("b", "Y {{attach: c}}", "b.pdf"), ("c", "Z {{attach: b}}", "c.pdf"))
    result = render(source + "# One\n\nsee {{attach: b}} {{attach: a}}\n", format="text")
    assert "see Y Z b" in result.output and found(result, "render-title-cycle")
    many = [(f"a{n}", f"X {{{{attach: a{n + 1}}}}} {{{{attach: a{n + 1}}}}}", f"a{n}.pdf") for n in range(60)]
    assert "X X" in render(front(*many, ("a60", "Z", "z.pdf")) + "# One\n", format="text").output


@pytest.mark.parametrize("body", ["{{attach: a0}}\n\n{{attach: a9}}", "{{attach: a9}}\n\n{{attach: a0}}"])
@pytest.mark.parametrize("length", [15, 16, 30])
def test_a_chain_of_titles_reads_in_full_up_to_a_limit(body: str, length: int) -> None:
    source = front(*((f"a{n}", f"T{n} {{{{attach: a{n + 1}}}}}", "x.pdf") for n in range(length)),
                   (f"a{length}", "end", "x.pdf"))
    result = render(source + f"# One\n\n{body}\n", format="text")
    whole = [" ".join([*(f"T{n}" for n in range(first, length)), "end"]) for first in range(length + 1)]
    output = result.output.splitlines()
    assert (output.count(whole[0]) == 2) is (length < 16) is not bool(found(result, "render-title-limit"))
    assert all(line in output for line in whole[-16:])


def test_terms_and_titles_inside_one_another_do_not_exhaust_the_stack() -> None:
    """A limit on open terms that began again in every title would be no limit."""
    source = front(*((f"a{k}", f"{{{{term: t{k}x0}}}}", f"a{k}.pdf") for k in range(12)), ("a12", "end", "z.pdf")) + "# One\n\n"
    for k in range(12):
        for n in range(31):
            inner = f"{{{{term: t{k}x{n + 1}}}}}" if n < 30 else f"{{{{attach: a{k + 1}}}}}"
            source += f'"T {inner}" {{{{def: t{k}x{n}}}}}\n\n'
    result = render(source, format="text", untrusted=True, document_root=".")
    assert "T " * 31 in result.output and found(result, "render-term-limit")


def test_a_title_left_short_is_reported_whenever_it_was_read() -> None:
    """No heading refers to another, so what the first pass reads is what a reference shows."""
    long = "{{field: f, type: " + "x" * 20_000 + "}}"
    source = front(("a0", "T0", "x.pdf"), *((f"a{n}", f"T{n} {long} {{{{attach: a{n - 1}}}}}", "x.pdf") for n in range(1, 100)))
    result = render(source + "# H {{attach: a99}} {#h}\n\nSee {{ref: h}}.\n", format="text", overrides=NONE)
    assert "T0" in result.output.split("See ")[1].split("\n")[0] or found(result, "render-title-limit")


@pytest.mark.parametrize("last", ["{{attach: c1}}", "end"])
def test_titles_are_not_begun_again_for_every_heading(monkeypatch: pytest.MonkeyPatch, last: str) -> None:
    count = 0
    work = Resolver._title_worked_out

    def counted(self: Resolver, title: Any, **options: Any) -> str:
        nonlocal count
        count += 1
        return work(self, title, **options)

    monkeypatch.setattr(Resolver, "_title_worked_out", counted)
    many = "".join(f"{{{{attach: l{n}}}}}" for n in range(300))
    source = front(("c0", many + "{{attach: c1}}{{ref: h0}}", "x.pdf"),
                   *((f"c{n}", f"{{{{attach: c{n + 1}}}}}", "x.pdf") for n in range(1, 7)),
                   ("c7", many + last, "x.pdf"), *((f"l{n}", f"L{n}", "x.pdf") for n in range(300)))
    heads = "".join(f"# H{n} {{{{attach: c0}}}} {{{{ref: h0}}}} {{#h{n}}}\n\n" for n in range(1000))
    result = render(source + heads, format="text", overrides=NONE)
    assert count < 200_000 and "H999" in result.output


def test_a_title_that_refers_back_to_a_heading_reads_whole() -> None:
    source = front(("s", "Schedule to {{ref: fees}}", "s.pdf"))
    result = render(source + "# Services in {{attach: s}} {{ref: end}}\n\n# Fees by {{attach: s}} {#fees}\n\n# End {#end}\n\n"
                    "See {{ref: fees}}.\n", format="text", overrides=NONE)
    assert "See Fees by Schedule to Fees by" in result.output and found(result, "render-designation-cycle")


def test_a_heading_that_shows_a_title_with_a_reference_is_referred_to_as_it_reads() -> None:
    source = front(("s", "Schedule to {{ref: fees}}", "s.pdf"))
    result = render(source + "# Services in {{attach: s}} {#services}\n\n# Fees {#fees}\n\nSee {{ref: services}}.\n",
                    format="text", overrides=NONE)
    assert "See Services in Schedule to Fees." in result.output and "BROKEN" not in result.output


@pytest.mark.parametrize("titles", [6, 8, 9, 12, 20])
def test_a_circle_through_many_titles_and_a_heading(titles: int) -> None:
    source = front(*((f"a{n}", f"A{n} {{{{attach: a{n + 1}}}}}", "x.pdf") for n in range(titles - 1)),
                   (f"a{titles - 1}", "last {{ref: h}}", "x.pdf"),
                   *((f"b{n}", f"B{n} {{{{attach: b{n + 1}}}}}", "x.pdf") for n in range(12)), ("b12", "end", "x.pdf"))
    result = render(source + "# K {{attach: a0}}\n\n# H {{attach: a0}} {#h}\n\n# M {{attach: b0}} {#m}\n\n"
                    "See {{ref: h}}.\n\nSee {{ref: m}} and {{attach: b0}}.\n", format="text", overrides=NONE)
    whole = " ".join(f"A{n}" for n in range(titles - 1)) + " last"
    other = " ".join(f"B{n}" for n in range(12)) + " end"
    assert f"See H {whole} H" in result.output or found(result, "render-title-limit")
    assert f"See M {other} and {other}." in result.output
    # The titles are read twice around the circle.
    assert found(result, "render-title-limit" if titles > 8 else "render-designation-cycle")


def test_what_is_cut_deep_inside_titles_reads_whole_elsewhere() -> None:
    """A title, a term or a heading that has room on its own, first read where there is none left."""
    chain = [(f"a{n}", f"A{n} {{{{attach: a{n + 1}}}}}", "x.pdf") for n in range(15)]
    short = [("b0", "B0 {{attach: b1}}", "x.pdf"), ("b1", "B1 {{attach: b2}}", "x.pdf"), ("b2", "B2", "x.pdf")]
    source = front(*chain, ("a15", "last {{term: t}}", "x.pdf"), *short)
    result = render(source + '# One\n\n"Term {{attach: b0}}" {{def: t}}.\n\nSee {{term: t}}.\n', format="text")
    assert "See Term B0 B1 B2." in result.output
    source = front(*chain, ("a15", "last {{ref: h}}", "x.pdf"), *short)
    result = render(source + "# K {{attach: a0}}\n\n# H {{attach: b0}} {#h}\n\nSee {{ref: h}}.\n", format="text",
                    overrides=NONE)
    assert "See H B0 B1 B2." in result.output
    source = front(("x", "X {{term: t0}}", "x.pdf"), ("y", "Y {{term: q0}}", "y.pdf"))
    terms = "".join(f'"T {{{{term: t{n + 1}}}}}" {{{{def: t{n}}}}}\n\n' for n in range(29)) + '"{{attach: y}}" {{def: t29}}\n\n'
    terms += "".join(f'"Q{n} {{{{term: q{n + 1}}}}}" {{{{def: q{n}}}}}\n\n' for n in range(5)) + '"end" {{def: q5}}\n'
    result = render(source + "# One\n\nSee {{attach: y}} and {{term: q0}}.\n\n" + terms, format="text")
    assert "See Y Q0 Q1 Q2 Q3 Q4 end and Q0 Q1 Q2 Q3 Q4 end." in result.output
    source = front(("a", "A {{term: t}}", "x.pdf")) + '# One\n\nSee {{term: t}}.\n\n"Term {{attach: a}}" {{def: t}}\n'
    assert "See Term A Term a." in render(source, format="text").output


def test_a_reference_in_a_title_is_reported_as_it_reads_in_the_end() -> None:
    source = front(("a", "Annex {{ref: p}}", "a.lgd")) + "# First {{ref: z}} {#f}\n\nPara. {#p}\n\n# Z {#z}\n"
    said = found(made(source, {"a.lgd": "## H {{attach: a}}\n"}, overrides=NONE), "ref-not-enumerated")
    assert ["'First Z'" in d.message for d in said] == [True]


def test_a_title_that_refers_to_a_long_heading_is_read_before_all_are() -> None:
    long = "word " * 300
    source = front(("a", "Annex to {{ref: k}}", "a.lgd"))
    for body, file in ((f"# K {long} {{#k}}\n\n# H {{{{attach: a}}}}\n", "## P\n"),
                       (f"# K {long} {{#k}}\n", "## See {{attach: a}}\n")):
        assert "Annex to K word" in made(source + body, {"a.lgd": file}, overrides=NONE).output


@pytest.mark.parametrize("name", ["ld0", "ld1", "LD 1", "a", "A"])
def test_no_heading_shares_the_name_of_what_stands_for_an_attachment(name: str) -> None:
    target = name.lower().replace(" ", "-")
    result = made(front(("a1", "A", "a.lgd"), ("b1", "B", "b.lgd")) + f"# One\n\n{{{{ref: {target}}}}}\n",
                  {"a.lgd": "## P\n", "b.lgd": f"## {name}\n"})
    assert "BROKEN" not in result.output and not found(result, "ref-broken")


@pytest.mark.parametrize(("titles", "head", "overrides", "fields"), [
    (("{{attach: b}}", "{{attach: a}}"), "One", {}, 0),
    (("{{attach: a}}", "B"), "One", {}, 1),
    (("A {{ref: h}}", "B"), "H {{attach: a}}", NONE, 1),
    (("A {{ref: h}}", "B"), "H {{attach: a}}", {}, 3),
    (("A {{attach: b}}", "B"), "One", {}, 3),
    (("A {{attach: b, label=two}}", "B {{attach: a, label=one}}"), "One", {}, 2),
    (("A {{ref: h}}", "B"), "H [see {{attach: a}}](https://example.com)", NONE, 2),
])
def test_no_field_for_a_title_stands_inside_it(titles: tuple[str, str], head: str, overrides: dict[str, Any],
                                               fields: int) -> None:
    source = front(("a", titles[0], "a.pdf"), ("b", titles[1], "b.pdf"))
    result = render(source + f"# {head} {{#h}}\n\n{{{{attach: a}}}} {{{{attach: b}}}}\n", format="docx", overrides=overrides)
    assert parts(result.binary or b"")["word/document.xml"].count(b"REF ldatt_") == fields


@pytest.mark.parametrize("file", [
    "## Fees [under {{ref: k}}](https://e.com) {#h}\n\n## K {{attach: a}} {#k}\n",
    "## Fees [under {{attach: a}}](javascript:x) {#h}\n",
    "## Fees [under {{attach: a}}](https://e.com) {#h}\n",
    "## Fees {{attach: a}} {#h}\n",
])
def test_no_bookmark_leads_back_into_itself(file: str) -> None:
    result = made(front(("a", "Annex {{ref: h}}", "a.lgd")) + "# One\n\n{{attach: a}} {{ref: h}}\n", {"a.lgd": file}, "docx",
                  overrides=NONE)
    names, opened, inside = {}, set(), {}
    for element in ET.fromstring(parts(result.binary or b"")["word/document.xml"]).iter():
        if element.tag == f"{W}bookmarkStart":
            names[element.get(f"{W}id")] = element.get(f"{W}name")
            opened.add(element.get(f"{W}name"))
        elif element.tag == f"{W}bookmarkEnd":
            opened.discard(names[element.get(f"{W}id")])
        elif element.tag == f"{W}instrText" and (element.text or "").split()[0] == "REF":
            for name in opened:
                inside.setdefault(name, set()).add((element.text or "").split()[1])
    for name in inside:
        reached, pending = set(), [name]
        while pending:
            new = inside.get(pending.pop(), set()) - reached
            reached |= new
            pending += new
        assert name not in reached


def test_a_reference_into_an_attachment_that_is_refused_is_an_error() -> None:
    result = made(front(("a", "A", "a.lgd")) + "# One\n\n{{ref: k}}\n",
                  {"a.lgd": "## P {#k}\n\n" + "*a **b " * 60 + "x" + "** c*" * 60 + "\n"})
    assert "[BROKEN REF: k]" in result.output and len(found(result, "ref-broken")) == 1


def test_which_of_many_units_is_meant_is_worked_out_once(monkeypatch: pytest.MonkeyPatch) -> None:
    count = 0
    work = Resolver._exclusive

    def counted(self: Resolver, *presences: Any) -> bool:
        nonlocal count
        count += 1
        return work(self, *presences)

    monkeypatch.setattr(Resolver, "_exclusive", counted)
    choices = "".join(f"      v{n}: Choice {n}\n" for n in range(100))
    source = front(*(("a", f"A{n}", "x.pdf", f"c:v{n}") for n in range(100)),
                   extra=f"questions:\n  c:\n    type: choice\n    prompt: C\n    choices:\n{choices}")
    result = render(source + "# One {when=c:v99}\n\n" + "{{attach: a}}\n\n" * 500, format="text")
    assert result.output.count("A99") == 501 and count < 10_000


def test_a_heading_with_the_id_of_its_attachment_keeps_it() -> None:
    result = made(front(("pricing", "Prices", "p.lgd")) + "# One\n\n{{ref: pricing}}\n",
                  {"p.lgd": "## Rates {#pricing}\n\n{{ref: pricing}}\n"})
    assert "BROKEN" not in result.output and not found(result, "ref-broken")


def test_a_title_that_reads_a_cut_one_is_not_kept() -> None:
    source = front(("s", "Schedule to {{ref: fees}}", "s.pdf"), ("u", "Annex with {{attach: s}}", "u.pdf"))
    for first in ("{{attach: s}} and {{attach: u}}", "{{attach: u}} and {{attach: s}}"):
        result = render(source + f"# Fees by {first} {{#fees}}\n\n# Work under {{{{attach: u}}}} {{#work}}\n\n"
                        "# End {{ref: fees}}\n\nSee {{ref: work}}\n", format="text", overrides=NONE)
        heading = next(line for line in result.output.splitlines() if line.startswith("Work under"))
        assert f"See {heading}" in result.output


@pytest.mark.parametrize("files", [{"a.lgd": "## P\n"}, {"a.lgd": "## P\n\n{{include: b.lgd}}\n", "b.lgd": "## P\n"}])
def test_a_reference_only_an_include_would_hold_is_an_error(files: dict[str, str]) -> None:
    more = [("b", "B", "b.lgd")] if len(files) > 1 else []
    body = "# One\n\n{{ref: p-2}} {{ref: p-3}}\n" + ("" if more else "\n{{include: a.lgd}}\n")
    result = made(front(("a", "A", "a.lgd"), *more) + body, files)
    for name in re.findall(r"\[BROKEN REF: ([^]]+)\]", result.output):
        assert [d.level for d in found(result, "ref-broken") if f"'{name}'" in d.message] == ["error"], name
    assert "[BROKEN REF: p-3]" in result.output


def test_a_title_shown_elsewhere_is_bounded() -> None:
    source = front(*((f"a{n}", f"{{{{attach: a{n + 1}}}}}" * 20, "x.pdf") for n in range(7)), ("a7", "end", "x.pdf"))
    result = render(source + "# One\n", format="text")
    assert len(result.output) < 200_000 and found(result, "render-title-limit")


def test_an_attachment_nested_too_deeply_stops_only_itself() -> None:
    deep = "## P {#p}\n\n" + "*a **b " * 60 + "x" + "** c*" * 60 + "\n"
    with pytest.raises(DocumentError):
        render("# B\n\n" + deep.split("\n\n")[1])
    result = made(TWO + "# One\n\n{{ref: q}}\n", {"a.lgd": deep, "b.lgd": "## Q {#q}\n"})
    assert "[NOT PROCESSED: attachment a.lgd]" in result.output and "Annex B, 1" in result.output
    finding, = found(result, "render-not-processed")
    assert "levels deep" in finding.message and finding.file == "main.lgd" and finding.line


def test_a_template_with_too_much_attachment_text_is_refused_as_such(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("legaldown_render.annexes.MAX_ANNEX_TEXT", 30)
    source = front(("a", "Annex A", "a.lgd", "opt"), extra=QUESTION) + "# One\n"
    with pytest.raises(RenderRefused, match="too much text") as refused:
        made(source, {"a.lgd": "## P\n\n" + "x" * 40}, answers={"opt": True, "who": "x"})
    first = refused.value.diagnostics[0]
    assert first.rule == "render-not-processed" and "30 characters" in first.message and first.line
    assert not [d for d in refused.value.diagnostics if d.rule == "attachment-file-missing"]


def test_an_attachment_is_not_checked_against_the_whole_frontmatter(monkeypatch: pytest.MonkeyPatch) -> None:
    """What each file's own validation is given is what its numbers depend on."""
    given = []
    real = validate
    monkeypatch.setattr("legaldown_render.annexes.validate", lambda document, **mode: (
        mode or given.append((len(document.metadata.attachments), sorted(document.metadata.questions))),
        real(document, **mode))[1])
    files = {f"{n}.lgd": "## P\n" for n in range(4)} | {"4.lgd": "## P {#p when=opt}\n\n## Q {#p when=!opt}\n\n## R\n"}
    source = front(*((f"a{n}", "A", f"{n}.lgd") for n in range(5)), extra=QUESTION) + "# One\n"
    output = made(source, files).output
    assert sorted(given) == [(0, [])] * 4 + [(0, ["opt"]), (5, ["opt", "who"])]
    assert "1. P" in output and "1. Q" in output and "2. R" in output


def test_a_file_the_validator_would_leave_out_is_not_drawn() -> None:
    """It checks references across a limited number of blocks, and would report those into the rest as broken."""
    source = front(("a", "A", "a.lgd"), ("b", "B", "b.lgd")) + "# One\n\n{{ref: p}} {{ref: q}}\n"
    result = made(source, {"a.lgd": "## P {#p}\n" + "x\n\n" * 25_100, "b.lgd": "## Q {#q}\n"})
    assert "[NOT PROCESSED: attachment a.lgd]" in result.output and "[BROKEN REF: p] B, 1" in result.output
    assert len(found(result, "ref-broken")) == 1 and "50000 lines" in found(result, "render-not-processed")[0].message


def test_an_untrusted_style_names_the_part_of_a_reference_once() -> None:
    twice = {"references.scoped": "{scope}{scope} {reference}"}
    assert "Annex AAnnex A 1" in made(ONE + "# One\n\n{{ref: p}}\n", {"a.lgd": "## P {#p}\n"}, overrides=twice).output
    with pytest.raises(StyleError, match="may use {scope} once"):
        made(ONE + "# One\n", {}, overrides=twice, untrusted=True, document_root=".")


def test_an_anchor_in_the_opening_of_an_annex_is_what_the_validator_has_it() -> None:
    """legaldown-validator 0.6.0 reads an annex after the text before it: with no heading above, it is the document's
    preamble (§4.4). What it reports as broken is broken in the output, and what it accepts resolves."""
    files = {"a.lgd": "opening {#start}\n\n- item {#item}\n\n## P\n"}
    for body in ("", "# One\n\n"):
        result = made(ONE + body + "{{ref: start}} {{ref: item}}\n", files)
        assert result.output.count("BROKEN REF") == len(found(result, "ref-broken")) == (0 if body or HEADED else 2)
        assert ("{#start}" in result.output) == (not body and not HEADED)


# -- One namespace ---------------------------------------------------------------------


def test_identifiers_are_one_set_over_the_files_as_the_validator_has_them() -> None:
    """A heading's automatic identifier yields to any explicit one and to an earlier heading, in any file (§5.5). The
    validator says so per heading; the renderer's identifiers are compared with what it says."""
    files = {"a.lgd": "## Term\n\n## Fees\n\n## Annex A\n", "b.lgd": "## Term\n\n## Other {#fees}\n\n- x {#scope}\n"}
    source = TWO + "# Term\n\n# Scope\n"
    result = made(source, files)
    anchors = [[s.identifier for s in part.sections] for part in (result.tree, *result.tree.attachments)]
    assert anchors == [["term", "scope-2"], ["term-2", "fees-2", "annex-a"], ["term-3", "fees"]]
    adjusted = {(d.file, d.line): re.search(r"adjusted to '([^']+)'", d.message)[1]  # type: ignore[index]
                for d in found(result, "anchor-autogen-collision")}
    assert adjusted == {("main.lgd", 14): "scope-2", ("a.lgd", 1): "term-2", ("a.lgd", 3): "fees-2", ("b.lgd", 1): "term-3"}
    every = [a for part in anchors for a in part]
    assert len(set(every)) == len(every)


def test_the_combined_document_adds_nothing_to_a_document_whose_annexes_are_empty() -> None:
    document = parse((DOCUMENTS / "features.lgd").read_text(encoding="utf-8"))
    reader = AnnexReader(lambda path: "", document)
    result = validate(document, resolve=reader)
    annexes = read_annexes(document, result, reader)
    assert annexes.body_identifiers == tuple(s.identifier for s in result.index.sections)


def test_a_term_defined_in_an_annex_is_a_link_to_it() -> None:
    files = {"a.lgd": '## P\n\nThe "Base Fee" {{def: fee}} is {{ref: p}}.\n'}
    result = made(ONE + "# One\n\n{{term: fee}} {{term: fee, label=x}}\n", files, "html")
    assert 'href="#def:fee">Base Fee</a>' in result.output and 'id="def:fee"' in result.output


def test_every_link_of_the_tree_leads_somewhere() -> None:
    tree = render(ANNEXES, format="html", resolve=READ).tree
    assert_resolved(tree)
    targets = {i.target for i in iter_tree_inlines(tree) if isinstance(i, CrossRef)}
    assert len(targets) > 5 and targets <= tree_anchors(tree)


def test_a_reference_says_what_is_around_it() -> None:
    tree = made(BODY, FILES, overrides={"references.scoped": "({scope}: {reference}!)"}).tree
    refs = [i for i in iter_tree_inlines(tree) if isinstance(i, CrossRef) and i.before]
    assert refs and all(r.text == r.before + r.reference + r.after for r in refs)
    assert (refs[0].before, refs[0].reference, refs[0].after) == ("(Annex A: ", "1", "!)")


# -- Paths ------------------------------------------------------------------------------


def test_the_paths_in_an_annex_are_relative_to_it() -> None:
    source = front(("a", "A", "docs a/a.lgd"), ("b", "B", "b.pdf")) + "# One\n"
    text = "## P\n\n![x](img/x.png) [y](../y.html) [z](https://example.com/) [q](#p) {{attach: b}}\n"
    page = made(source, {"docs a/a.lgd": text}, "html", overrides={"attachments.render": "omit"}).output
    for target in ('src="docs%20a/img/x.png"', 'href="docs%20a/../y.html"', 'href="https://example.com/"', 'href="#p"',
                   'href="b.pdf"'):
        assert target in page


def test_the_document_root_bounds_the_paths_of_an_annex() -> None:
    source = front(("a", "A", "s/a.lgd")) + "# One\n"
    for path, outside in (("../x.png", False), ("../../x.png", True)):
        result = made(source, {"s/a.lgd": f"## P\n\n![x]({path})\n"}, document_root=".")
        assert [(d.file, d.line) for d in found(result, "path-outside-root")] == [("s/a.lgd", 3)] * outside


# -- Templates ------------------------------------------------------------------------------


TEMPLATE = front(("a", "Annex for {{placeholder: who}}", "a.lgd", "opt"), ("b", "Annex B", "b.lgd", "!opt"),
                 extra=QUESTION) + "# One\n\nSee {{ref: p}}. {when=opt}\n\nSee {{ref: r}}. {when=!opt}\n"
PARTS = {"a.lgd": "## P {#p}\n\nFor {{placeholder: who}}.\n\n## Yes {when=opt}\n\n## No {when=!opt}\n", "b.lgd": "## R {#r}\n"}


def test_a_template_is_assembled_with_its_annexes() -> None:
    kept = made(TEMPLATE, PARTS, answers={"opt": True, "who": "Dan"}).output
    assert "See Annex for Dan, 1." in kept and "For Dan." in kept and "2. Yes" in kept
    assert "No" not in kept and "Annex B" not in kept
    dropped = made(TEMPLATE, PARTS, answers={"opt": False, "who": "Dan"}).output
    assert "See Annex B, 1." in dropped and "1. R" in dropped and "Annex for" not in dropped


def test_a_template_with_annexes_needs_the_reader() -> None:
    with pytest.raises(RenderRefused):
        render(TEMPLATE, answers={"opt": True, "who": "Dan"})


def test_an_unanswered_template_shows_the_condition_of_an_annex_and_its_blanks() -> None:
    output = made(TEMPLATE, PARTS).output
    assert "Annex for [_____]\n[Only if: opt]" in output and "For [_____]." in output


# -- The style ---------------------------------------------------------------------------------


@pytest.mark.parametrize("overrides", [{"attachments.numbering": "sometimes"}, {"references.scoped": "{scope}"},
                                       {"references.scoped": "{reference}"}, {"references.scoped": "{scope} {reference} {x}"}])
def test_the_settings_are_checked(overrides: dict) -> None:
    with pytest.raises(StyleError):
        made(ONE + "# One\n", overrides=overrides)


def test_the_contents_lists_the_sections_of_an_annex_below_its_title() -> None:
    def entries(depth: int) -> list[tuple[int, str | None]]:
        settings = {"contents.enabled": True, "contents.depth": depth}
        return [(e.level, e.label) for e in made(BODY, FILES, overrides=settings).tree.contents]

    assert entries(2) == [(1, "1."), (1, "2."), (1, None), (2, None), (2, None)]
    assert entries(3) == [(1, "1."), (1, "2."), (1, None), (2, None), (3, "1."), (2, None), (3, "1.")]
    assert entries(4)[5] == (4, "1.1")


# -- HTML -------------------------------------------------------------------------------------------


def test_the_headings_of_an_annex_are_below_its_title() -> None:
    page = made(ONE + "# One\n", {"a.lgd": "## P\n\n### Q\n\n#### R\n\n##### S\n"}, "html").output
    assert re.findall(r"<(h\d) class=\"ld-heading\"", page) == ["h2", "h4", "h5", "h6", "h6"]
    assert page.count("<section") == page.count("</section>")


# -- The three formats of the test document --------------------------------------------------------------


@pytest.mark.parametrize(("name", "output_format", "settings"), [
    ("annexes.default.txt", "text", {}), ("annexes.default.html", "html", {}),
    ("annexes.continue.txt", "text", {"overrides": {**CONTINUE, "contents.enabled": True, "contents.depth": 5}}),
])
def test_golden(name: str, output_format: str, settings: dict, update_golden: bool) -> None:
    output = render(ANNEXES, format=output_format, resolve=READ, **settings).output
    golden = GOLDEN / name
    if update_golden:
        golden.write_text(output, encoding="utf-8", newline="\n")
    assert output == golden.read_bytes().decode("utf-8")


#: Documents whose annexes put Word's numbering to the test, with the reader of each.
WORD: dict[str, tuple[str, Callable[[str], str | None]]] = {
    "annexes": (ANNEXES, READ),
    "references": (BODY, FILES.get),
    "no headings above": (TWO + "Text.\n", {"a.lgd": "- x\n- y\n\n## P\n\n1. one\n2. two\n", "b.lgd": "- x\n"}.get),
    "alternatives": (
        front(("a", "A", "a.lgd", "opt"), ("b", "B", "b.lgd", "!opt"), ("c", "C", "c.lgd"), extra=QUESTION)
        + "# One {#one when=opt}\n\n## Sub\n\n# One {#one when=!opt}\n\n## Sub\n",
        {"a.lgd": "## P {#p when=opt}\n\n- i\n\n## P {#p when=!opt}\n\n### Under\n\n- i\n\n## Q\n\n### Under\n",
         "b.lgd": "## R\n\n### S\n\n## T\n", "c.lgd": "## U {#u}\n\n{{ref: u}} {{ref: one}}\n"}.get),
    "a name in each of two": (
        front(("a", "A", "a.lgd", "opt"), ("b", "B", "b.lgd", "!opt"), extra=QUESTION)
        + "# One\n\n- x {#both when=opt}\n\n{{ref: both}} {{ref: fee}} {{term: t}} {when=!opt}\n\n{{ref: fee}} {{term: t}}\n",
        {"a.lgd": '## Fee {#fee}\n\nThe "T" {{def: t}} {{ref: fee}}\n',
         "b.lgd": '## P\n\n## Fee {#fee}\n\nThe "U" {{def: t}} {{term: t}}\n\n- y {#both}\n'}.get),
    "a deeper heading first": (
        TWO + "# One\n\n# Two\n\n## Under\n\n{{ref: bg}} {{ref: i}} {{ref: w}}\n",
        {"a.lgd": "### Background {#bg}\n\n- i {#i}\n\n## Rates\n\n### More\n", "b.lgd": "#### Way down {#w}\n\n- x\n"}.get),
    "deep": (ONE + "# One\n\n## Two\n\n### Three\n",
             {"a.lgd": "## P\n\n### Q\n\n- a\n  - b {#b}\n\n#### R\n\n##### S\n\n###### T\n\ntext\n\n## P2\n\n{{ref: b}}\n"}.get),
}


@pytest.mark.parametrize("numbering", ["restart", "continue"])
@pytest.mark.parametrize("variant", VARIANTS)
@pytest.mark.parametrize("name", WORD)
def test_word_counts_as_the_renderer_does(name: str, variant: str, numbering: str) -> None:
    source, read = WORD[name]
    settings = VARIANTS[variant]
    overrides = {**settings.get("overrides", {}), "attachments.numbering": numbering}
    result = render(source, format="text", resolve=read, **{**settings, "overrides": overrides})
    assert_planned_as_resolved(result, *plan_docx(result.tree))


def test_word_counts_on_from_the_body_or_from_one_in_a_list_of_the_attachments_own() -> None:
    """Under ``continue`` an article added in Word moves the numbers of the attachments, which are on its list."""
    def heading_lists(**settings: object) -> list[tuple[int | None, int]]:
        plan, _ = plan_docx(made(BODY, FILES, **settings).tree)
        assert not any(num.start_overrides for num in plan.nums if num.id in {u.num_id for u in plan.units.values() if u.kind == "section"})
        kinds = {num.id: next(a for a in plan.abstract_nums if a.id == num.abstract_id) for num in plan.nums}
        found = dict.fromkeys(unit.num_id for unit in plan.units.values() if unit.kind == "section")
        assert all(kinds[n].kind == "headings" for n in found)
        return [(n, kinds[n].levels[0].start) for n in found]

    assert [start for _, start in heading_lists()] == [1, 1, 1]
    assert heading_lists(overrides=CONTINUE) == [(1, 1)]


def _styles_of(data: bytes) -> list[tuple[str, str]]:
    """The style and the text of every paragraph."""
    root = ET.fromstring(parts(data)["word/document.xml"])
    return [((style.get(f"{W}val") if (style := node.find(f"{W}pPr/{W}pStyle")) is not None else "") or "",
             "".join(t.text or "" for t in node.iter(f"{W}t"))) for node in root.iter(f"{W}p")]


def test_the_headings_of_an_annex_are_not_among_the_articles_in_word() -> None:
    """Word's contents lists the styles ``heading 1`` to ``heading N`` by their number, whatever outline level a paragraph
    says: an annex's headings have styles of their own, and none where there is no annex."""
    data = made(BODY, FILES, "docx").binary
    assert [s for s in _styles_of(data) if "Heading" in s[0]] == [
        ("Heading1", "One"), ("Heading1", "Two"), ("AttachmentsHeading", "Attachments"), ("AttachmentHeading1", "P"),
        ("AttachmentHeading2", "Q"), ("AttachmentHeading1", "R")]
    assert b"AttachmentHeading1" in parts(data)["word/styles.xml"]
    assert b"AttachmentHeading1" not in parts(render(BODY, format="docx").binary)["word/styles.xml"]


def test_the_title_in_a_reference_is_text_and_the_number_is_a_field() -> None:
    document = parts(made(BODY, FILES, "docx").binary)["word/document.xml"].decode()
    before, _, after = document.partition("Annex A, </w:t>")
    assert before and re.search(r"^.{0,300}REF ld_p \\", after, re.S)


@pytest.mark.ooxml_schema
@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("name", WORD)
def test_the_word_file_validates(name: str, style: str) -> None:
    require_schemas()
    source, read = WORD[name]
    assert validation_errors(render(source, format="docx", resolve=read, **STYLES[style]).binary) == []


@pytest.mark.libreoffice
def test_libreoffice_shows_what_the_text_writer_prints() -> None:
    """With the fields and the contents updated: the numbers of each annex, the references into it, and its headings in the
    table of contents."""
    require_libreoffice()
    cases: dict[str, Shown] = {}
    for name, (source, read) in WORD.items():
        for style, settings in STYLES.items():
            for numbering in ("restart", "continue"):
                options = {**settings, "overrides": {**settings["overrides"], "attachments.numbering": numbering}}
                docx = render(source, format="docx", resolve=read, **options)
                text = render(source, format="text", resolve=read, **options)
                rules = frozenset(d.rule for d in docx.diagnostics)
                cases[f"c{len(cases)}"] = Shown(f"{name} {numbering}", style, text.tree, text.output, rules, docx.binary)
    for numbering in ("restart", "continue"):  # a contents that leaves the attachments out
        options = {"overrides": {"attachments.numbering": numbering, "contents.enabled": True, "contents.attachments": False}}
        docx, text = (render(BODY, format=fmt, resolve=FILES.get, **options) for fmt in ("docx", "text"))
        rules = frozenset(d.rule for d in docx.diagnostics)
        cases[f"c{len(cases)}"] = Shown(f"articles only {numbering}", "default", text.tree, text.output, rules, docx.binary)
    exported = libreoffice_export({key: case.data for key, case in cases.items()})
    wrong: list[str] = []
    for key, case in cases.items():
        case.shown = exported[key]
        try:
            check(case)
        except AssertionError as error:
            wrong.append(f"{case.style}/{case.name}: {error}")
    assert not wrong, "\n\n".join(wrong)


# -- The command line and the specification ---------------------------------------------------------------


def test_the_command_line_reads_the_files_when_told_to() -> None:
    path = str(DOCUMENTS / "annexes.lgd")
    plain = run_cli_text(path, "-f", "text", "-q", "-o", "-")
    assert "File: schedules/pricing.lgd" in plain.stdout
    read = run_cli_text(path, "-f", "text", "--attachments", "-o", "-")
    assert read.returncode == 0 and read.stdout == (GOLDEN / "annexes.default.txt").read_text(encoding="utf-8")
    assert f"{DOCUMENTS / 'schedules' / 'pricing.lgd'}:19: warning: [anchor-autogen-collision]" in read.stderr


def test_standard_input_is_at_the_root_for_the_files_too(tmp_path: Path) -> None:
    """``--root``: standard input counts as at that directory, so what it attaches is read there and nowhere else."""
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    for directory in (root, elsewhere):
        directory.mkdir()
        (directory / "a.lgd").write_text(f"## In {directory.name}\n", encoding="utf-8")
    for extra, shown in ((["--untrusted", "--root", str(root)], "In root"), ([], "In elsewhere")):
        done = run_cli("-", "-f", "text", "--attachments", *extra, stdin=ONE + "# One\n", cwd=elsewhere)
        assert done.returncode == 0 and shown in done.stdout.decode("utf-8")


def test_one_file_by_two_paths_is_an_error_as_for_the_validator(tmp_path: Path) -> None:
    (tmp_path / "a.lgd").write_text("## P\n", encoding="utf-8")
    try:
        (tmp_path / "b.lgd").symlink_to(tmp_path / "a.lgd")
    except OSError:
        pytest.skip("no symbolic links here")
    result = render(TWO + "# One\n", format="text", resolve=file_loader(tmp_path))
    assert len(found(result, "ldv-file-spelling-duplicate")) == 1
    for overrides in ({}, {"attachments.render": "omit"}):
        output = render(TWO + "# One\n", format="text", resolve=file_loader(tmp_path), overrides=overrides).output
        assert "1. P" in output and "Annex B" in output and "[NOT PROCESSED: attachment b.lgd]" in output
    with pytest.raises(RenderRefused):
        render(TWO + "# One\n", format="text", resolve=file_loader(tmp_path), strict=True)


def test_a_finding_about_word_is_made_in_each_file() -> None:
    long = "- x\n" * 28
    result = made(TWO + "text\n\n" * 40 + "# One\n\n" + long, {"a.lgd": "## P\n\n" + long, "b.lgd": long}, "docx")
    assert [(d.file, d.line) for d in found(result, "render-docx-letter-overflow")] == [
        ("main.lgd", 121), ("a.lgd", 30), ("b.lgd", 28)]


def test_an_attachment_without_an_id_takes_no_identifier() -> None:
    source = ONE.replace("id: a", 'id: ""').replace("Annex A", "Fees") + "# One\n\n{{ref: fees}}\n"
    result = made(source, {"a.lgd": "## Fees\n"})
    assert "BROKEN" not in result.output and not found(result, "ref-broken") and "Fees, 1" in result.output


@pytest.mark.parametrize(("title", "count"), [("Main", 0), ("", 1)])
def test_a_reference_into_a_document_with_no_title_is_ambiguous(title: str, count: int) -> None:
    source = ONE.replace('title: "Main"', f'title: "{title}"') + "# One {#one}\n"
    result = made(source, {"a.lgd": "## P {#p}\n\n{{ref: one}} {{ref: p}}\n"})
    assert len(found(result, "render-ref-ambiguous")) == count


def test_an_ambiguous_heading_is_found_whatever_was_read_first() -> None:
    source = front(("a", "About {{ref: s1}}", "a.pdf")) + "# S {#s1}\n\n{{ref: s1}}\n\n# On {{attach: a}}\n\n# S {#s2}\n"
    assert found(made(source, {}, overrides=NONE), "render-ref-ambiguous")


def test_an_untrusted_document_reads_only_through_the_callers_reader() -> None:
    result = made(ONE + "# One\n", {"a.lgd": "## P\n\n[x](javascript:alert(1)) <b>x</b>\n"}, "html", untrusted=True,
                  document_root=".")
    assert "1." in result.output and "javascript:" not in result.output.split("</style>")[-1].replace("javascript:alert(1)", "")
    assert "href=\"javascript" not in result.output and "<b>x</b>" not in result.output
    with pytest.raises(OptionsError):
        render(ONE + "# One\n", RenderOptions(resolve={}.get, untrusted=True))


@pytest.mark.conformance
@pytest.mark.parametrize("style", ["default", "outline", "continental"])
def test_the_examples_of_the_specification_with_their_annexes(style: str) -> None:
    root = spec_root()
    if root is None:
        tool_missing("no LegalDown specification checkout (set LEGALDOWN_SPEC_DIR)")
    drawn = 0
    for path in sorted((root / "examples").rglob("*.lgd")) + sorted((root / "fixtures" / "valid").rglob("*.lgd")):
        source = path.read_text(encoding="utf-8")
        if not source.startswith("---"):
            continue
        for output_format in ("text", "html", "docx"):
            result = render(source, format=output_format, style=style, resolve=file_loader(path.parent))
        assert_resolved(result.tree)
        drawn += sum(bool(a.preamble or a.sections) for a in result.tree.attachments)
    assert drawn >= 3
