"""Render the LegalDown specification's examples and fixtures corpus.

Needs a checkout of the specification: set $LEGALDOWN_SPEC_DIR, or check it
out next to this repository as ../LegalDown. Skipped otherwise.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from conftest import spec_root
from legaldown import file_loader, load_answers

from legaldown_render import DocumentError, RenderRefused, render, render_file

pytestmark = pytest.mark.conformance

SPEC = spec_root()
if SPEC is None:
    pytest.skip("LegalDown specification checkout not found", allow_module_level=True)

EXAMPLES = sorted((SPEC / "examples").rglob("*.lgd"))
FIXTURES = sorted((SPEC / "fixtures").rglob("*.lgd"))

#: The failure marker a fixture for each rule must render (§13.5): with the value after it, or closed where there is none.
MARKERS = {
    "ref-broken": "[BROKEN REF",
    "ref-targets-attachment": "[BROKEN REF",
    "ref-not-enumerated": "[BROKEN REF",
    "attach-undeclared": "[UNKNOWN ATTACHMENT",
    "term-undefined": "[UNDEFINED",
    "date-invalid": "[INVALID DATE",
    "money-invalid-amount": "[INVALID AMOUNT",
    "money-missing-currency": "[INVALID AMOUNT",
    "duration-invalid-value": "[INVALID DURATION",
    "duration-invalid-unit": "[INVALID DURATION",
    "party-unknown": "[UNKNOWN PARTY",
    "text-invalid": "[INVALID TEXT",
    "placeholder-id-malformed": "[INVALID PLACEHOLDER",
    "placeholder-type-invalid": "[INVALID PLACEHOLDER",
    "placeholder-type-inconsistent": "[INVALID PLACEHOLDER",  # (where the types differ, as in the basic case)
    "placeholder-unknown-currency": "[INVALID PLACEHOLDER",
    "choose-invalid": "[INVALID CHOICE",  # (in the text: in frontmatter it is text)
    "directive-unknown": "[UNKNOWN DIRECTIVE",
    "directive-malformed": "[INVALID DIRECTIVE",
    "heading-not-plain": "[INVALID DIRECTIVE",
    "label-invalid": "[INVALID DIRECTIVE",
}


def _name(path: Path) -> str:
    return str(path.relative_to(SPEC))


@pytest.mark.parametrize("path", EXAMPLES + FIXTURES, ids=_name)
def test_renders_without_crashing(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    try:
        html = render(source).output
        render(source, format="text")
        assert render(source, format="docx").binary is not None
    except DocumentError:
        assert "frontmatter-invalid-yaml" in str(path) or "frontmatter" in str(path)
        return
    ids = set(re.findall(r' id="([^"]+)"', html))
    for target in re.findall(r'href="#([^"]+)"', html):
        assert target in ids, f"link to missing anchor #{target}"


def _entries(folder: Path) -> list[Path]:
    """The documents a fixture folder's expectations name: ``<case>.lgd``
    beside ``<case>.expected.json``, or the ``entry`` of a multi-file case."""
    entries = [case for case in folder.glob("*.lgd") if case.with_suffix(".expected.json").exists()]
    multi = folder / "expected.json"
    if multi.exists():
        entries.append(folder / json.loads(multi.read_text(encoding="utf-8")).get("entry", "main.lgd"))
    return sorted(entries)


@pytest.mark.parametrize("rule", sorted(MARKERS))
def test_invalid_fixtures_render_their_markers(rule: str) -> None:
    cases = _entries(SPEC / "fixtures" / "invalid" / rule)
    assert cases, f"no fixture for {rule}"
    if rule in ("placeholder-type-inconsistent", "choose-invalid"):
        cases = [case for case in cases if case.stem in ("basic", "refused-character")]
    for case in cases:
        output = render(case.read_text(encoding="utf-8"), format="text").output
        if (rule, case.stem) == ("term-undefined", "amendment"):
            assert "[NOT PROCESSED: term " in output  # the amended agreement is not read, and may define it (§17.2)
            continue
        assert re.search(re.escape(MARKERS[rule]) + r"(: |\])", output), f"{case.name} does not render {MARKERS[rule]!r}"


def test_a_currency_that_is_not_known_is_printed() -> None:
    """A Warning, and the amount as it is written (§10.3)."""
    result = render_file(SPEC / "fixtures" / "invalid" / "money-unknown-currency" / "basic.lgd", format="text")
    assert "500\xa0XYZ" in result.output and result.ok


#: The file-reference rules (§2.3, §16.2): the renderer reports them itself, since the validator does not.
FILE_REFERENCE_RULES = ("path-not-relative", "path-outside-root")


@pytest.mark.parametrize("rule", FILE_REFERENCE_RULES)
def test_file_reference_fixtures_report_their_rule_at_its_line(rule: str) -> None:
    """A case may ask for a configuration (``requires_config``). The document
    root is the one setting this renderer can make; a case that needs more is
    skipped."""
    cases = _entries(SPEC / "fixtures" / "invalid" / rule)
    assert cases, f"no fixture for {rule}"
    for case in cases:
        expected = json.loads(case.with_suffix(".expected.json").read_text(encoding="utf-8"))
        config = expected.get("requires_config", {})
        if set(config) - {"document_root"}:
            pytest.skip(f"{case.name} needs {sorted(config)}")
        settings = {"document_root": case.parent / config["document_root"]} if "document_root" in config else {}
        result = render_file(case, **settings)
        found = {(d.rule, d.line) for d in result.diagnostics}
        for diagnostic in expected["diagnostics"]:
            assert (diagnostic["rule"], diagnostic["line"]) in found, f"{case.name}: {sorted(found)}"
        assert not result.ok


def test_the_outside_root_fixture_is_valid_without_a_root() -> None:
    """§2.3: no default root, so the containment check does not run."""
    for case in _entries(SPEC / "fixtures" / "invalid" / "path-outside-root"):
        result = render_file(case)
        assert "path-outside-root" not in {d.rule for d in result.diagnostics}
        assert not [d for d in result.diagnostics if d.rule.startswith("path-")], case.name


def test_raw_html_fixture_emits_no_html() -> None:
    for case in _entries(SPEC / "fixtures" / "invalid" / "raw-html"):
        result = render(case.read_text(encoding="utf-8"), standalone=False)
        body = re.sub(r"<(/?)(article|header|h\d|p|span|section|div|dl|dt|dd|a|dfn|mark|em|strong|code|pre|ol|ul|li|table|thead|tbody|tr|th|td|blockquote|aside|hr|br)\b[^>]*>", "", result.output)
        assert "<" not in body, case.name
        assert "raw-html" in {d.rule for d in result.diagnostics}


ASSEMBLY = sorted(path for path in (SPEC / "fixtures" / "assembly").iterdir() if path.is_dir()) \
    if (SPEC / "fixtures" / "assembly").is_dir() else []


@pytest.mark.parametrize("case", ASSEMBLY, ids=lambda case: case.name)
def test_rendering_with_answers_renders_the_assembled_document(case: Path) -> None:
    """A template rendered with answers is its assembled document rendered (§T8). A template that needs files the renderer
    does not process (includes, §17.1) is refused."""
    template = (case / "template.lgd").read_text(encoding="utf-8")
    answers = load_answers(case / "answers.yaml")
    if (case / "expected").is_dir():
        with pytest.raises(RenderRefused):
            render(template, answers=answers, resolve=file_loader(case))
        return
    expected = (case / "expected.lgd").read_text(encoding="utf-8")
    for output_format in ("text", "html"):
        assert render(template, answers=answers, format=output_format).output == \
            render(expected, format=output_format).output
