"""Rendering behaviour, asserted mostly on plain-text output (the resolution
oracle) and on HTML where markup is the point."""
from __future__ import annotations

import re

import pytest
from conftest import DOCUMENTS

from legaldown_render import DocumentError, RenderOptions, RenderRefused, render
from legaldown_render.style import StyleError
from legaldown_render.tree import Paragraph

FRONT = """---
title: T
parties:
  - id: acme
    side: Provider
    type: legal_entity
    legal_name: Acme Corporation
  - id: beta
    side: Clients
    type: legal_entity
    legal_name: Beta Inc.
---
"""


def text(body: str, **settings: object) -> str:
    return render(FRONT + body, format="text", **settings).output


def html(body: str, **settings: object) -> str:
    return render(FRONT + body, format="html", **settings).output


def features(**settings: object) -> str:
    return render((DOCUMENTS / "features.lgd").read_text(encoding="utf-8"), **settings).output


# -- numbering and designations (§13.1–§13.3) --------------------------------

NUMBERED = """
# Scope {#scope}

## Termination {#termination}

The Provider may terminate if:

- payment is late {#late}
- the Client breaches {#breach}

See {{ref: termination}}, {{ref: late}}, and {{ref: breach}}.
"""


@pytest.mark.parametrize(("scheme", "heading", "refs"), [
    ("decimal", "1.1 Termination", "See 1.1, 1.1(a), and 1.1(b)."),
    ("legal-outline", "A. Termination", "See I.A, I.A(a), and I.A(b)."),
    ("mixed", "(a) Termination", "See 1(a), 1(a)(i), and 1(a)(ii)."),
    ("none", "Termination", "See Termination, Termination (a), and Termination (b)."),
])
def test_numbering_schemes(scheme: str, heading: str, refs: str) -> None:
    output = text(NUMBERED, overrides={"numbering.scheme": scheme})
    assert heading in output.splitlines()
    assert refs in output


def test_ordered_lists_are_renumbered() -> None:
    output = text("# A\n\n7. first\n7. second\n")
    assert "1. first\n2. second" in output


def test_a_list_a_reference_needs_is_enumerated_even_where_the_style_turns_it_off() -> None:
    # §13.2: a list that holds the target of a reference, directly or in a nested list, needs its designation.
    body = NUMBERED + "\n- plain\n  - too\n\nNext.\n\n- outer\n  - inner {#inner}\n\nSee {{ref: inner}}.\n"
    result = render(FRONT + body, format="text", overrides={"enumeration.enabled": False})
    assert "See 1.1, 1.1(a), and 1.1(b)." in result.output
    assert "(a) payment is late" in result.output
    assert "- plain\n  - too" in result.output
    assert "(a) outer\n    (i) inner" in result.output and "See 1.1(a)(i)." in result.output
    assert "ref-not-enumerated" not in {d.rule for d in result.diagnostics}


def test_a_reference_to_a_paragraph_without_a_number_is_an_error() -> None:
    result = render(FRONT + "# A\n\nText. {#p}\n\nSee {{ref: p}}.\n", format="text")
    assert "See [BROKEN REF: p]." in result.output
    assert [(d.level, d.line) for d in result.diagnostics if d.rule == "ref-not-enumerated"] == [("error", 17)]


def test_paragraph_numbering_and_references() -> None:
    body = "# Fees {#fees}\n\nFirst.\n\nSecond. {#fees-second}\n\nSee {{ref: fees-second}}.\n"
    output = text(body, overrides={"paragraphs.numbered": True})
    assert "1.1 First." in output
    assert "1.2 Second." in output
    assert "1.3 See 1.2." in output


def test_custom_level_labels() -> None:
    output = text("# Fees\n\n## Late\n", overrides={
        "numbering.levels": [{"counter": "upper-roman", "label": "Article {n}", "ref": "{n}"}]})
    assert "Article I Fees" in output
    assert "I.1 Late" in output


# -- inline directives (§13.3–§13.5) --------------------------------------------


def test_labels_never_hide_failure_markers() -> None:
    output = text("# A\n\n{{party: nobody, label=Someone}} and {{term: nothing, label=Thing}}.\n")
    assert "[UNKNOWN PARTY: nobody] and [UNDEFINED: nothing]." in output


def test_party_display() -> None:
    output = text("# A\n\n{{party: acme}}, {{party: beta}}, {{party: acme, label=the Provider}}.\n")
    assert "Acme Corporation, Beta Inc., the Provider." in output


def test_defined_terms_keep_their_quotation_marks_where_they_are_defined() -> None:
    body = '# D\n\n"Services" {{def: services}} means work. The {{term: services}} are paid.\n'
    result = render(FRONT + body)
    assert '"<dfn class="ld-defined ld-style-bold" id="def:services">Services</dfn>" means work' in result.output
    assert '<a class="ld-term ld-style-plain" href="#def:services">Services</a>' in result.output
    bare = render(FRONT + body, overrides={"definitions.quotation_marks": False}).output
    assert '<p class="ld-p"><dfn class="ld-defined ld-style-bold" id="def:services">Services</dfn> means work' in bare


def test_directives_in_code_stay_literal() -> None:
    output = text("# A\n\nUse `{{ref: a}}` here.\n\n```\n{{term: x}}\n```\n")
    assert "Use {{ref: a}} here." in output
    assert "    {{term: x}}" in output


def test_every_failure_marker_in_the_features_document() -> None:
    output = features(format="text")
    for marker in ("[NOT PROCESSED: ref nowhere]", "[NOT PROCESSED: term nothing]", "[INVALID DATE: 2026-13-45]",
                   "[INVALID AMOUNT: 100]", "[UNKNOWN PARTY: nobody]", "[UNKNOWN PARTY: Bad_Name]",
                   "[INVALID DURATION: -1 days]", "[INVALID DURATION: 3 fortnights]", "[INVALID TEXT]",
                   "[UNKNOWN DIRECTIVE: field]", "[UNKNOWN DIRECTIVE: trem]", "[UNKNOWN ATTACHMENT: schedule-z]",
                   "[INVALID PLACEHOLDER: fee]", "[INVALID DIRECTIVE: money]", "[NOT PROCESSED: include includes/extra.lgd]",
                   "[NOT PROCESSED: attachment attachments/service-description.lgd]",
                   "[NOT PROCESSED: image images/unnamed.png]"):
        assert marker in output


def test_what_a_file_that_is_not_read_may_declare_is_not_called_broken() -> None:
    # §17.2: without the include the same references are broken.
    body = "# A\n\nSee {{ref: nowhere}} and {{term: nothing}}.\n"
    assert "See [BROKEN REF: nowhere] and [UNDEFINED: nothing]." in text(body)
    result = render(FRONT + body + "\n{{include: x.lgd}}\n", format="text")
    assert "See [NOT PROCESSED: ref nowhere] and [NOT PROCESSED: term nothing]." in result.output
    found = [d for d in result.diagnostics if d.rule == "content-not-rendered"]
    assert len(found) == 3 and {d.level for d in found} == {"warning"}
    assert result.ok


def test_an_unknown_currency_is_printed_after_the_amount() -> None:
    assert "1,000\xa0XYZ" in text("# A\n\n{{money: 1000 XYZ}}\n")


def test_text_directive_prints_its_value_literally() -> None:
    assert "DE 1,2 *x*." in text('# A\n\n{{text: "DE 1,2 *x*"}}.\n')


def test_frontmatter_placeholders_render_as_blanks() -> None:
    output = render((DOCUMENTS / "template.lgd").read_text(encoding="utf-8"), format="text").output
    assert output.startswith("Consulting Agreement with [_____]")


# -- template view (§T8) ------------------------------------------------------


def test_template_view() -> None:
    output = render((DOCUMENTS / "template.lgd").read_text(encoding="utf-8"), format="text").output
    assert "[Only if: non-solicit]" in output
    assert output.count("3. Dispute Resolution") == 2  # alternatives share a number
    assert "[a competent court / a competent court or an emergency arbitrator]" in output
    assert "> [Drafting note]" in output
    assert "(b) [Only if: !non-solicit] nothing in Section 3 limits this item" in output


def test_template_labels_follow_the_document_language() -> None:
    source = (DOCUMENTS / "template.lgd").read_text(encoding="utf-8").replace("language: en", "language: cs")
    output = render(source, format="text").output
    assert "[Pouze pokud: non-solicit]" in output
    assert "> [Poznámka pro zpracovatele]" in output


@pytest.mark.parametrize(("language", "condition", "note"), [
    ("de", "[Nur wenn: non-solicit]", "[Bearbeitungshinweis]"),
    ("fr", "[Uniquement si\u00a0: non-solicit]", "[Note de rédaction]"),
    ("pl", "[Tylko jeżeli: non-solicit]", "[Uwaga redakcyjna]"),
    ("sk", "[Iba ak: non-solicit]", "[Poznámka pre spracovateľa]"),
])
def test_built_in_labels_for_more_languages(language: str, condition: str, note: str) -> None:
    source = (DOCUMENTS / "template.lgd").read_text(encoding="utf-8").replace("language: en", f"language: {language}")
    output = render(source, format="text").output
    assert condition in output
    assert note in output


def test_every_built_in_language_sets_every_label() -> None:
    from dataclasses import fields

    from legaldown_render.style.labels import BUILTIN_LABELS
    # The labels of one shape of condition are a style's own: no language sets them (labels.condition does).
    optional = {"condition_true", "condition_false", "condition_is", "condition_is_not"}
    for language, labels in BUILTIN_LABELS.items():
        for item in fields(labels):
            if item.name in optional:
                assert getattr(labels, item.name) is None, f"{language}: {item.name} is set"
                continue
            assert getattr(labels, item.name), f"{language}: {item.name} is not set"
        assert "{condition}" in labels.condition, language


# -- HTML safety and structure ---------------------------------------------------


def test_raw_html_is_printed_as_text() -> None:
    result = render(FRONT + '# A\n\n<script>alert(1)</script>\n\nText <b onclick="x">bold</b>.\n')
    assert "<script>alert" not in result.output and "<b " not in result.output
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in result.output
    assert '&lt;b onclick="x"&gt;bold&lt;/b&gt;' in result.output
    assert "raw-html" in {d.rule for d in result.diagnostics}


def test_text_is_escaped() -> None:
    output = render(FRONT + "# A & B\n\nFees < 5 & more, \\<b\\> shown as text.\n").output
    assert "A &amp; B" in output
    assert "Fees &lt; 5 &amp; more, &lt;b&gt; shown as text." in output


def test_unsafe_links_are_not_links() -> None:
    output = features()
    assert 'href="https://example.com"' in output
    assert "javascript:" not in re.findall(r'href="([^"]*)"', output)


def test_every_internal_link_has_a_target() -> None:
    for name in ("features", "template"):
        output = render((DOCUMENTS / f"{name}.lgd").read_text(encoding="utf-8")).output
        ids = re.findall(r' id="([^"]+)"', output)
        assert len(ids) == len(set(ids)), "duplicate ids"
        for target in re.findall(r'href="#([^"]+)"', output):
            assert target in ids, target


def test_links_never_nest() -> None:
    output = render(FRONT + "# A {#a}\n\n[see {{ref: a}}](https://example.com)\n").output
    assert '<a href="https://example.com">see <span class="ld-ref">1</span></a>' in output


def test_directives_in_alt_text_are_resolved() -> None:
    output = render(FRONT + "# A {#a}\n\n![Figure for {{ref: a}}](figure.png)\n").output
    assert '<img src="figure.png" alt="Figure for 1">' in output


def test_none_scheme_designates_by_heading_text() -> None:
    output = text("# Payment &amp; Costs {#pay}\n\n- one {#i}\n\nSee {{ref: pay}} and {{ref: i}}.\n",
                  overrides={"numbering.scheme": "none"})
    assert "See Payment & Costs and Payment & Costs (a)." in output


def test_a_directive_or_emphasis_in_a_heading_has_no_effect() -> None:
    # §4.1, §11.4: a heading is plain text.
    output = text("# Payment to {{party: acme}}\n")
    assert "1. Payment to [INVALID DIRECTIVE: party]" in output


def test_fragment_output() -> None:
    output = render(FRONT + "# A\n", standalone=False).output
    assert output.startswith('<article class="ld-document">')
    assert "<style>" not in output


def test_output_is_deterministic() -> None:
    assert features() == features()


# -- options, errors ---------------------------------------------------------------


def test_strict_refuses_documents_with_errors() -> None:
    with pytest.raises(RenderRefused) as caught:
        render(FRONT + "# A\n\n{{ref: nowhere}}\n", strict=True)
    assert "ref-broken" in {d.rule for d in caught.value.diagnostics}
    render(FRONT + "# A\n\nFine.\n", strict=True)


def test_contents_lists_sections_to_their_depth_then_attachments() -> None:
    body = "# One {#one}\n\nText.\n\n## Sub {#sub}\n\n### Deep\n\n# Two with **bold**\n"
    assert "Contents" not in text(body)
    output = text(body, overrides={"contents.enabled": True})
    assert "Contents\n1. One\n    1.1 Sub\n2. Two with bold\n\n" in output
    output = text(body, overrides={"contents.enabled": True, "contents.depth": 3})
    assert "        1.1.1 Deep" in output


def test_contents_in_html_links_each_entry_without_repeating_anchors() -> None:
    body = "# One {#one}\n\n\"Services\" {{def: services}} means work.\n\n# Uses\n"
    html = render(FRONT + body, standalone=False, overrides={"contents.enabled": True}).output
    nav = html[html.index("<nav"):html.index("</nav>")]
    assert '<a href="#one"><span class="ld-number">1.</span> <span class="ld-contents-text">One</span></a>' in nav
    assert "<dfn" not in nav and nav.count("<a ") == 2
    assert 'id="' not in nav


def test_contents_label_follows_the_language_and_marks_conditions() -> None:
    output = render((DOCUMENTS / "template.lgd").read_text(encoding="utf-8"), format="text",
                    overrides={"contents.enabled": True}).output
    contents = output[output.index("Contents\n"):].split("\n\n", 1)[0]
    assert "2. Non-Solicitation [Only if: non-solicit]" in contents
    assert text("# A\n", overrides={"contents.enabled": True, "labels.contents": "Obsah"}).count("Obsah") == 1


def test_contents_follow_the_numbering_depth_not_the_heading_level() -> None:
    body = "# A\n\n### B\n\n## C\n"
    assert "Contents\n1. A\n    1.2 C\n\n" in text(body, overrides={"contents.enabled": True})
    assert "Contents\n1. A\n        1.1.1 B\n    1.2 C\n\n" in text(
        body, overrides={"contents.enabled": True, "contents.depth": 3})


@pytest.mark.parametrize("body", [
    "# A\n\n### B\n\n## C\n\n### D\n",
    "## A\n\n### B\n\n## C\n",
    "# A\n\n###### B\n\n# C\n",
])
def test_section_numbers_are_the_validators(body: str) -> None:
    from legaldown import parse, validate
    result = render(FRONT + body, format="text")
    expected = [entry.number for entry in validate(parse(FRONT + body)).index.sections]
    assert [section.designation for section in result.tree.sections] == expected


def test_contents_group_attachments_under_their_heading() -> None:
    output = render((DOCUMENTS / "features.lgd").read_text(encoding="utf-8"), format="text",
                    overrides={"contents.enabled": True}).output
    contents = output[output.index("Contents\n"):].split("\n\n", 1)[0]
    assert contents.endswith("\nAttachments\n    Schedule A: Service Description\n    Exhibit 1: Price List")


def test_contents_heading_reads_as_in_the_body() -> None:
    body = "# See {{ref: nowhere}}\n"
    html = render(FRONT + body, standalone=False, overrides={"contents.enabled": True}).output
    nav = html[html.index("<nav"):html.index("</nav>")]
    assert 'class="ld-failure"' in nav


def test_an_empty_contents_label_leaves_out_the_heading() -> None:
    settings = {"contents.enabled": True, "labels.contents": ""}
    html = render(FRONT + "# A\n", standalone=False, overrides=settings).output
    assert '<nav class="ld-contents">\n<ol' in html
    output = text("# A\n", overrides=settings)
    assert "\n\n\n" not in output and output.count("1. A") == 2


def test_contents_css_only_when_enabled() -> None:
    assert ".ld-contents" not in render(FRONT + "# A\n").output
    assert ".ld-contents-list" in render(FRONT + "# A\n", overrides={"contents.enabled": True}).output


@pytest.mark.parametrize("depth", [True, 2.0, 0, 6])
def test_contents_depth_must_be_a_level(depth: object) -> None:
    with pytest.raises(StyleError, match="contents.depth"):
        render(FRONT + "# A\n", overrides={"contents.depth": depth})


def test_representatives_are_labelled_and_french_labels_space_their_colons() -> None:
    source = (DOCUMENTS / "features.lgd").read_text(encoding="utf-8")
    assert "Represented by: John Smith" in render(source, format="text").output
    relabelled = render(source, format="text", overrides={"labels.represented_by": "Acting for"}).output
    assert "Acting for: John Smith" in relabelled
    french = render(source.replace("language: en", "language: fr"), format="text").output
    assert "Représenté(e) par\xa0: John Smith" in french
    assert "Nom\xa0: " in french and "\nLieu\xa0:\n" in french


def test_a_representative_without_a_name_or_title_has_no_stray_comma() -> None:
    front = FRONT.replace("    legal_name: Acme Corporation\n",
                          "    legal_name: Acme Corporation\n    representatives:\n      - title: Director\n", 1)
    output = render(front + "# A\n", format="text").output
    assert "Represented by: Director\n" in output


def test_an_empty_colon_label_is_kept() -> None:
    source = (DOCUMENTS / "features.lgd").read_text(encoding="utf-8")
    assert "Represented byJohn Smith" in render(source, format="text", overrides={"labels.colon": ""}).output


def test_contents_without_an_attachments_label_lists_attachments_at_the_top() -> None:
    output = render((DOCUMENTS / "features.lgd").read_text(encoding="utf-8"), format="text",
                    overrides={"contents.enabled": True, "labels.attachments": ""}).output
    contents = output[output.index("Contents\n"):].split("\n\n", 1)[0]
    assert contents.endswith("4. Broken References\nSchedule A: Service Description\nExhibit 1: Price List")


def test_contents_link_the_attachments_heading() -> None:
    html = render((DOCUMENTS / "features.lgd").read_text(encoding="utf-8"), standalone=False,
                  overrides={"contents.enabled": True}).output
    assert '<a href="#ld:attachments"><span class="ld-contents-text">Attachments</span></a>' in html
    assert '<section class="ld-attachments ld-separator-page-break" id="ld:attachments">' in html


def test_an_identifier_with_a_colon_never_becomes_an_anchor() -> None:
    source = (DOCUMENTS / "features.lgd").read_text(encoding="utf-8")
    html = render(source + "\nText. {#ld:attachments}\n\n- item {#def:services}\n", standalone=False).output
    assert html.count('id="ld:attachments"') == 1
    assert html.count('id="def:services"') == 1


def test_an_empty_attachments_label_leaves_out_the_heading() -> None:
    html = render((DOCUMENTS / "features.lgd").read_text(encoding="utf-8"), standalone=False,
                  overrides={"labels.attachments": ""}).output
    assert "ld-attachments-heading" not in html


def test_a_representative_with_nothing_to_show_has_no_row() -> None:
    front = FRONT.replace("    legal_name: Acme Corporation\n",
                          "    legal_name: Acme Corporation\n    representatives:\n      - phone: 1\n", 1)
    assert "Represented by" not in render(front + "# A\n", format="text").output


def test_a_colon_ending_in_a_no_break_space_keeps_it_after_date_and_place() -> None:
    output = render((DOCUMENTS / "features.lgd").read_text(encoding="utf-8"), format="text",
                    overrides={"labels.colon": " \u2013\xa0"}).output
    assert "\nDate \u2013\xa0\n" in output and "\nPlace \u2013\xa0\n" in output


TEMPLATE = (DOCUMENTS / "template.lgd").read_text(encoding="utf-8")
ANSWERS = {"client-name": "Beta Ltd", "fee": "5000.00 EUR", "non-solicit": False, "forum": "arbitration"}


def test_a_template_with_answers_renders_its_assembled_document() -> None:
    result = render(TEMPLATE, answers=ANSWERS, format="text")
    assert not result.tree.is_template
    assert "Consulting Agreement with Beta Ltd" in result.output
    assert "Non-Solicitation" not in result.output
    assert "Disputes are resolved by arbitration." in result.output
    assert "courts" not in result.output
    assert "a competent court or an emergency arbitrator" in result.output
    assert "Drafting note" not in result.output and "partner in charge" not in result.output
    assert "Only if" not in result.output


def test_assembly_warnings_are_reported_with_the_rest() -> None:
    result = render(TEMPLATE, answers={**ANSWERS, "stray": "x"}, format="text")
    assert "answer-unknown" in {d.rule for d in result.diagnostics}
    assert result.ok


@pytest.mark.parametrize(("answers", "rule"), [
    ({key: value for key, value in ANSWERS.items() if key != "forum"}, "answer-missing"),
    ({**ANSWERS, "forum": "mediation"}, "answer-invalid"),
])
def test_assembly_errors_refuse_the_render(answers: dict, rule: str) -> None:
    with pytest.raises(RenderRefused, match="Assembly refused") as caught:
        render(TEMPLATE, answers=answers)
    assert rule in {d.rule for d in caught.value.diagnostics}


def test_a_template_with_errors_is_not_assembled() -> None:
    broken = TEMPLATE.replace("{{ref: disputes}}", "{{ref: nowhere}}").replace("# Relief", "# Relief\n\n<b>x</b>")
    with pytest.raises(RenderRefused, match="only a template without errors") as caught:
        render(broken, answers=ANSWERS)
    levels = {d.rule: d.level for d in caught.value.diagnostics}
    assert levels.get("ref-broken") == "error"


def test_unanswered_blanks_stay_and_the_final_check_catches_them() -> None:
    answers = {key: value for key, value in ANSWERS.items() if key != "fee"}
    assert "[_____]" in render(TEMPLATE, answers=answers, format="text").output
    with pytest.raises(RenderRefused) as caught:
        render(TEMPLATE, answers=answers, format="text", final=True)
    rules = {d.rule for d in caught.value.diagnostics}
    assert "placeholder-unfilled" in rules and "template-construct-present" not in rules


def test_the_final_check_refuses_every_error() -> None:
    # §16.12: a document with an Error is not rendered as final, one of the renderer's own included.
    body = "# A\n\nPay {{placeholder: fee, type=text}}.\n\n> [!DRAFTING]\n> Check the fee.\n"
    assert not {"placeholder-unfilled", "template-construct-present"} & {d.rule for d in render(FRONT + body).diagnostics}
    with pytest.raises(RenderRefused, match="final check") as caught:
        render(FRONT + body, final=True)
    assert {"placeholder-unfilled", "template-construct-present"} <= {d.rule for d in caught.value.diagnostics}
    for body in ("# A\n\n{{ref: nowhere}}\n", "# A\n\nText. {#p}\n\nSee {{ref: p}}.\n"):
        with pytest.raises(RenderRefused):
            render(FRONT + body, final=True)
    render(FRONT + "# A\n\nFine.\n", final=True, strict=True)


def test_locale_option_and_language_hint() -> None:
    body = "# A\n\n{{date: 2026-06-01}}\n"
    assert "1. června 2026" in text(body, locale="cs-CZ")
    assert "June 1, 2026" in text(body)
    czech = FRONT.replace("title: T", "title: T\nlanguage: cs")
    assert "1. června 2026" in render(czech + body, format="text").output


def test_unreadable_document() -> None:
    with pytest.raises(DocumentError):
        render("---\ntitle: [unclosed\n---\n\n# A\n")


def test_options_object_and_keywords_are_exclusive() -> None:
    with pytest.raises(TypeError):
        render(FRONT, RenderOptions(), format="text")


# -- alternatives, sentinels and emphasis around terms ----------------------------


def test_a_disguised_javascript_attachment_path_is_not_a_link() -> None:
    # The scheme judgement itself is tested in test_links.py; this is the attachment's own link.
    source = FRONT.replace("title: T", 'title: T\nattachments:\n  - id: annex\n    title: Annex\n    file: "java\\tscript:alert(1)"')
    output = render(source + "# A\n\nSee {{attach: annex}}.\n", overrides={"attachments.render": "omit"}).output
    assert "script:alert" not in "".join(re.findall(r'href="([^"]*)"', output))
    assert '<span class="ld-value ld-attach">Annex</span>' in output


def test_emphasis_around_a_defined_term_stays_paired() -> None:
    output = render(FRONT + '# D\n\n**"Notice" {{def:}}** means a notice.\n\n*"Fee" {{def:}} means the fee.*\n',
                    standalone=False).output
    assert '<strong>"<dfn class="ld-defined ld-style-bold" id="def:notice">Notice</dfn>"</strong> means a notice.' in output
    assert '<em>"<dfn class="ld-defined ld-style-bold" id="def:fee">Fee</dfn>" means the fee.</em>' in output
    assert "*" not in re.sub(r"<[^>]+>", "", output.split("<h2", 1)[1])


def test_alternative_sections_restart_their_subsection_numbers() -> None:
    source = FRONT.replace("title: T", TEMPLATE_QUESTIONS) + (
        "# Disputes {#d when=forum:courts}\n\n## Sub one\n\n## Sub two\n\n"
        "# Disputes {#d when=forum:arb}\n\n## Sub alt {#sub-alt}\n\nSee {{ref: sub-alt}}.\n")
    output = render(source, format="text").output
    assert "1.1 Sub alt" in output
    assert "See 1.1." in output


def test_alternative_paragraphs_and_items_share_a_number() -> None:
    source = FRONT.replace("title: T", TEMPLATE_QUESTIONS) + (
        "# A\n\nIntro.\n\nCourts. {#p when=forum:courts}\n\nArbitration. {#p when=forum:arb}\n\nAfter.\n\n"
        "- first\n- by courts {#i when=forum:courts}\n- by arbitration {#i when=forum:arb}\n- last\n")
    output = render(source, format="text", overrides={"paragraphs.numbered": True}).output
    assert "1.2 Courts." in output
    assert "1.2 Arbitration." in output
    assert "1.3 After." in output
    assert "(b) [Only if: forum:courts] by courts" in output
    assert "(b) [Only if: forum:arb] by arbitration" in output
    assert "(c) last" in output


def test_source_holding_sentinel_characters_renders_them() -> None:
    body = "# A\n\nx \ue0005\ue001 y and `\ue000` in code, {{party: acme}}.\n"
    output = render(FRONT + body, format="text").output
    assert "x \ue0005\ue001 y and \ue000 in code, Acme Corporation." in output


def test_item_opening_with_a_nested_list_keeps_its_label_first() -> None:
    # An item that opens with a nested list (`-` then an indented list, in
    # the validator's model): the item's label comes first, on a line of its
    # own, and nested lists line up with its text.
    from legaldown_render.tree import List, ListItem, Paragraph, RenderTree, Section, Text
    from legaldown_render.writers import TextWriter

    deep = List(False, (ListItem((Paragraph((Text("deep"),)),), label="(A)"),), enumerated=True)
    middle = List(False, (ListItem((deep,), label="(i)"),), enumerated=True)
    outer = List(True, (ListItem((Paragraph((Text("first"),)),), label="1."), ListItem((middle,), label="2.")),
                 enumerated=True)
    tree = RenderTree((), (), "en", (), (Section(1, (Text("A"),), "a", "", (outer,), label="1."),))
    assert "1. first\n2.\n   (i)\n       (A) deep" in TextWriter().write(tree)


def test_an_unresolved_node_is_an_internal_error() -> None:
    from dataclasses import replace

    from legaldown.syntax import iter_directives

    from legaldown_render import InternalError
    from legaldown_render.tree import DirectiveSource, Paragraph, assert_resolved

    result = render(FRONT + "# A\n\n{{party: acme}}\n", format="text")
    directive = next(iter(iter_directives("{{party: acme}}")))
    section = replace(result.tree.sections[0], blocks=(Paragraph((DirectiveSource(directive),)),))
    with pytest.raises(InternalError):
        assert_resolved(replace(result.tree, sections=(section,)))


TEMPLATE_QUESTIONS = """title: T
questions:
  forum:
    type: choice
    choices:
      courts: Courts
      arb: Arbitration"""


# -- sentinels, link titles and which alternatives share a number ------------------


def test_sentinels_written_as_entities_are_plain_text() -> None:
    body = "# A\n\nParty {{placeholder: x}} and &#xE000;9&#xE001; here, &#xE000;0&#xE001; too.\n"
    output = render(FRONT + body, format="text").output
    assert "Party [_____] and \ue0009\ue001 here, \ue0000\ue001 too." in output


def test_sentinels_percent_encoded_in_urls_stay_as_written() -> None:
    body = "# A\n\n{{placeholder: x}} [link](http://a/%EE%80%800%EE%80%81) [y](https://a/&#xE000;1&#xE001;)\n"
    output = render(FRONT + body).output
    assert 'href="http://a/%EE%80%800%EE%80%81"' in output
    assert "placeholder" not in "".join(re.findall(r'href="([^"]*)"', output))


def test_emphasis_wrapping_only_the_term_is_left_to_the_style() -> None:
    body = '# D\n\n*"Fee"* {{def:}} means the fee.\n'
    output = render(FRONT + body, standalone=False, overrides={"definitions.style": "plain"}).output
    assert '"<dfn class="ld-defined ld-style-plain" id="def:fee">Fee</dfn>" means the fee' in output
    assert "<em>" not in output


def test_a_definition_after_no_quoted_term_defines_nothing() -> None:
    # A no-break space is not the space that may stand between the term and the directive.
    result = render(FRONT + '# D\n\n"Tax"\xa0{{def:}} means tax.\n', format="text")
    assert '"Tax"' in result.output and "def-no-quoted-span" in {d.rule for d in result.diagnostics}


def test_directives_in_link_titles_are_text() -> None:
    # §11.4: no directive is recognized in the address or title of a link.
    result = render(FRONT + '# A\n\n[site](https://example.com "{{party: acme}}")\n')
    assert '<a href="https://example.com" title="{{party: acme}}">site</a>' in result.output
    assert "brace-stray" in {d.rule for d in result.diagnostics}


def test_only_adjacent_alternatives_share_a_number() -> None:
    # As the validator numbers sections: an alternative follows its sibling.
    source = FRONT.replace("title: T", TEMPLATE_QUESTIONS) + (
        "# A\n\nCourts. {#p when=forum:courts}\n\nMid.\n\nArb. {#p when=forum:arb}\n\nAfter.\n")
    output = render(source, format="text", overrides={"paragraphs.numbered": True}).output
    for line in ("1.1 Courts.", "1.2 Mid.", "1.3 Arb.", "1.4 After."):
        assert line in output


def test_units_that_can_appear_together_do_not_share_a_number() -> None:
    source = FRONT.replace("title: T", TEMPLATE_QUESTIONS) + (
        "# One {#d when=forum:courts}\n\n# Two {#d when=forum:courts}\n")
    output = render(source, format="text").output
    assert "1. One" in output
    assert "2. Two" in output


# -- alternatives and definitions in titles ------------------------------------------

THREE_WAY = """title: T
questions:
  q:
    type: choice
    choices: {a: A, b: B, c: C}
  flag:
    type: boolean"""


def test_underscore_emphasis_closes_after_a_defined_term() -> None:
    output = render(FRONT + '# D\n\nAnd _the "Fee"_ {{def: fee}} applies.\n', standalone=False).output
    assert '<em>the "<dfn class="ld-defined ld-style-bold" id="def:fee">Fee</dfn>"</em> applies.' in output


def test_definitions_in_titles_and_alt_text_do_not_take_the_anchor() -> None:
    body = ("# D\n\n[x](https://a.example 'about \"Fee\" {{def: fee}}') ![\"Tax\" {{def: tax}} chart](c.png) "
            "{{term: fee}} {{term: tax}}\n\n\"Fee\" {{def: fee}} means the fee.\n")
    output = render(FRONT + body, standalone=False).output
    assert 'title="about &quot;Fee&quot; {{def: fee}}"' in output
    assert 'alt="&quot;Tax&quot; chart"' in output
    ids = set(re.findall(r' id="([^"]+)"', output))
    assert "def:fee" in ids
    for target in re.findall(r'href="#([^"]+)"', output):
        assert target in ids


def test_alternatives_use_their_enclosing_presence() -> None:
    source = FRONT.replace("title: T", THREE_WAY) + (
        "# S {#s when=!q:c}\n\nOne. {#p when=!q:a}\n\nTwo. {#p when=!q:b}\n\n"
        "## Child {#x when=!q:a}\n\n## Child {#x when=!q:b}\n")
    output = render(source, format="text", overrides={"paragraphs.numbered": True}).output
    assert "(1) One." in output
    assert "(1) Two." in output
    assert output.count("1.1 Child") == 2


def test_invalid_conditions_are_never_alternatives() -> None:
    source = FRONT.replace("title: T", THREE_WAY) + "# A\n\nOne. {#p when=flag}\n\nTwo. {#p when=flag:yes}\n"
    output = render(source, format="text", overrides={"paragraphs.numbered": True}).output
    assert "1.1 One." in output
    assert "1.2 Two." in output


def test_a_shared_number_excludes_every_unit_holding_it() -> None:
    # B (q:b) and C (!q:a) can both appear, so C does not join A and B.
    source = FRONT.replace("title: T", THREE_WAY) + (
        "# A\n\n- first {#i when=q:a}\n- second {#i when=q:b}\n- third {#i when=!q:a}\n")
    output = render(source, format="text").output
    assert "(a) [Only if: q:a] first" in output
    assert "(a) [Only if: q:b] second" in output
    assert "(b) [Only if: !q:a] third" in output


def test_section_numbers_agree_with_the_validator() -> None:
    from legaldown import parse, validate

    source = FRONT.replace("title: T", THREE_WAY) + (
        "# A {#x when=q:a}\n\n# B\n\n# C {#x when=q:b}\n\n# D {#d when=q:a}\n\n# E {#d when=q:b}\n")
    result = render(source, format="text")
    expected = [entry.number for entry in validate(parse(source)).index.sections]
    assert [section.designation for section in result.tree.sections] == expected == ["1", "2", "3", "4", "4"]


# -- the preamble, level-six headings and definitions in headings ----------------------


def test_a_preamble_condition_on_no_question_is_literal() -> None:
    result = render(FRONT + "Intro text {when=q}\n\n# A\n\nBody.\n", format="text")
    assert "Intro text {when=q}" in result.output
    assert "[Only if" not in result.output
    assert "condition-invalid" in {d.rule for d in result.diagnostics}


def test_preamble_condition_applies_in_a_template() -> None:
    source = FRONT.replace("title: T", THREE_WAY) + "Intro text {when=flag}\n\n# A\n\nBody.\n"
    output = render(source, format="text").output
    assert "[Only if: flag] Intro text" in output


def test_a_preamble_list_item_has_a_condition_and_no_anchor() -> None:
    source = FRONT.replace("title: T", THREE_WAY) + "- item one {when=flag}\n- item two {#two}\n\n# A\n"
    output = render(source, format="text").output
    assert "(a) [Only if: flag] item one" in output
    assert "(b) item two {#two}" in output


def test_hidden_lead_character_in_the_source_is_plain_text() -> None:
    body = "# A\n\n\u2e31{{include: x.lgd}} {#p}\n\nSee {{ref: p}}.\n"
    output = render(FRONT + body, format="text").output
    assert "See 1(a)." not in output and "See [BROKEN REF: p]." in output
    assert "\u2e31[INVALID DIRECTIVE: include]" in output or "\u2e31[NOT PROCESSED: include x.lgd]" in output


def test_level_six_headings_are_numbered_as_the_validator_numbers_them() -> None:
    from legaldown import parse, validate

    source = FRONT + "# A\n\n## B\n\n### C\n\n#### D\n\n##### E\n\n###### F\n"
    result = render(source, format="text")
    expected = [entry.number for entry in validate(parse(source)).index.sections]
    assert [section.designation for section in result.tree.sections] == expected


def test_definition_in_a_link_inside_alt_text_takes_no_anchor() -> None:
    body = '# A\n\n![pic [the "Fee" {{def:}}](u)](i.png) and {{term: fee}}.\n'
    output = render(FRONT + body, standalone=False).output
    assert 'id="def:fee"' not in output
    assert 'href="#def:fee"' not in output
    assert 'alt="pic the &quot;Fee&quot;"' in output


# -- includes, ambiguous references and the structure of lists -------------------------


def test_a_malformed_include_is_not_an_include_paragraph() -> None:
    output = text('# A\n\n{{include: "x}} {#pp}\n\nSee {{ref: pp}}.\n')
    assert "[INVALID DIRECTIVE: include]" in output
    result = render(FRONT + '{{include: "x}} {when=flag}\n\nIntro {when=flag}\n\n# A\n', format="text")
    assert "[INVALID DIRECTIVE: include]" in result.output
    assert "Intro {when=flag}" in result.output


def test_the_first_definition_in_document_order_keeps_the_anchor() -> None:
    body = 'The "Fee" {{def:}} is due.\n\n# A\n\nThe "Fee" {{def:}} again. See {{term: fee}}.\n'
    output = render(FRONT + body, standalone=False).output
    preamble, sections = output.split('<div class="ld-preamble">')[1].split("</div>", 1)
    assert 'id="def:fee"' in preamble
    assert 'id="def:fee"' not in sections


def _nested_list(levels: int) -> str:
    return "# A\n\n" + "".join("  " * depth + f"- l{depth}\n" for depth in range(levels))


def test_deep_inline_formatting_is_refused_and_shallow_renders() -> None:
    with pytest.raises(DocumentError, match="levels deep"):
        render(FRONT + "# A\n\n" + "*a " * 300 + "x" + "*" * 300 + "\n")
    assert "x" in text("# A\n\n" + "*a " * 30 + "x" + "*" * 30 + "\n")


def test_quote_markers_in_code_do_not_count_as_depth() -> None:
    assert "&gt;&gt;&gt;" in render(FRONT + "# A\n\n> ```\n> " + ">" * 150 + "\n> ```\n", standalone=False).output


def test_a_reference_to_an_item_another_list_also_numbers_is_ambiguous() -> None:
    result = render(FRONT + "# A\n\n- a {#x}\n\nPara.\n\n- b {#y}\n\nSee {{ref: x}}.\n", format="text")
    assert "See 1(a)." in result.output
    assert "ref-ambiguous" in {d.rule for d in result.diagnostics}
    single = render(FRONT + "# A\n\n- a {#x}\n- b\n\nSee {{ref: x}}.\n", format="text")
    assert "ref-ambiguous" not in {d.rule for d in single.diagnostics}


def test_alternatives_are_not_ambiguous() -> None:
    body = ("# A\n\n- first {#alt when=forum:courts}\n- second {#alt when=forum:arbitration}\n\n"
            "See {{ref: alt}}.\n")
    front = FRONT.replace("---\n", "---\nquestions:\n  forum:\n    type: choice\n    choices:\n"
                          "      courts: Courts\n      arbitration: Arbitration\n", 1)
    result = render(front + body, format="text")
    assert "ref-ambiguous" not in {d.rule for d in result.diagnostics}


QUESTIONS = FRONT.replace("---\n", "---\nquestions:\n  forum:\n    type: choice\n    choices:\n"
                          "      courts: Courts\n      arbitration: Arbitration\n", 1)


def test_lists_in_alternative_sections_are_not_ambiguous() -> None:
    body = ("# Disputes {#d when=forum:courts}\n\n- court one {#c1}\n\nSee {{ref: c1}}.\n\n"
            "# Disputes {#d when=forum:arbitration}\n\n- arbitration one\n")
    result = render(QUESTIONS + body, format="text")
    assert "See 1(a)." in result.output
    assert "ref-ambiguous" not in {d.rule for d in result.diagnostics}


def test_lists_in_quotes_and_drafting_notes_are_not_ambiguous() -> None:
    body = ("# A\n\n1. first {#a}\n2. second {#b}\n\n> [!DRAFTING]\n> Options:\n>\n> 1. keep\n> 2. drop\n\n"
            "> 1. quoted\n> 2. quoted\n\nSee {{ref: b}}.\n")
    result = render(FRONT + body, format="text")
    assert "ref-ambiguous" not in {d.rule for d in result.diagnostics}


@pytest.mark.parametrize("first, second", [("courts", "arbitration"), ("arbitration", "courts")])
def test_a_template_is_checked_for_ambiguity_once_it_is_assembled(first: str, second: str) -> None:
    # Under arbitration, x and y both read 1(a), whichever alternative of x comes first.
    body = (f"# A\n\n- one {{#x when=forum:{first}}}\n- two {{#x when=forum:{second}}}\n\nPara.\n\n"
            "- other {#y when=forum:arbitration}\n\nSee {{ref: x}}.\n")
    assert "ref-ambiguous" not in {d.rule for d in render(QUESTIONS + body, format="text").diagnostics}
    for answer, found in (("arbitration", True), ("courts", False)):
        result = render(QUESTIONS + body, format="text", answers={"forum": answer})
        assert ("ref-ambiguous" in {d.rule for d in result.diagnostics}) is found


def test_a_numbered_paragraph_reading_like_a_list_item_is_ambiguous() -> None:
    settings = {"paragraphs.numbered": True,
                "paragraphs.format": {"counter": "lower-alpha", "label": "({n})", "ref": "({n})"}}
    result = render(FRONT + "# A\n\n- item\n\nIntro {#p}\n\nSee {{ref: p}}.\n", format="text",
                    overrides=settings)
    assert "See 1(a)." in result.output
    assert "ref-ambiguous" in {d.rule for d in result.diagnostics}


def test_an_item_never_reads_like_a_subsection() -> None:
    # §13.2: in a section with subsections, "1.1" is the subsection's, and items take the default enumeration.
    body = "# A\n\n- a {#x}\n\n## B {#b}\n\nSee {{ref: x}} and {{ref: b}}.\n"
    result = render(FRONT + body, format="text", style="continental", overrides={"paragraphs.numbered": False,
                                                                                 "enumeration.ordered": "renumber"})
    assert "See 1(a) and 1.1." in result.output
    assert "ref-ambiguous" not in {d.rule for d in result.diagnostics}


def test_a_list_and_the_subsections_share_their_numbers_under_the_mixed_scheme() -> None:
    result = render(FRONT + "# A\n\n- a {#x}\n\n## B\n\nSee {{ref: x}}.\n", format="text",
                    overrides={"numbering.scheme": "mixed"})
    assert "See 1(a)." in result.output
    assert "ref-ambiguous" in {d.rule for d in result.diagnostics}


def test_a_second_use_of_an_identifier_is_reported() -> None:
    result = render(FRONT + "# A\n\n- a {#x}\n\nPara.\n\n- b {#x}\n\nSee {{ref: x}}.\n", format="text")
    rules = {d.rule for d in result.diagnostics}
    # Both designations read 1(a), so the reference is ambiguous as well.
    assert {"anchor-duplicate", "ref-ambiguous"} <= rules


PARAGRAPHS = {"paragraphs.numbered": True,
              "paragraphs.format": {"counter": "lower-alpha", "label": "({n})", "ref": "({n})"}}


def test_a_list_item_clashing_only_with_a_paragraph_is_ambiguous() -> None:
    result = render(FRONT + "# A\n\n- item {#i}\n\nIntro.\n\nSee {{ref: i}}.\n", format="text",
                    overrides=PARAGRAPHS)
    assert "ref-ambiguous" in {d.rule for d in result.diagnostics}


def test_paragraphs_under_exclusive_conditions_are_not_ambiguous() -> None:
    body = ("# A\n\nCourts only. {#p when=forum:courts}\n\n- only under arbitration {#i when=forum:arbitration}\n\n"
            "See {{ref: p}}.\n")
    result = render(QUESTIONS + body, format="text", overrides=PARAGRAPHS)
    assert "ref-ambiguous" not in {d.rule for d in result.diagnostics}


def test_paragraph_labels_follow_the_style_under_the_none_scheme() -> None:
    output = render(FRONT + "# Confidentiality\n\nFirst.\n\nSecond.\n", format="text", style="continental",
                    overrides={"numbering.scheme": "none"}).output
    assert "\n\n(1) First.\n\n(2) Second.\n" in output


def test_an_ambiguous_reference_says_how_to_tell_the_items_apart() -> None:
    result = render(FRONT + "# A\n\n- a {#x}\n\nPara.\n\n- b\n\nSee {{ref: x}}.\n", format="text")
    message = next(d.message for d in result.diagnostics if d.rule == "ref-ambiguous")
    assert "join the lists, give one a subsection of its own, or number the paragraphs" in message


def test_a_heading_clash_under_the_none_scheme_advises_renaming() -> None:
    result = render(FRONT + "# A\n\n## General {#g1}\n\n## General {#g2}\n\nSee {{ref: g1}}.\n", format="text",
                    overrides={"numbering.scheme": "none"})
    message = next(d.message for d in result.diagnostics if d.rule == "ref-ambiguous")
    assert "rename one of them" in message


def test_a_drafting_note_reads_as_the_validator_reads_it() -> None:
    # An indented line after the marker continues its paragraph (it cannot
    # interrupt one), so the placeholder in it is live, not code.
    output = render(FRONT + "# A\n\n> [!DRAFTING]\n>     Use {{placeholder: x, type=text}} here\n",
                    format="text").output
    assert "> [Drafting note]\n> Use [_____] here" in output
    assert "{{placeholder" not in output and "[!DRAFTING]" not in output
    # An indented marker line reads as code in the validator; the note is
    # then the text after it.
    output = text("# A\n\n>     [!DRAFTING]\n> Note text\n")
    assert "> [Drafting note]\n> Note text" in output and "[!DRAFTING]" not in output


def test_sibling_lists_in_one_item_each_start_at_one_and_can_be_ambiguous() -> None:
    body = "# A\n\n- one\n  1. sub a {#x}\n  - sub b {#y}\n\nSee {{ref: x}} and {{ref: y}}.\n"
    assert "See 1(a)(1) and 1(a)(i)." in text(body)
    levels = [{"counter": "lower-alpha", "label": "({n})", "ref": "({n})"},
              {"counter": "decimal", "label": "{n})", "ref": "({n})"}]
    result = render(FRONT + body, format="text", overrides={"enumeration.levels": levels})
    assert "See 1(a)(1) and 1(a)(1)." in result.output
    assert "ref-ambiguous" in {d.rule for d in result.diagnostics}


def test_empty_list_items_keep_their_place() -> None:
    # The validator keeps an empty item (CommonMark), so later items keep
    # their numbers.
    output = text("# A\n\n- \n  - \n- b {#b}\n\nSee {{ref: b}}.\n")
    assert "(a)\n    (i)\n(b) b" in output
    assert "See 1(b)." in output
    # An item that holds only a comment is the author removing it (§8.6):
    # it is left out, and the numbers are still the validator's.
    output = text("# A\n\n- \n- <!-- gone -->\n- b {#b}\n\nSee {{ref: b}}.\n")
    assert "(a)\n(b) b" in output
    assert "See 1(b)." in output


@pytest.mark.parametrize("output_format", ["html", "text"])
def test_deep_lists_and_quotes_render_as_the_validator_caps_them(output_format: str) -> None:
    # The validator reads lists 64 levels deep and quotes 16; deeper, an
    # item's or quote's content is text. So the renderer never nests past
    # its own limit on lists and quotes alone.
    lists = "# A\n\n" + "".join("  " * depth + f"- l{depth}\n" for depth in range(150))
    assert "l149" in render(FRONT + lists, format=output_format).output
    for marker in ("> ", ">    "):
        assert "deepest" in render(FRONT + "# A\n\n" + marker * 2000 + "deepest\n", format=output_format).output


@pytest.mark.parametrize("depth", [16, 17])
def test_a_quote_past_the_validators_depth_reads_as_its_text(depth: int) -> None:
    # Past MAX_QUOTE_DEPTH the validator reads a quote as one paragraph of its
    # text (legaldown.syntax.quote_blocks); a drafting note's text is what
    # follows its marker line. Either side of the limit, a quote that holds
    # only a comment renders no paragraph.
    from legaldown.grammar import MAX_QUOTE_DEPTH

    assert depth in (MAX_QUOTE_DEPTH, MAX_QUOTE_DEPTH + 1)
    nested = "> " * (depth - 1)
    note = text(f"# A\n\n{nested}> [!DRAFTING]\n{nested}> Ask *the* client.\n")
    assert "Ask the client." in note and "[!DRAFTING]" not in note
    for body in (f"{nested}> <!-- c -->\n", f"{nested}> [!DRAFTING]\n{nested}> <!-- c -->\n"):
        assert '<p class="ld-p"></p>' not in html("# A\n\n" + body)


def test_lists_and_inline_formatting_count_together() -> None:
    from legaldown_render.build import MAX_NESTING
    lists = "".join("  " * depth + f"- l{depth}\n" for depth in range(60))
    deep = "  " * 60 + "- " + "*a " * (MAX_NESTING - 50) + "x" + "*" * (MAX_NESTING - 50) + "\n"
    with pytest.raises(DocumentError, match="levels deep"):
        render(FRONT + "# A\n\n" + lists + deep)


def test_a_later_paragraph_in_a_list_item_is_the_item_s() -> None:
    # Indented after a blank line, "second" is the item's (CommonMark), so
    # its marker is misplaced (§5.7) and a reference to it is broken, as the
    # validator reports.
    result = render(FRONT + "# A\n\n- item one\n\n  second {#sec}\n\nSee {{ref: sec}}.\n", format="text")
    assert "(a) item one\n\n    second" in result.output
    assert "[BROKEN REF: sec]" in result.output
    assert {"anchor-misplaced", "ref-broken"} <= {d.rule for d in result.diagnostics}


def test_nested_lists_keep_their_structure_and_designations() -> None:
    body = ("# A\n\n- one\n  1. sub a {#suba}\n  2. sub b\n     - deep {#deep}\n  - bullet after ordered\n"
            "- two\n\nSee {{ref: suba}} and {{ref: deep}}.\n")
    output = text(body)
    assert ("(a) one\n    1. sub a\n    2. sub b\n       (A) deep\n    (i) bullet after ordered\n(b) two"
            in output)
    assert "See 1(a)(1) and 1(a)(2)(A)." in output
    html = render(FRONT + body, standalone=False).output
    assert html.count("<ol") + html.count("<ul") == 4


def test_a_level_six_heading_is_an_error_and_numbered_below_the_fifth() -> None:
    result = render(FRONT + "# A\n\n## B\n\n### C\n\n#### D\n\n##### E\n\n###### F\n", standalone=False)
    assert "heading-depth" in {d.rule for d in result.diagnostics}
    assert '<span class="ld-number">1.1.1.1.1.1</span>' in result.output


# -- one parser: the renderer follows the validator's reading ---------------------------


def _validator_rules(source: str) -> set[str]:
    from legaldown import parse, validate

    return {d.rule for d in validate(parse(source)).diagnostics}


def test_a_signature_block_heading_is_an_ordinary_section() -> None:
    result = render(FRONT + "# One\n\nText.\n\n# Signature Block {#signature-block}\n\nSigned\n", format="text")
    assert [s.designation for s in result.tree.sections] == ["1", "2"]
    assert "Signed" in result.output


def test_every_list_marker_makes_a_list() -> None:
    output = text("# A\n\n* star\n* list\n\n1) one\n2) two\n")
    assert "(a) star\n(b) list" in output
    assert "1. one\n2. two" in output


def test_table_columns_keep_their_alignment() -> None:
    html = render(FRONT + "# A\n\n| l | c | r | n |\n|:--|:-:|--:|---|\n| 1 | 2 | 3 | 4 |\n", standalone=False).output
    assert '<th style="text-align: left">l</th>' in html
    assert '<td style="text-align: center">2</td>' in html
    assert '<td style="text-align: right">3</td>' in html
    assert "<td>4</td>" in html


def test_a_fence_s_indent_is_removed_from_its_lines() -> None:
    html = render(FRONT + "# A\n\n   ```py\n   a\n  b\n     c\n   ```\n", standalone=False).output
    assert '<code class="language-py">a\nb\n  c\n</code>' in html


def test_a_fence_indented_four_columns_does_not_close_code() -> None:
    html = render(FRONT + "# A\n\n```\ncode\n    ```\n", standalone=False).output
    assert "<code>code\n    ```\n</code>" in html


def test_a_section_s_level_is_its_number_s_depth() -> None:
    html = render(FRONT + "# A\n\n## B\n", standalone=False, style="continental").output
    assert '<section class="ld-section ld-level-1" id="a">\n<h2 class="ld-heading"><span class="ld-number">1.</span>' in html
    assert '<section class="ld-section ld-level-2" id="b">\n<h3 class="ld-heading"><span class="ld-number">1.1</span>' in html


def test_indented_code_renders_as_code_without_its_indent() -> None:
    html = render(FRONT + "# A\n\nPara.\n\n    code {{ref: x}}\n      deeper\n", standalone=False).output
    assert "<pre class=\"ld-code\"><code>code {{ref: x}}\n  deeper\n</code></pre>" in html
    assert "BROKEN REF" not in html


def test_markers_and_references_agree_with_the_validators_diagnostics() -> None:
    cases = [
        ("1. item\n   ```\n   code\n   ```\n   after {#x}\n\nSee {{ref: x}}.\n", True),
        ("1. # Heading {#x}\n\nSee {{ref: x}}.\n", True),  # a marker after a heading is text (§5.7)
        ("- item one\n\n  second {#x}\n\nSee {{ref: x}}.\n", True),
    ]
    for body, broken in cases:
        source = FRONT + "# One\n\n" + body
        output = render(source, format="text").output
        assert ("ref-broken" in _validator_rules(source)) is broken
        assert ("[BROKEN REF: x]" in output) is broken


def test_template_decision_is_the_validators() -> None:
    source = FRONT.replace("title: T", THREE_WAY) + (
        "- intro\n\n  {{include: other.lgd}} {when=flag}\n\nPreamble para {when=flag}\n\n# A\n")
    result = render(source, format="text")
    assert result.tree.is_template is True
    assert "[Only if: flag] Preamble para" in result.output


# -- quotes, markers, comments and breaks ----------------------------------------------


def test_a_heading_in_a_quote_or_item_is_a_bold_line_not_a_section() -> None:
    result = render(FRONT + "# A\n\n> # Inner\n> text\n\n- ## Item heading\n\n> title: x\n> ---\n> after\n",
                    format="text")
    # One quote stays one quote: its blank line keeps the `>`.
    assert "\n\n> Inner\n>\n> text\n\n(a) Item heading\n\n> title: x\n>\n> ---\n>\n> after\n" in result.output
    assert [s.designation for s in result.tree.sections] == ["1"]
    html = render(FRONT + "# A\n\n> # Inner\n", standalone=False).output
    assert "<strong>Inner</strong>" in html


def test_quote_content_is_read_as_a_body() -> None:
    # Text starting with "---" inside a quote is not frontmatter.
    output = text("# A\n\n> ---\n> title: x\n> ---\n> Visible?\n")
    assert "title: x" in output and "Visible?" in output


def test_a_signature_block_heading_in_a_quote_renders() -> None:
    # What follows the heading depends on the validator's parser
    # (ForLegalAI/legaldown-validator#24); only the text before it is pinned.
    output = text("# A\n\n> intro\n>\n> ## Signature Block {#signature-block}\n> after text\n")
    assert "> intro" in output


def test_cutting_a_marker_keeps_the_space_after_a_reference() -> None:
    assert "See 1 and more." in text("# A {#a}\n\nSee {{ref: a}} and more. {#p2}\n")


def test_a_marker_copy_inside_a_comment_is_not_the_marker() -> None:
    output = text("# A\n\nText here. {#p1} <!-- {#p1} -->\n\nSee {{ref: p1}}.\n")
    assert "Text here.\n" in output
    assert "{#p1}" not in output


def test_an_item_opening_with_a_drafting_note_or_code() -> None:
    output = text("# A\n\n- > [!DRAFTING]\n  > note here\n- ```\n  code\n  ```\n")
    # The label stands alone and the block is indented under the item text: flattened
    # onto the label line, a quote is no quote and code is mis-indented.
    assert "(a)\n    > [Drafting note]\n    > note here" in output
    assert "(b)\n        code" in output
    assert "```" not in output


def test_an_html_block_is_printed_as_text_and_reported() -> None:
    result = render(FRONT + "# A\n\n<script>\nalert(1)\n</script>\n\nAfter.\n", standalone=False)
    assert "<script" not in result.output
    assert "&lt;script&gt;" in result.output and "alert(1)" in result.output
    assert "After." in result.output
    assert "raw-html" in {d.rule for d in result.diagnostics}


def test_a_comment_block_renders_nothing_and_holds_no_section() -> None:
    result = render(FRONT + "# Zero\n\n<!--\nhidden\n\n# Old clause\n-->\n\nNext.\n", format="text")
    assert [s.designation for s in result.tree.sections] == ["1"]
    assert "hidden" not in result.output and "Old clause" not in result.output
    assert "Next." in result.output
    assert "raw-html" not in {d.rule for d in result.diagnostics}


def test_an_html_block_after_a_comment_is_printed_and_reported() -> None:
    result = render(FRONT + "# A\n\n<!-- note --> <b>tail</b>\n", format="text")
    assert "<b>tail</b>" in result.output and "note" not in result.output
    assert "comment-malformed" in {d.rule for d in result.diagnostics}


def test_an_unclosed_comment_inside_a_paragraph_is_text() -> None:
    # CommonMark: only a line that starts with <!-- opens an HTML block.
    output = text("# A\n\nBefore <!-- open\n\nShown.\n")
    assert "Before <!-- open" in output
    assert "Shown." in output


def test_hard_breaks_break_the_line_and_soft_breaks_do_not() -> None:
    source = "# A\n\nLine one\\\nline two  \nline three\nline four\n"
    assert "Line one\nline two\nline three line four\n" in text(source)
    assert "Line one<br>\nline two<br>\nline three\nline four</p>" in html(source)


def test_a_comment_opener_in_code_or_a_directive_does_not_open() -> None:
    output = text("# A\n\nx `<!--` y\n\nz\n\nw {{blank: a <!-- b}} v\n\nlast\n")
    assert "\nz\n" in output
    assert "\nlast\n" in output


def test_an_escaped_or_empty_comment_opener_does_not_open() -> None:
    output = text("# A\n\nLiteral \\<!-- not a comment --> here.\n\nNext.\n\nText <!--> after.\n\nA <!---> b\n")
    assert "Literal <!-- not a comment --> here." in output
    assert "\nNext.\n" in output
    assert "Text <!--> after." in output
    assert "A <!---> b" in output


def test_a_dropped_comment_leaves_one_space_and_a_tag_is_text() -> None:
    result = render(FRONT + "# A\n\na <!-- x --> b <br> c Line<br>two\n", format="text")
    assert "a b <br> c Line<br>two" in result.output


def test_table_rows_are_as_wide_as_the_header() -> None:
    output = text("# A\n\n| a | b |\n|---|---|\n| 1 | 2 | 3 |\n| x |\n")
    assert "| 1 | 2 |\n| x |  |" in output


@pytest.mark.parametrize("name", ["''", "'  '"])
def test_a_party_without_a_name_is_shown_by_its_id_everywhere(name: str) -> None:
    source = f"---\ntitle: T\nparties:\n  - id: buyer\n    legal_name: {name}\n---\n\n# A\n\nx {{{{party: buyer}}}} y\n"
    result = render(source, format="text")
    assert "x buyer y" in result.output and not result.ok
    assert result.output.count("buyer") == 3  # the parties block, the text, and the signature block


@pytest.mark.parametrize("between", [" ", "", " <!-- c --> "])
def test_a_marker_directly_after_a_definition(between: str) -> None:
    """The validator places none there, though it applies (build.placed_markers)."""
    head = "---\ntitle: T\nquestions:\n  q:\n    type: boolean\n---\n\n"
    term = '"Foo" {{def: foo}}' + between
    numbered = {"paragraphs.numbered": True}
    result = render(f"{head}# A\n\n{term}{{#fx when=q}}\n\n{{{{ref: fx}}}}\n", format="text", overrides=numbered)
    paragraph = result.tree.sections[0].blocks[0]
    assert isinstance(paragraph, Paragraph) and paragraph.condition == "q"
    assert "{#fx" not in result.output and "BROKEN" not in result.output
    assert "{when" not in render(f"{head}{term}{{when=q}}\n\n# A\n", format="text").output
    # What the validator refuses there is shown as elsewhere.
    for marker in ("{when=zz}", "{#A_b}"):
        assert marker in render(f"{head}# A\n\n{term}{marker}\n", format="text").output
    assert "{#fx}" in render(f"{head}{term}{{#fx}}\n\n# A\n", format="text").output


def test_a_finding_of_an_assembled_document_is_given_once() -> None:
    source = ("---\ntitle: T\nquestions:\n  q:\n    type: boolean\nattachments:\n  - id: b\n    title: B\n    file: b.pdf\n---\n\n"
              "# A\n\nx\n\ny {when=q}\n")
    for final in (False, True):
        result = render(source, format="text", answers={"q": False}, final=final, filename="t.lgd")
        rules = [d.rule for d in result.diagnostics]
        assert rules.count("attachment-unreferenced") == 1 and rules.count("check-not-performed") == 1
