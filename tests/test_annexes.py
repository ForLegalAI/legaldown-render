"""The content of LegalDown attachment files (§12.4, §13.8, docs/decisions/0009): what is read and what is refused, one
numbering and one namespace over several files, references across them, and the three writers."""
from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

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
from legaldown import file_loader, serializer
from test_docx_acceptance import STYLES, Shown, check
from test_docx_plan import VARIANTS, assert_planned_as_resolved

from legaldown_render import DocumentError, OptionsError, RenderOptions, RenderRefused, StyleError, render
from legaldown_render.resolve.docx_plan import plan_docx
from legaldown_render.tree import (
    CrossRef,
    TermRef,
    Value,
    assert_resolved,
    iter_tree_inlines,
    plain_text,
    tree_anchors,
)

ANNEXES = (DOCUMENTS / "annexes.lgd").read_text(encoding="utf-8")
READ = file_loader(DOCUMENTS)
NONE = {"numbering.scheme": "none"}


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
    """An attachment shows its title and a marker, and nothing says that a file is missing (§17.2)."""
    result = render(ANNEXES, format="text")
    assert "[NOT PROCESSED: attachment schedules/pricing.lgd]" in result.output and "Rates" not in result.output
    assert not found(result, "attachment-file-missing") and found(result, "check-not-performed")
    assert not any(a.sections for a in result.tree.attachments)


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
    # The file two attachments declare is shown once (§12.2), and a file outside the directory not at all.
    assert [len(a.sections) for a in result.tree.attachments] == [1, 1, 0, 0, 0]
    assert [a.file for a in result.tree.attachments] == ["", "", "", "d.pdf", ""]
    assert "[NOT PROCESSED: attachment s/b.lgd]" in result.output and "[NOT PROCESSED: attachment ../up.lgd]" in result.output
    assert [(d.level, d.line) for d in found(result, "fragment-repeated")] == [("error", 16)]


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


@pytest.mark.parametrize(("text", "rule"), [
    ("---\ntitle: x\n---\n\n## P\n", "fragment-has-frontmatter"), ("# P\n\ntext\n", "fragment-heading-level"),
    ("text\n\n# P {#p}\n", "fragment-heading-level")])
def test_a_file_that_breaks_the_rules_of_an_attachment_file_is_drawn_with_its_errors(text: str, rule: str) -> None:
    result = made(ONE + "# One\n", {"a.lgd": text})
    assert "\n1. P" in result.output and "NOT PROCESSED" not in result.output and "title: x" not in result.output
    assert [(d.level, d.file) for d in found(result, rule)] == [("error", "a.lgd")]
    with pytest.raises(RenderRefused):
        made(ONE + "# One\n", {"a.lgd": text}, strict=True)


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
    """Long files a short document names cannot make the output long without end."""
    monkeypatch.setattr("legaldown_render.annexes.MAX_ANNEX_TEXT", 250)
    source = front(("a", "A", "a.lgd"), ("b", "B", "b.lgd"), ("c", "C", "c.lgd")) + "# One\n"
    files = {"a.lgd": "## P\n\n" + "x" * 94, "b.lgd": "## Q\n\n" + "y" * 194, "c.lgd": "## R\n\n" + "z" * 94}
    result = made(source, files)
    assert "x" * 94 in result.output and "z" * 94 in result.output and "y" * 94 not in result.output
    assert result.output.count("[NOT PROCESSED: attachment b.lgd]") == 1 and not found(result, "attachment-file-missing")
    [limit] = found(result, "render-attachment-limit")
    assert (limit.level, limit.line) == ("error", 9) and "250 characters" in limit.message
    assert [d.line for d in found(result, "content-not-rendered")] == [9]


def test_line_endings_and_a_byte_order_mark_are_read_as_in_the_document() -> None:
    result = made(ONE + "# One\n", {"a.lgd": "\ufeffintro\r\n\r\n## P\r\n\r\n{{ref: gone}}\r\n"})
    assert "\ufeff" not in result.output and "\r" not in result.output
    assert [(d.file, d.line) for d in found(result, "ref-broken")] == [("a.lgd", 5)]


# -- Findings ---------------------------------------------------------------------


def test_a_finding_names_the_file_it_is_in_and_the_documents_come_first() -> None:
    files = {"a.lgd": "## P {#p}\n\n- one {#i}\n\n{{include: x.lgd}}\n", "b.lgd": "{{include: x.lgd}}\n\n## Q\n"}
    result = made(TWO + "# One\n\ntext\n\ntext\n\n{{include: x.lgd}}\n", files)
    where = [(d.file, d.line) for d in found(result, "content-not-rendered")]
    assert where == [("main.lgd", 18), ("a.lgd", 5), ("b.lgd", 1)]
    assert all(type(d.line) is int for d in result.diagnostics if d.line is not None)


def test_the_same_finding_in_two_files_is_two() -> None:
    files = {"a.lgd": "## P\n\n![x](https://example.com/x.png)\n", "b.lgd": "## Q\n\n![x](https://example.com/x.png)\n"}
    result = made(TWO + "# One\n", files)
    assert sorted(d.file for d in result.diagnostics if d.rule == "content-not-rendered") == ["a.lgd", "b.lgd"]


# -- Numbers and references -----------------------------------------------------------


FILES = {"a.lgd": "## P {#p}\n\n- one {#item}\n\n### Q {#q}\n\n{{ref: p}} {{ref: r}} {{ref: one}}\n",
         "b.lgd": "opening\n\n- first {#first}\n- second\n\n## R {#r}\n\n{{ref: item}} {{ref: first}}\n"}
BODY = TWO + "# One {#one}\n\n# Two\n\n{{ref: p}} / {{ref: item}} / {{ref: q}} / {{ref: r}} / {{ref: first}}\n"


@pytest.mark.parametrize(("overrides", "body", "in_a", "in_b"), [
    ({}, "1 (Annex A) / 1(a) (Annex A) / 1.1 (Annex A) / 1 (Annex B) / (a) (Annex B)",
     "1 1 (Annex B) 1 (Main)", "1(a) (Annex A) (a)"),
    (NONE, "P (Annex A) / P (a) (Annex A) / Q (Annex A) / R (Annex B) / (a) (Annex B)",
     "P R (Annex B) One (Main)", "P (a) (Annex A) (a)"),
    ({"references.format": "§ {designation}", "references.scoped": "{reference} of {scope}"},
     "§ 1 of Annex A / § 1(a) of Annex A / § 1.1 of Annex A / § 1 of Annex B / § (a) of Annex B",
     "§ 1 § 1 of Annex B § 1 of Main", "§ 1(a) of Annex A § (a)"),
])
def test_a_reference_reads_from_where_it_stands(overrides: dict, body: str, in_a: str, in_b: str) -> None:
    output = lines(BODY, FILES, overrides=overrides)
    assert body in output and in_a in output and in_b in output


def test_each_annex_is_numbered_from_one() -> None:
    def labels(**settings: object) -> list[list[str | None]]:
        tree = made(BODY, FILES, **settings).tree
        return [[s.label for s in part.sections] for part in (tree, *tree.attachments)]

    assert labels() == [["1.", "2."], ["1.", "1.1"], ["1."]]


def test_alternative_clauses_in_an_annex_share_a_number() -> None:
    """Which needs the questions, and those are the document's."""
    text = "## Fee {#fee when=opt}\n\na\n\n## Fee {#fee when=!opt}\n\nb\n\n## End\n"
    tree = made(front(("a", "A", "a.lgd"), extra=QUESTION) + "# One\n", {"a.lgd": text}).tree
    assert [s.label for s in tree.attachments[0].sections] == ["1.", "1.", "2."]


def test_two_annexes_of_one_title_cannot_be_told_apart() -> None:
    source = front(("a", "Annex", "a.lgd"), ("b", "Annex", "b.lgd")) + "# One\n\n{{ref: p}}\n"
    files = {"a.lgd": "## P {#p}\n", "b.lgd": "## Q\n"}
    assert len(found(made(source, files), "ref-ambiguous")) == 1
    assert not found(made(source.replace("Annex", "Other", 1), files), "ref-ambiguous")


def test_a_long_title_is_cut_in_a_reference() -> None:
    source = front(("a", "T" * 5000, "a.lgd")) + "# One\n\n" + "{{ref: p}} " * 50 + "\n"
    assert len(made(source, {"a.lgd": "## P {#p}\n"}).output) < 50 * 1010 + 10000


def test_a_title_with_field_names_in_it_is_text() -> None:
    source = front(("a", "The {reference} {scope}", "a.lgd")) + "# One\n\n{{ref: p}}\n"
    assert "1 (The {reference} {scope})" in lines(source, {"a.lgd": "## P {#p}\n"})


@pytest.mark.parametrize("text", ["## P\n\n" + "line\n" * 4_000, "line\n" * 4_000 + "\n## P\n",
                                  "## P\n\n- item\n" + "  more\n" * 4_000, "## P\n\n" + "line\\\n" * 4_000 + "x\n"])
def test_an_attachment_is_never_written_out_to_be_validated(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """The validator writes out a document that was not parsed, in time that grows with the square of a paragraph."""
    written = []
    work = serializer.serialize
    monkeypatch.setattr(serializer, "serialize", lambda document: (written.append(len(work(document))), work(document))[1])
    made(front(("a", "A", "a.lgd")) + "# One\n\n" + "line\n" * 4_000, {"a.lgd": text})
    assert all(length < 1_000 for length in written)


def test_a_term_reads_as_it_is_defined_wherever_it_is_used() -> None:
    files = {"a.lgd": '## Rates {#rates}\n\nThe "Fee" {{def: fee}}. So the {{term: fee}}.\n',
             "b.lgd": '## Q\n\nA {{term: fee}} and "Double {{term: fee}}" {{def: double}}.\n'}
    output = lines(TWO + "# One\n\nBody {{term: fee}}, {{term: double}}, {{term: fee}}.\n", files)
    assert "Body Fee, Double Fee, Fee." in output
    assert 'The "Fee". So the Fee.' in output and 'A Fee and "Double Fee".' in output


def test_attachments_that_exclude_each_other_may_share_identifiers() -> None:
    source = front(("a", "Annex A", "a.lgd", "opt"), ("b", "Annex B", "b.lgd", "!opt"), ("c", "Annex C", "c.lgd", "!opt"),
                   extra=QUESTION) + "# One\n\n{{ref: rates}} {when=opt}\n"
    files = {"a.lgd": "## X\n\n## Rates {#rates}\n\n{{ref: rates}} {{ref: i}}\n\n- i {#i}\n",
             "b.lgd": "## Rates {#rates}\n\nsee {{ref: rates}} {{ref: i}}\n\n- i {#i}\n", "c.lgd": "## C\n\nto {{ref: rates}}\n"}
    result = made(source, files, "html")
    refs = [(r.text, r.target) for r in iter_tree_inlines(result.tree) if isinstance(r, CrossRef)]
    assert refs == [("2 (Annex A)", "rates"), ("2", "rates"), ("2(a)", "i"), ("1", "ld:b:rates"), ("1(a)", "ld:b:i"),
                    ("1 (Annex B)", "ld:b:rates")]
    ids = re.findall(r' id="([^"]+)"', result.output)
    assert len(set(ids)) == len(ids) and {"rates", "ld:b:rates", "ld:b:i"} <= set(ids)
    document = parts(made(source, files, "docx").binary)["word/document.xml"].decode()
    names = re.findall(r'w:bookmarkStart w:id="\d+" w:name="([^"]+)"', document)
    assert len({n.lower() for n in names}) == len(names)
    assert set(re.findall(r" REF (\S+) ", document)) <= set(names)


EITHER = front(("a", "Annex A", "a.lgd", "opt"), ("b", "Annex B", "b.lgd", "!opt"), extra=QUESTION) + "# One\n\n"


def test_a_conditional_reference_means_the_unit_that_is_there_with_it() -> None:
    files = {"a.lgd": "## Fees A {#fees}\n", "b.lgd": "## Intro\n\n## Fees B {#fees}\n"}
    source = EITHER + ("{{ref: fees}} always.\n\nUse {{ref: fees}}. {when=!opt}\n\n- if {{ref: fees}} {when=!opt}\n\n"
                       "## Sub {when=!opt}\n\nin {{ref: fees}}\n")
    output = "\n".join(lines(source, files))
    assert "1 (Annex A) always." in output and "Use 2 (Annex B)." in output
    assert "if 2 (Annex B)" in output and "in 2 (Annex B)" in output
    assert "in Fees B (Annex B)" in made(source, files, overrides=NONE).output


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
    body = EITHER + ('- Text. {#fee when=opt}\n- More.\n\nThe "Body Rate" {{def: rate}} {when=opt}\n\n'
                     "{{ref: fee}} {{term: rate}} {when=opt}\n\n{{ref: fee}} {{term: rate}} {when=!opt}\n")
    files = {"a.lgd": "## P\n", "b.lgd": '## Fee {#fee}\n\nThe "Annex Rate" {{def: rate}}\n'}
    result = made(body, files, "html")
    refs = [r.target for r in iter_tree_inlines(result.tree) if isinstance(r, CrossRef)]
    terms = [r.text for r in iter_tree_inlines(result.tree) if isinstance(r, TermRef)]
    assert refs == ["fee", "ld:b:fee"] and terms == ["Body Rate", "Annex Rate"]
    assert re.search(r'<li[^>]* id="fee"', result.output)


CHOICE = """questions:
  c:
    type: choice
    prompt: Which?
    choices: {x: X, y: Y, z: Z}
"""


@pytest.mark.parametrize("fmt", ["html", "docx"])
def test_attachments_that_exclude_each_other_may_share_their_id(fmt: str) -> None:
    source = front(*(("sch", f"T{c}", f"{c}.lgd", f"c:{c}") for c in "xyz"), extra=CHOICE) + "# One\n\n" + "".join(
        f"{{{{attach: sch}}}} {{{{ref: win}}}} {{{{term: foo}}}} {{when=c:{c}}}\n\n" for c in "xyz")
    files = {f"{c}.lgd": f'## Win {{#win}}\n\n"Foo {c}" {{{{def: foo}}}} {{{{term: foo}}}} {{{{attach: sch}}}}\n' for c in "xyz"}
    result = made(source, files, fmt)
    inlines = list(iter_tree_inlines(replace(result.tree, attachments=())))
    names = ["sch", "ld:sch::2", "ld:sch::3"]
    assert [(v.text, v.href) for v in inlines if isinstance(v, Value)] == [
        (f"T{c}", f"#{name}") for c, name in zip("xyz", names, strict=True)]
    wins = ["win", "ld:sch::2:win", "ld:sch::3:win"]
    assert [(r.text, r.target) for r in inlines if isinstance(r, CrossRef)] == [
        (f"1 (T{c})", win) for c, win in zip("xyz", wins, strict=True)]
    assert [(r.text, r.target) for r in inlines if isinstance(r, TermRef)] == [
        (f"Foo {c}", name) for c, name in zip("xyz", ["def:foo", "ld:sch::2:def:foo", "ld:sch::3:def:foo"], strict=True)]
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


def test_a_file_past_the_limit_is_not_given_to_the_validator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("legaldown_render.annexes.MAX_ANNEX_TEXT", 1000)
    result = made(ONE + "# One\n\n{{ref: p}}\n", {"a.lgd": "## P {#p}\n\n" + "x" * 1000})
    assert not found(result, "ref-broken") and "[NOT PROCESSED: ref p]" in result.output


@pytest.mark.parametrize("overrides", [{}, NONE])
def test_a_link_to_an_attachment_reads_as_its_heading(overrides: dict) -> None:
    source = front(("a", "Annex to {{ref: s}}", "a.lgd"), ("b", "Annex *B*", "b.lgd"))
    source += "# S {#s}\n\n{{attach: a}} {{attach: b}}\n"
    files = {"a.lgd": "## X {#x}\n\n{{attach: a}} {{attach: b}}\n", "b.lgd": "## Y {#y}\n\n{{attach: a}} {{attach: b}}\n"}
    tree = made(source, files, overrides=overrides).tree
    titles = [plain_text(attachment.title) for attachment in tree.attachments]
    assert titles == ["Annex to {{ref: s}}", "Annex *B*"]  # text, as every value of the frontmatter (§3.1)
    assert [v.text for v in iter_tree_inlines(tree) if isinstance(v, Value) and v.kind == "attach"] == titles * 3


def test_a_document_that_begins_deeper_keeps_the_conditions_of_its_attachments() -> None:
    source = front(("a", "A", "a.lgd"), ("b", "B", "b.lgd"), extra=QUESTION) + "## Body\n"
    files = {"a.lgd": "## P\n\n### R\n\n#### X {when=opt}\n\n##### Fee {#fee}\n",
             "b.lgd": "## P2\n\n### R2\n\n#### Y {when=!opt}\n\n##### Other\n\n##### Fee {#fee}\n\nsee {{ref: fee}}\n"}
    assert "see 1.1.1.2" in made(source, files).output


def test_a_file_that_is_included_too_is_not_drawn_as_an_attachment() -> None:
    """A file is used once (§12.2), and its place is where the validator has it."""
    result = made(front(("a", "A", "a.lgd")) + "# One\n\n{{ref: x}}\n\n{{include: a.lgd}}\n", {"a.lgd": "## X {#x}\n"})
    drawn = "1. X" in result.output
    assert found(result, "fragment-repeated") and ("[NOT PROCESSED: attachment a.lgd]" in result.output) is not drawn
    assert "[NOT PROCESSED: include a.lgd]" in result.output and ("[NOT PROCESSED: ref x]" in result.output) is not drawn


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
        assert "Secret" not in result.output and found(result, "content-not-rendered")
    except RenderRefused:
        assert answers is not None
    assert not asked


@pytest.mark.parametrize("path", ["sub\\\\x.lgd", "sub\\\\x.legaldown", "C:/x.lgd"])
def test_a_path_that_is_not_relative_is_an_error(path: str) -> None:
    result = render(front(("a", "A", f'"{path}"')) + "# One\n", format="text", resolve=lambda name: "## P\n")
    assert "[NOT PROCESSED: attachment " in result.output and "1. P" not in result.output and not result.ok


@pytest.mark.parametrize("path", ["./a:b.lgd", "x/../a:b.lgd", "././a:b.lgd"])
@pytest.mark.parametrize("answers", [None, {"opt": True, "who": "W"}])
def test_a_path_that_would_begin_as_a_uri_keeps_its_dot(path: str, answers: dict[str, object] | None) -> None:
    """``./a:b.lgd`` is relative, and ``a:b.lgd`` is not (§2.3)."""
    source = front(("a", "A", path), extra=QUESTION) + "# One\n\n{{ref: p}} ![I](./plan:v2.png) {when=opt}\n"
    texts = {"./a:b.lgd": "## P {#p}\n\n![J](j.png) {{text: ?who}}\n\nq {#x} y\n"}
    result = made(source, texts, "html", answers=answers)
    assert 'src="j.png"' in result.output and 'src="./plan:v2.png"' in result.output and "[BROKEN REF: p]" not in result.output
    assert "NOT PROCESSED" not in result.output
    assert {d.file for d in result.diagnostics if d.rule == "anchor-misplaced"} == {"./a:b.lgd"}
    assert found(made(source, {}), "attachment-file-missing")


def test_a_file_whose_name_begins_as_a_uri_is_read_from_disk(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("Windows has no colon in a file name")
    (tmp_path / "a:b.lgd").write_text("## P\n\nheld\n", encoding="utf-8")
    source = front(("a", "A", "./a:b.lgd")) + "# One\n"
    assert "held" in render(source, format="text", resolve=file_loader(tmp_path)).output
    assert found(render(front(("a", "A", "a:b.lgd")) + "# One\n", resolve=file_loader(tmp_path)), "path-not-relative")


def test_a_template_whose_amended_document_is_not_read_is_assembled() -> None:
    amends = "amends:\n  title: Old\n  date: 2020-01-01\n  file: ./old.lgd\n"
    source = front(("a", "A", "a.lgd"), extra=amends + QUESTION) + "# One\n\nx {when=opt}\n\n{{term: gone, label=Gone}} {{text: ?who}}\n"
    result = made(source, {"a.lgd": "## P\n"}, answers={"opt": True, "who": "W"})
    assert result.ok and "[NOT PROCESSED: term gone]" in result.output and "1. P" in result.output
    assert len(found(result, "check-not-performed")) == 1


@pytest.mark.parametrize("path", ["X.LGD", "sub/x.legaldown"])
def test_the_two_extensions_of_a_legaldown_file_in_any_case(path: str) -> None:
    source = front(("a", "A", path), ("b", "B", "x.pdf")) + "# One\n"
    output = render(source, format="text", resolve=lambda name: "## P\n").output
    assert "A\n\n1. P" in output and "B\nx.pdf" in output


def test_a_condition_the_assembler_decides_is_no_error() -> None:
    source = front(("a", "A", "a.lgd"), extra=QUESTION) + "# One\n"
    text = "Para A {when=opt}\n\nPara B {when=!opt}\n\n## P {when=opt}\n\n## Q {when=!opt}\n\n- i {when=opt}\n- j {#j}\n"
    output = made(source, {"a.lgd": text}, answers={"opt": False, "who": "W"}).output
    assert "Para B" in output and "Para A" not in output and "1. Q" in output and "Only if" not in output


def test_a_document_that_attaches_itself_is_refused_by_the_validator() -> None:
    source = front(("a", "A", "main.lgd"), ("b", "B", "./main.lgd"), ("c", "C", "main.pdf")) + "# One\n"
    result = made(source, {"main.lgd": source})
    assert "[NOT PROCESSED: attachment ./main.lgd]" in result.output and "C\nmain.pdf" in result.output
    assert found(result, "fragment-has-frontmatter") and found(result, "fragment-repeated") and not result.ok
    with pytest.raises(RenderRefused):
        made(source, {"main.lgd": source}, strict=True)


@pytest.mark.parametrize("text", ["## P\n" + "x\n\n" * 25_100, "## P\n\n" + "*a **b " * 60 + "x" + "** c*" * 60 + "\n"])
def test_a_strict_render_does_not_go_on_without_an_attachment(text: str) -> None:
    source = ONE + "# One\n\n{{attach: a}}\n"
    assert not made(source, {"a.lgd": text}).ok
    with pytest.raises(RenderRefused):
        made(source, {"a.lgd": text}, strict=True)


@pytest.mark.parametrize("name", ["ld0", "ld1", "LD 1", "a", "A"])
def test_no_heading_shares_the_name_of_what_stands_for_an_attachment(name: str) -> None:
    target = name.lower().replace(" ", "-")
    result = made(front(("a1", "A", "a.lgd"), ("b1", "B", "b.lgd")) + f"# One\n\n{{{{ref: {target}}}}}\n",
                  {"a.lgd": "## P\n", "b.lgd": f"## {name}\n"})
    assert "BROKEN" not in result.output and not found(result, "ref-broken")


def test_a_reference_into_an_attachment_that_is_not_drawn() -> None:
    result = made(front(("a", "A", "a.lgd")) + "# One\n\n{{ref: k}}\n",
                  {"a.lgd": "## P {#k}\n\n" + "*a **b " * 60 + "x" + "** c*" * 60 + "\n"})
    assert "[NOT PROCESSED: ref k]" in result.output and not found(result, "ref-broken")


def test_which_of_many_attachments_of_one_id_is_meant() -> None:
    choices = "".join(f"      v{n}: Choice {n}\n" for n in range(100))
    source = front(*(("a", f"A{n}", "x.pdf", f"c:v{n}") for n in range(100)),
                   extra=f"questions:\n  c:\n    type: choice\n    prompt: C\n    choices:\n{choices}")
    result = render(source + "# One {when=c:v99}\n\n" + "{{attach: a}}\n\n" * 500, format="text")
    assert result.output.count("A99") == 501


def test_a_heading_with_the_id_of_its_attachment_keeps_it() -> None:
    result = made(front(("pricing", "Prices", "p.lgd")) + "# One\n\n{{ref: pricing}}\n",
                  {"p.lgd": "## Rates {#pricing}\n\n{{ref: pricing}}\n"})
    assert "BROKEN" not in result.output and not found(result, "ref-broken")


@pytest.mark.parametrize("files", [{"a.lgd": "## P\n"}, {"a.lgd": "## P\n\n{{include: b.lgd}}\n", "b.lgd": "## P\n"}])
def test_a_reference_only_an_include_would_hold_is_an_error(files: dict[str, str]) -> None:
    more = [("b", "B", "b.lgd")] if len(files) > 1 else []
    body = "# One\n\n{{ref: p-2}} {{ref: p-3}}\n" + ("" if more else "\n{{include: a.lgd}}\n")
    result = made(front(("a", "A", "a.lgd"), *more) + body, files)
    for name in re.findall(r"\[BROKEN REF: ([^]]+)\]", result.output):
        assert [d.level for d in found(result, "ref-broken") if f"'{name}'" in d.message] == ["error"], name
    assert "[BROKEN REF: p-3]" in result.output


def test_an_attachment_nested_too_deeply_stops_only_itself() -> None:
    deep = "## P {#p}\n\n" + "*a **b " * 60 + "x" + "** c*" * 60 + "\n"
    with pytest.raises(DocumentError):
        render("# B\n\n" + deep.split("\n\n")[1])
    result = made(TWO + "# One\n\n{{ref: q}}\n", {"a.lgd": deep, "b.lgd": "## Q {#q}\n"})
    assert "[NOT PROCESSED: attachment a.lgd]" in result.output and "1 (Annex B)" in result.output
    finding, = found(result, "render-attachment-limit")
    assert "levels deep" in finding.message and finding.file == "main.lgd" and finding.line


def test_a_template_with_too_much_attachment_text_is_refused_as_such(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("legaldown_render.annexes.MAX_ANNEX_TEXT", 30)
    source = front(("a", "Annex A", "a.lgd", "opt"), extra=QUESTION) + "# One\n"
    with pytest.raises(RenderRefused, match="Assembly refused") as refused:
        made(source, {"a.lgd": "## P\n\n" + "x" * 40}, answers={"opt": True, "who": "x"})
    first = refused.value.diagnostics[0]
    assert first.rule == "render-attachment-limit" and "30 characters" in first.message and first.line
    assert not [d for d in refused.value.diagnostics if d.rule == "attachment-file-missing"]


def test_alternative_headings_of_an_attachment_file_share_a_number() -> None:
    files = {"a.lgd": "## P {#p when=opt}\n\n## Q {#p when=!opt}\n\n## R\n"}
    output = made(front(("a", "A", "a.lgd"), extra=QUESTION) + "# One\n", files).output
    assert "1. P" in output and "1. Q" in output and "2. R" in output


def test_a_file_the_validator_would_leave_out_is_not_drawn() -> None:
    """It checks references across a limited number of blocks, and would report those into the rest as broken."""
    source = front(("a", "A", "a.lgd"), ("b", "B", "b.lgd")) + "# One\n\n{{ref: p}} {{ref: q}}\n"
    result = made(source, {"a.lgd": "## P {#p}\n" + "x\n\n" * 25_100, "b.lgd": "## Q {#q}\n"})
    assert "[NOT PROCESSED: attachment a.lgd]" in result.output and "[NOT PROCESSED: ref p] 1 (B)" in result.output
    assert not found(result, "ref-broken") and "50000 lines" in found(result, "render-attachment-limit")[0].message


def test_an_untrusted_style_names_the_part_of_a_reference_once() -> None:
    twice = {"references.scoped": "{scope}{scope} {reference}"}
    assert "Annex AAnnex A 1" in made(ONE + "# One\n\n{{ref: p}}\n", {"a.lgd": "## P {#p}\n"}, overrides=twice).output
    with pytest.raises(StyleError, match="may use {scope} once"):
        made(ONE + "# One\n", {}, overrides=twice, untrusted=True, document_root=".")


@pytest.mark.parametrize("body", ["", "# One\n\n"])
def test_an_anchor_in_the_opening_of_an_annex(body: str) -> None:
    """An attachment has no preamble (§12.4): what is before its first heading may carry anchors, whatever is in the body."""
    files = {"a.lgd": "opening {#start}\n\n- item {#item}\n- other\n\n## P\n"}
    result = made(ONE + body + "{{ref: start}} {{ref: item}}\n", files, overrides={"paragraphs.numbered": True})
    assert "{#start}" not in result.output and "(a) (Annex A)" in result.output
    assert result.output.count("BROKEN REF") == len(found(result, "ref-not-enumerated"))


# -- One namespace ---------------------------------------------------------------------


def test_identifiers_are_one_set_over_the_files_as_the_validator_has_them() -> None:
    """A heading gets no automatic identifier that is also that of another place, in any file (§5.5). The validator says so
    per heading; the renderer's identifiers are compared with what it says."""
    files = {"a.lgd": "## Term\n\n## Fees\n\n## Annex A\n", "b.lgd": "## Term\n\n## Other {#fees}\n\n- x {#scope}\n- y\n"}
    result = made(TWO + "# Term\n\n# Scope\n", files)
    anchors = [[s.identifier for s in part.sections] for part in (result.tree, *result.tree.attachments)]
    assert anchors == [["", ""], ["", "", "annex-a"], ["", "fees"]]
    assert [(d.file, d.line) for d in found(result, "anchor-autogen-collision")] == [
        ("main.lgd", 12), ("main.lgd", 14), ("a.lgd", 1), ("a.lgd", 3), ("b.lgd", 1)]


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
    assert 'src="docs%20a/img/x.png"' in page and 'href="https://example.com/"' in page
    assert "y.html" not in page and ">B</span>" in page and 'href="b.pdf"' not in page  # links lead to the web only (§8.7)


def test_the_document_root_bounds_the_paths_of_an_annex() -> None:
    source = front(("a", "A", "s/a.lgd")) + "# One\n"
    for path, outside in (("../x.png", False), ("../../x.png", True)):
        result = made(source, {"s/a.lgd": f"## P\n\n![x]({path})\n"}, document_root=".")
        assert [(d.file, d.line) for d in found(result, "path-outside-root")] == [("s/a.lgd", 3)] * outside


# -- Templates ------------------------------------------------------------------------------


TEMPLATE = front(("a", "Annex A", "a.lgd", "opt"), ("b", "Annex B", "b.lgd", "!opt"),
                 extra=QUESTION) + "# One\n\nSee {{ref: p}}. {when=opt}\n\nSee {{ref: r}}. {when=!opt}\n"
PARTS = {"a.lgd": "## P {#p}\n\nFor {{placeholder: who}}.\n\n## Yes {when=opt}\n\n## No {when=!opt}\n", "b.lgd": "## R {#r}\n"}


def test_a_template_is_assembled_with_its_annexes() -> None:
    kept = made(TEMPLATE, PARTS, answers={"opt": True, "who": "Dan"}).output
    assert "See 1 (Annex A)." in kept and "For Dan." in kept and "2. Yes" in kept
    assert "No" not in kept and "Annex B" not in kept
    dropped = made(TEMPLATE, PARTS, answers={"opt": False, "who": "Dan"}).output
    assert "See 1 (Annex B)." in dropped and "1. R" in dropped and "Annex A" not in dropped


def test_a_template_with_annexes_needs_the_reader() -> None:
    with pytest.raises(RenderRefused):
        render(TEMPLATE, answers={"opt": True, "who": "Dan"})


def test_an_unanswered_template_shows_the_condition_of_an_annex_and_its_blanks() -> None:
    output = made(TEMPLATE, PARTS).output
    assert "Annex A\n[Only if: opt]" in output and "For [_____]." in output


# -- The style ---------------------------------------------------------------------------------


@pytest.mark.parametrize("overrides", [{"attachments.numbering": "restart"}, {"references.scoped": "{scope}"},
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
    ("annexes.contents.txt", "text", {"overrides": {"contents.enabled": True, "contents.depth": 5}}),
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


@pytest.mark.parametrize("variant", VARIANTS)
@pytest.mark.parametrize("name", WORD)
def test_word_counts_as_the_renderer_does(name: str, variant: str) -> None:
    source, read = WORD[name]
    result = render(source, format="text", resolve=read, **VARIANTS[variant])
    assert_planned_as_resolved(result, *plan_docx(result.tree))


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
    before, title, _ = document.partition(" (Annex A)</w:t>")
    assert title and re.search(r"REF ld_p \\.{0,600}$", before, re.S)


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
            docx, text = (render(source, format=fmt, resolve=read, **settings) for fmt in ("docx", "text"))
            rules = frozenset(d.rule for d in docx.diagnostics)
            cases[f"c{len(cases)}"] = Shown(name, style, text.tree, text.output, rules, docx.binary)
    options = {"overrides": {"contents.enabled": True, "contents.attachments": False}}
    docx, text = (render(BODY, format=fmt, resolve=FILES.get, **options) for fmt in ("docx", "text"))
    rules = frozenset(d.rule for d in docx.diagnostics)
    cases[f"c{len(cases)}"] = Shown("articles only", "default", text.tree, text.output, rules, docx.binary)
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
    assert "[NOT PROCESSED: attachment schedules/pricing.lgd]" in plain.stdout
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
    assert len(found(result, "fragment-repeated")) == 1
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
    assert "1 (Fees)" in made(source, {"a.lgd": "## Fees\n"}).output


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


def test_a_file_that_is_attached_and_included_leaves_the_numbers_of_the_body() -> None:
    """The validator's index holds its sections among the body's."""
    source = ("---\ntitle: T\nattachments:\n  - id: x\n    title: X\n    file: x.lgd\n---\n\n# One\n\n{{include: x.lgd}}\n\n"
              "# Two {#two}\n\n{{ref: two}} {{ref: three}} {{ref: s}} {{attach: x}}\n\n# Three {#three}\n\na\n")
    result = render(source, format="text", resolve={"x.lgd": "## S {#s}\n\na\n\n## S5 {#s5}\n\nb\n"}.get)
    assert [(s.label, s.identifier) for s in result.tree.sections] == [("1.", "one"), ("2.", "two"), ("3.", "three")]
    assert "2 3 [NOT PROCESSED: ref s] X" in result.output


@pytest.mark.parametrize("include", ["", "{{include: x.lgd}}\n\n"])
def test_a_file_that_two_attachments_of_one_line_name_is_the_first_ones(include: str) -> None:
    source = ("---\ntitle: T\nattachments: [{id: a, title: AA, file: x.lgd}, {id: b, title: BB, file: x.lgd}]\n---\n\n# One\n\n"
              + include + "{{attach: a}} {{attach: b}} {{ref: h}}\n")
    output = render(source, format="text", resolve={"x.lgd": "## H {#h}\n\nheld\n"}.get).output
    assert output.count("held") == (0 if include else 1)
    assert output.count("[NOT PROCESSED: attachment x.lgd]") == (2 if include else 1)
    assert ("1 (AA)" in output) is not bool(include)


@pytest.mark.parametrize("title", ["", ", title: '  '"])
def test_a_reference_into_an_attachment_without_a_title_shows_its_id(title: str) -> None:
    source = f"---\ntitle: T\nattachments: [{{id: annex-a, file: x.lgd{title}}}]\n---\n\n# One\n\n{{{{ref: h}}}}\n"
    output = render(source, format="text", resolve={"x.lgd": "## H {#h}\n\nheld\n"}.get).output
    assert "1 (annex-a)" in output and "\nannex-a\n" in output  # the heading too


def test_an_identifier_that_the_validator_only_suggests_is_not_reported() -> None:
    source = ("---\ntitle: T\nattachments: [{id: x, title: X, file: x.lgd}]\n---\n\n# One\n\n{{include: x.lgd}}\n\n"
              "{{ref: heading-abc}} {{ref: hedding-abc}} {{attach: x}}\n")
    result = render(source, format="text", resolve={"x.lgd": "## H {#heading-abc}\n\na\n"}.get)
    assert "[NOT PROCESSED: ref heading-abc] [BROKEN REF: hedding-abc]" in result.output


def test_a_marker_directly_after_a_definition_before_the_first_heading_of_an_attachment() -> None:
    source = "---\ntitle: T\nattachments: [{id: x, title: X, file: x.lgd}]\n---\n\n# One\n\n{{ref: fx}} {{attach: x}} {{term: fee}}\n"
    result = render(source, format="text", resolve={"x.lgd": '"Fee" {{def: fee}} {#fx}\n'}.get, overrides={"paragraphs.numbered": True})
    assert "1 (X)" in result.output and "{#fx}" not in result.output and result.ok


@pytest.mark.parametrize("answers", [None, {"q": True}])
def test_what_the_reader_raises_is_not_taken_for_a_fault_of_the_document(answers: dict[str, bool] | None) -> None:
    def broken(path: str) -> str:
        raise ValueError("store id malformed")

    source = ("---\ntitle: T\nquestions:\n  q:\n    type: boolean\nattachments: [{id: x, title: X, file: x.lgd}]\n---\n\n"
              "# One {when=q}\n\n{{attach: x}}\n")
    with pytest.raises(ValueError, match="store id malformed") as raised:
        render(source, resolve=broken, answers=answers)
    assert not isinstance(raised.value, DocumentError)
