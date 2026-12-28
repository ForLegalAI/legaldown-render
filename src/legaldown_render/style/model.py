"""The style template model (specification §13.7).

A style template holds everything about how a document looks and nothing
about what it says. It is split in two:

* the **semantic** part — numbering, enumeration, references, values,
  labels — drives resolution, so it applies identically to every output
  format;
* the **presentation** part — typography, headings, page, html, docx — is read only
  by writers.

Every field has a default, so the built-in ``default`` template is simply
``Style()``. Templates are loaded from YAML by :mod:`.loader`, which checks
every key and value against these dataclasses.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field, fields, replace
from typing import Any, Literal

Counter = Literal["decimal", "lower-alpha", "upper-alpha", "lower-roman", "upper-roman"]


@dataclass(frozen=True, slots=True)
class LevelFormat:
    """How one level of headings, list items, or paragraphs is numbered.

    ``label`` is what the output shows next to the heading or item;
    ``ref`` is this level's piece of a designation, the text ``{{ref:}}``
    renders (§13.3). Both are templates:

    * ``{n}`` — this level's counter, formatted by ``counter``
    * ``{path}`` — the full designation up to and including this level
    * ``{section}`` — the designation of the containing section (list items
      and paragraphs only)

    For example, decimal headings use ``label: "{path}"`` and ``ref: ".{n}"``
    so that the third subsection of Article 2 shows ``2.3`` and is referenced
    as ``2.3``; legal enumeration uses ``label: "({n})"`` and ``ref: "({n})"``
    so an item is referenced as ``2.3(b)``.
    """

    counter: Counter = "decimal"
    label: str = "{n}."
    ref: str = "{n}"


@dataclass(frozen=True, slots=True)
class Numbering:
    """Section numbering (§13.1)."""

    #: A built-in scheme. ``none`` shows no numbers, and references render
    #: the target's heading text instead (§13.3).
    scheme: Literal["decimal", "legal-outline", "mixed", "none"] = "decimal"
    #: Overrides the scheme's formats by part of a section number: the first
    #: format for "2", the second for the ".1" of "2.1" (at most five, as
    #: headings have five levels, §4.1). Levels not listed keep the
    #: scheme's format.
    levels: tuple[LevelFormat, ...] = ()


@dataclass(frozen=True, slots=True)
class Enumeration:
    """List enumeration (§13.2). A list inside a block quote is reproduced as
    written, whatever these settings say (§8.4)."""

    #: False keeps plain bullets. A list that holds the target of a
    #: ``{{ref:}}`` is still enumerated, in the default formats: the reference
    #: needs a designation (§13.2).
    enabled: bool = True
    #: Formats by nesting depth, cycling when a list is nested deeper. Under
    #: ``numbering.scheme: mixed``, whose headings use the same sequence, a
    #: list goes on where the heading of its section stops: in section 1(a)
    #: its first level is (i).
    #:
    #: A first format with ``{section}`` in its label (``{section}.{n}``)
    #: numbers the first-level items with the section's number, 5.1, 5.2, ...,
    #: through the whole section; the levels below take the formats after it,
    #: and so does the first level of a section that has subsections, whose
    #: numbers those are, and of the preamble (§13.2).
    levels: tuple[LevelFormat, ...] = (
        LevelFormat("lower-alpha", "({n})", "({n})"),
        LevelFormat("lower-roman", "({n})", "({n})"),
        LevelFormat("upper-alpha", "({n})", "({n})"),
        LevelFormat("decimal", "({n})", "({n})"),
        LevelFormat("upper-roman", "({n})", "({n})"),
    )
    #: Ordered lists are always renumbered — numbers in the source are not
    #: authoritative (§13.2). ``renumber`` shows ``1.``, ``2.``, …;
    #: ``enumerate`` applies ``levels`` as for unordered lists.
    ordered: Literal["renumber", "enumerate"] = "renumber"

    @property
    def levels_used(self) -> bool:
        """Whether ``levels`` format anything: where no list is enumerated but one that a reference needs, that one takes
        the default formats."""
        return self.enabled or self.ordered == "enumerate"


@dataclass(frozen=True, slots=True)
class Paragraphs:
    """Numbering of the top-level paragraphs in a section (§13.2). While it
    is off, a ``{{ref:}}`` to a paragraph is an Error (``ref-not-enumerated``)."""

    numbered: bool = False
    #: A label with ``{section}`` gives a paragraph the section's number: 5.1,
    #: 5.2, ... In a section with subsections, whose numbers those are, the
    #: paragraphs are (1), (2), ... instead. Not together with such a format
    #: in ``enumeration.levels``: the numbers would be the same.
    format: LevelFormat = LevelFormat("decimal", "{section}.{n}", ".{n}")


@dataclass(frozen=True, slots=True)
class References:
    """How ``{{ref:}}`` is displayed (§13.3)."""

    #: ``{designation}`` is the target's number ("4.2", "4.2(b)"), or its
    #: heading text under the ``none`` scheme.
    format: str = "{designation}"
    #: How a reference reads between the main body and an attachment, or two
    #: attachments, each of which is numbered on its own (§13.8):
    #: ``{scope}`` is the title of the attachment the target is in, or of the
    #: document, and ``{reference}`` the reference as ``format`` writes it.
    scoped: str = "{reference} ({scope})"


TextStyle = Literal["bold", "italic", "underline", "small-caps", "plain"]


@dataclass(frozen=True, slots=True)
class Definitions:
    """How defined terms look (§7.2)."""

    #: The defining occurrence, ``"Services" {{def:}}``.
    style: TextStyle = "bold"
    #: Print the quotation marks around a term where it is defined, as they
    #: are written. False leaves them, and the spacing inside them, out: the
    #: ``style`` alone then shows the definition.
    quotation_marks: bool = True
    #: Every ``{{term:}}`` reference.
    term_style: TextStyle = "plain"


@dataclass(frozen=True, slots=True)
class Values:
    """Formatting of values (§10)."""

    #: ``short``, ``medium``, ``long``, ``full``, or a CLDR date pattern.
    date: str = "long"
    #: ``symbol`` ($10,000.00), ``code`` (USD 10,000.00), or ``name``
    #: (10,000.00 US dollars).
    money: Literal["symbol", "code", "name"] = "symbol"
    #: ``long`` (12 months), ``short`` (12 mths), ``narrow`` (12m).
    duration: Literal["long", "short", "narrow"] = "long"


@dataclass(frozen=True, slots=True)
class Placeholders:
    """How fillable blanks render (§10.7, §13.5)."""

    #: The blank's text. It may hold ``{id}`` (the placeholder id), ``{name}``
    #: (the id as words: ``purchase-price`` is "Purchase price") and
    #: ``{prompt}`` (the declared question's prompt, else ``{name}``), so that
    #: ``"[{name}]"`` labels each blank; any other braces are text.
    blank: str = "[_____]"
    #: Show the question's ``prompt`` next to the blank (§T8).
    show_prompt: bool = False


@dataclass(frozen=True, slots=True)
class TitleBlock:
    """The block under the document title."""

    #: The parties block (§3.6). Without it the Warning
    #: ``render-parties-omitted`` says that the document has parties the output does not show.
    parties: bool = True
    #: The frontmatter fields ``effective_date`` and ``version``, which the
    #: specification gives no meaning (§3.7).
    effective_date: bool = False
    version: bool = False


@dataclass(frozen=True, slots=True)
class Attachments:
    """Attachments, rendered after the body (§13.8)."""

    #: What is done with an attachment that is no LegalDown file, such as a
    #: PDF: ``placeholder`` shows a slip sheet with its title and the name of
    #: its file; ``omit`` leaves it out, which the Warning
    #: ``content-not-rendered`` says. A LegalDown attachment is always shown.
    render: Literal["placeholder", "omit"] = "placeholder"
    separator: Literal["page-break", "rule", "none"] = "page-break"


@dataclass(frozen=True, slots=True)
class Contents:
    """A table of contents, after the title block."""

    enabled: bool = False
    #: The deepest heading level listed.
    depth: Literal[1, 2, 3, 4, 5] = 2
    #: List the attachments after the sections, and the sections of each as
    #: far as ``depth`` goes below its title.
    attachments: bool = True


@dataclass(frozen=True, slots=True)
class Signatures:
    """Generated signature blocks (§2.2), one for every party that signs."""

    #: False leaves them out; the Warning ``render-signatures-omitted`` says so
    #: where a party signs.
    enabled: bool = True
    #: Start the signature blocks on a new page (HTML in print, DOCX).
    page_break_before: bool = False


@dataclass(frozen=True, slots=True)
class TemplateView:
    """How a template renders without answers (§T8)."""

    #: Between the phrases of a ``{{choose:}}``: ``[a / b]``.
    choice_separator: str = " / "
    #: Shown for an empty phrase (``""``), which otherwise shows nothing.
    empty_choice: str = ""


@dataclass(frozen=True, slots=True)
class Labels:
    """Every word the renderer generates itself. ``None`` takes the value
    from the built-in labels for the document's ``language``, so a Czech
    document gets Czech labels without a style saying so (§13.7)."""

    drafting_note: str | None = None
    #: ``{condition}`` is the condition as written, e.g. ``forum:courts``.
    condition: str | None = None
    #: The label of one shape of condition, when set; ``condition`` otherwise.
    #: ``{question}`` is the question id, ``{answer}`` (for ``q:v`` and
    #: ``!q:v``) the label the question gives the value in ``choices``, and
    #: ``{condition}`` the condition as written. ``q``, ``!q``, ``q:v`` and
    #: ``!q:v`` in turn: "Only if: {question}", "Only if not: {question}",
    #: "Only if: {question} = {answer}", "Only if: {question} ≠ {answer}". No
    #: built-in label sets them.
    condition_true: str | None = None
    condition_false: str | None = None
    condition_is: str | None = None
    condition_is_not: str | None = None
    identification_number: str | None = None
    date_of_birth: str | None = None
    address: str | None = None
    represented_by: str | None = None
    effective_date: str | None = None
    version: str | None = None
    attachments: str | None = None
    contents: str | None = None
    #: Between a label and its value ("Name: ..."); French puts a no-break
    #: space before the colon.
    colon: str | None = None
    signatures: str | None = None
    signature_date: str | None = None
    signature_place: str | None = None
    signature_name: str | None = None
    signature_title: str | None = None


# ---------------------------------------------------------------------------
# Values that reach the stylesheet
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CssKind:
    """What a style setting that is written into the HTML stylesheet holds.

    ``grammar`` is the strict grammar an untrusted style is held to
    (docs/style-templates.md, "Untrusted styles"): plain values only, no
    function, no variable, nothing a reader could mistake for more than one
    value. ``expects`` says what it accepts, for the message."""

    grammar: re.Pattern[str]
    expects: str


_NUMBER = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
_LENGTH = rf"(?:0|{_NUMBER}(?:em|rem|ex|ch|pt|pc|px|mm|cm|in|%))"
_FONT_NAME = r"""(?:"[\w .\-]{1,60}"|'[\w .\-]{1,60}'|-?[A-Za-z][\w\-]{0,40}(?: [\w\-]{1,40}){0,4})"""
_PAPER = r"(?:[Aa][3-5]|[Bb][4-5]|[Ll]etter|[Ll]egal|[Ll]edger)"
_ORIENTATION = r"(?:portrait|landscape)"

CSS_KINDS: dict[str, CssKind] = {
    "length": CssKind(re.compile(_LENGTH), "a length such as 11pt, 1.2em or 0"),
    "line-height": CssKind(re.compile(rf"(?:normal|{_NUMBER}|{_LENGTH})"), "normal, a number such as 1.5, or a length"),
    "color": CssKind(
        re.compile(r"(?:#(?:[0-9A-Fa-f]{3,4}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})|[A-Za-z]{3,24}"
                   r"|(?:rgb|rgba|hsl|hsla)\([0-9.%, /]{1,40}\))"),
        "a colour: #rgb, #rrggbb, a colour name, or rgb()/hsl() with plain numbers"),
    "font-weight": CssKind(re.compile(r"(?:normal|bold|bolder|lighter|[1-9][0-9]{0,2}|1000)"),
                           "normal, bold, or a number from 1 to 1000"),
    "font-family": CssKind(re.compile(rf"{_FONT_NAME}(?:, ?{_FONT_NAME}){{0,9}}"),
                           "font names separated by commas, with names of more than one word quoted"),
    "page-size": CssKind(
        re.compile(rf"(?:auto|{_ORIENTATION}|{_PAPER}(?: {_ORIENTATION})?|{_LENGTH}(?: {_LENGTH})?)"),
        "a paper size such as A4 or letter (and landscape or portrait), or one or two lengths"),
    "margin": CssKind(re.compile(rf"{_LENGTH}(?: {_LENGTH}){{0,3}}"), "one to four lengths separated by spaces"),
    "max-width": CssKind(re.compile(rf"(?:none|{_LENGTH})"), "none or a length such as 46rem"),
    # Raw CSS appended to the stylesheet: no grammar, so an untrusted style may not set it at all.
    "css": CssKind(re.compile(r"(?!)"), "empty"),
}

#: What no value placed in the stylesheet may contain, trusted or not: it
#: would open or close a comment, end the ``<style>`` element, or escape what
#: follows. Rejected, never stripped: removing one token can form another.
CSS_FORBIDDEN = ("/*", "*/", "</", "\\")


def css_field(kind: str, default: str | None) -> Any:
    """A text setting that reaches the stylesheet, of the :data:`CSS_KINDS`
    entry *kind*. The loader checks its value (:func:`css_problem`)."""
    assert kind in CSS_KINDS, kind
    return field(default=default, metadata={"css": kind})


def css_problem(value: str, kind: str, *, trusted: bool) -> str | None:
    """What is wrong with *value* for a setting of *kind* written into the
    stylesheet, or None. It never quotes the value.

    Always: no comment delimiter, ``</``, backslash, control character (NUL
    included), lone surrogate, or line break (and, for raw CSS, no ``</style``). An untrusted style is held
    to the grammar of its kind, and may set no raw CSS."""
    if kind == "css":
        if any(char == "\x00" or unicodedata.category(char) == "Cs" for char in value):
            return "must not contain NUL or a lone surrogate"
        if "</style" in value.lower():
            return "must not contain '</style' (it would end the stylesheet)"
        if not trusted and value:
            return "is not allowed in an untrusted style (it is raw CSS); leave it empty"
        return None
    for token in CSS_FORBIDDEN:
        if token in value:
            return f"must not contain '{token}' (it would break out of the stylesheet)"
    if any(unicodedata.category(char) in ("Cc", "Zl", "Zp", "Cs") for char in value):
        return "must not contain a control character, a line break or a lone surrogate"
    if not trusted:
        css = CSS_KINDS[kind]
        if not css.grammar.fullmatch(value):
            return f"is not a plain value an untrusted style may use; expected {css.expects}"
    return None


@dataclass(frozen=True, slots=True)
class HeadingStyle:
    """Presentation of one heading level."""

    size: str = css_field("length", "1em")
    weight: str = css_field("font-weight", "700")
    italic: bool = False
    transform: Literal["none", "uppercase", "small-caps"] = "none"
    align: Literal["left", "center"] = "left"


@dataclass(frozen=True, slots=True)
class Typography:
    font_family: str = css_field("font-family", 'Georgia, "Times New Roman", serif')
    font_size: str = css_field("length", "11pt")
    line_height: str = css_field("line-height", "1.5")
    color: str = css_field("color", "#1a1a1a")
    link_color: str = css_field("color", "#1f4e8c")
    justify: bool = False


@dataclass(frozen=True, slots=True)
class PageText:
    """The text of one running header or footer: three templates, set at the
    left margin, centred, and at the right margin of every page. Each
    substitutes the fields in :data:`PAGE_TEXT` (``{page}``, ``{pages}``,
    ``{title}``, ``{version}``, ``{date}``); an empty one shows nothing."""

    left: str = ""
    center: str = ""
    right: str = ""

    def __bool__(self) -> bool:
        return bool(self.left or self.center or self.right)


@dataclass(frozen=True, slots=True)
class Page:
    """Print layout: the HTML writer's print stylesheet (``size`` and
    ``margin``), the DOCX writer's page setup, headers and footers, and the PDF
    writer's later. The HTML writer sets no running header or footer yet."""

    size: str = css_field("page-size", "A4")
    margin: str = css_field("margin", "25mm")
    #: Running header: empty by default.
    header: PageText = field(default_factory=PageText)
    #: Running footer: the page number and the page count, centred, by default.
    footer: PageText = field(default_factory=lambda: PageText(center="{page} / {pages}"))


@dataclass(frozen=True, slots=True)
class Docx:
    """Settings of the DOCX writer only (docs/style-templates.md)."""

    #: Ask Word to update every field when it opens the file (``w:updateFields``):
    #: the cross-references, the table of contents and its page numbers. Word
    #: shows one prompt for it. The fields hold the values the renderer computed
    #: (their cached results) either way, so a viewer that never updates fields
    #: shows the document correctly, only without the page numbers of the table
    #: of contents.
    update_fields_on_open: bool = True
    #: What Word's ``\t`` switch (``REF \n \t``, which leaves the words of a number out) is taken to do when a
    #: cross-reference is built from fields (docs/style-templates.md, "DOCX"). ``off``: never used, so a reference that
    #: needs it is fixed text. ``documented``: only where Microsoft's documentation says what Word returns (words before the first counter
    #: and after the last are left out, a delimiter between counters stays). ``guess``: also where Word is expected to do
    #: what it is not documented to (a period after the letters that lead a number: ``No. 1``, ``Čl. 1``, and words between
    #: counters); to be checked in Word.
    reference_text_switch: Literal["off", "documented", "guess"] = "documented"


@dataclass(frozen=True, slots=True)
class Html:
    max_width: str = css_field("max-width", "46rem")
    #: Appended to the generated stylesheet, the page's and the embedded one
    #: (``stylesheet(standalone=False)``), as written: it is not scoped there,
    #: so an override of a base rule applies in it only under ``.ld-document``.
    #: Raw CSS, so trusted configuration: it may not contain ``</style``, and an
    #: untrusted style may not set it (``load_style(trusted=False)``).
    extra_css: str = css_field("css", "")


@dataclass(frozen=True, slots=True)
class TextFormat:
    """The type of one element (``elements.*``): unset (None) keeps what
    the writers draw by default, so a style changes only what it sets."""

    font_family: str | None = css_field("font-family", None)
    #: A length. ``em`` is the size of the text around the element: in DOCX the body's, in HTML that of
    #: the element it is in (a table in a list item of ``0.8em`` is 0.64em), so ``pt`` reads alike in both.
    font_size: str | None = css_field("length", None)
    color: str | None = css_field("color", None)


@dataclass(frozen=True, slots=True)
class QuoteFormat:
    """Quotes: their type, line height, the space above and below, and the
    indent of their text (``em`` lengths are the quote's own font size)."""

    font_family: str | None = css_field("font-family", None)
    font_size: str | None = css_field("length", None)
    color: str | None = css_field("color", None)
    line_height: str | None = css_field("line-height", None)
    space_before: str | None = css_field("length", None)
    space_after: str | None = css_field("length", None)
    indent: str | None = css_field("length", None)


@dataclass(frozen=True, slots=True)
class ListFormat:
    """Lists: their type, line height, and the space after each item (their
    indents are the numbering's)."""

    font_family: str | None = css_field("font-family", None)
    font_size: str | None = css_field("length", None)
    color: str | None = css_field("color", None)
    line_height: str | None = css_field("line-height", None)
    item_spacing: str | None = css_field("length", None)


@dataclass(frozen=True, slots=True)
class Elements:
    """Typography of single elements, read by the HTML and DOCX writers
    (docs/style-templates.md, "Elements"); the plain-text writer has none."""

    quote: QuoteFormat = field(default_factory=QuoteFormat)
    list: ListFormat = field(default_factory=ListFormat)
    #: Table cells.
    table: TextFormat = field(default_factory=TextFormat)
    #: The parties in the title block: side labels, names and details.
    parties: TextFormat = field(default_factory=TextFormat)
    signatures: TextFormat = field(default_factory=TextFormat)
    #: The defining occurrence of a term (``"Fee" {{def: fee}}``); ``definitions.style`` still sets its emphasis.
    defined_term: TextFormat = field(default_factory=TextFormat)


def _default_headings() -> dict[int, HeadingStyle]:
    return {
        1: HeadingStyle(size="1.15em", transform="uppercase"),
        2: HeadingStyle(size="1em"),
        3: HeadingStyle(size="1em", weight="600", italic=True),
        4: HeadingStyle(size="1em", weight="600", italic=True),
        5: HeadingStyle(size="1em", weight="400", italic=True),
    }


@dataclass(frozen=True, slots=True)
class Style:
    """A complete, validated style template."""

    version: int = 1
    name: str = "default"
    #: The template this one builds on; resolved by the loader.
    extends: str | None = None
    #: The formatting locale (§10.1), e.g. ``en-US`` or ``cs-CZ``: the region
    #: and the format within the document's ``language``. One of another language
    #: is not used, and ``None`` is the ``language`` alone.
    locale: str | None = None
    numbering: Numbering = field(default_factory=Numbering)
    enumeration: Enumeration = field(default_factory=Enumeration)
    paragraphs: Paragraphs = field(default_factory=Paragraphs)
    references: References = field(default_factory=References)
    definitions: Definitions = field(default_factory=Definitions)
    values: Values = field(default_factory=Values)
    placeholders: Placeholders = field(default_factory=Placeholders)
    title_block: TitleBlock = field(default_factory=TitleBlock)
    contents: Contents = field(default_factory=Contents)
    attachments: Attachments = field(default_factory=Attachments)
    signatures: Signatures = field(default_factory=Signatures)
    template_view: TemplateView = field(default_factory=TemplateView)
    labels: Labels = field(default_factory=Labels)
    typography: Typography = field(default_factory=Typography)
    headings: dict[int, HeadingStyle] = field(default_factory=_default_headings)
    page: Page = field(default_factory=Page)
    elements: Elements = field(default_factory=Elements)
    html: Html = field(default_factory=Html)
    docx: Docx = field(default_factory=Docx)


# ---------------------------------------------------------------------------
# Text templates
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TemplateFields:
    """The ``{field}`` names a text template setting accepts and requires.

    Only identifier-shaped braces (``{n}``, ``{designation}``) are fields; any
    other braces (``{}``, ``{1}``, ``{a b}``) are literal text, as the
    resolver keeps them. ``why`` says what a required field is for, in the
    message about a template that leaves it out. ``empty_falls_back`` marks
    a setting the resolver replaces with the bare field when it is empty
    (``labels.condition or "{condition}"``), so an empty template is not
    missing its required field: it shows the condition as written."""

    accepted: frozenset[str] = frozenset()
    required: frozenset[str] = frozenset()
    why: str = ""
    empty_falls_back: bool = False
    #: Groups of fields of which the template must contain at least one each
    #: (``{question}`` or ``{condition}``), with ``why``.
    required_any: tuple[frozenset[str], ...] = ()


#: The designation-building settings are read in :mod:`..resolve.numbering`
#: (``fill``) and :mod:`..resolve.resolver`. A heading's ``label`` sees its own
#: counter and its designation; its ``ref`` is one piece of a designation, so
#: it sees only the counter.
HEADING_LABEL = TemplateFields(frozenset({"n", "path"}))
HEADING_REF = TemplateFields(frozenset({"n"}), frozenset({"n"}), "each level must tell its sections apart (§13.3)")
#: List items and paragraphs also see the containing section's designation.
ITEM_LABEL = TemplateFields(frozenset({"n", "path", "section"}))
ITEM_REF = TemplateFields(frozenset({"n", "section"}), frozenset({"n"}), "each item must tell itself apart (§13.3)")
#: A running header or footer sees the page counters and the document's title,
#: version and date; it requires nothing, as an empty one shows nothing.
PAGE_TEXT = TemplateFields(frozenset({"page", "pages", "title", "version", "date"}))
REFERENCE_FORMAT = TemplateFields(
    frozenset({"designation"}), frozenset({"designation"}), "every reference would read the same (§13.3)"
)
SCOPED_REFERENCE = TemplateFields(
    frozenset({"scope", "reference"}), frozenset({"scope", "reference"}),
    "a reference into another file must say which file and where in it (§13.3)"
)
#: Labels are plain words, except for those that carry a value.
LABEL_FIELDS: dict[str, TemplateFields] = {
    "condition": TemplateFields(
        frozenset({"condition"}), frozenset({"condition"}), "a conditional unit's condition must be shown (§T8)",
        empty_falls_back=True,  # Resolver._condition: ``self.labels.condition or "{condition}"``
    ),
}
_SHOWS_QUESTION = frozenset({"question", "condition"})
_SHOWS_ANSWER = frozenset({"answer", "condition"})
_CONDITION_WHY = "a conditional unit's condition must be shown (§T8)"
#: One shape of condition each (``q``, ``!q``, ``q:v``, ``!q:v``): it must name the question, and the
#: choice ones the answer, or show the condition as written. An empty one shows the bare condition
#: (``Resolver._condition``), as ``labels.condition`` does.
for _name, _answer in (("condition_true", False), ("condition_false", False),
                       ("condition_is", True), ("condition_is_not", True)):
    LABEL_FIELDS[_name] = TemplateFields(
        frozenset({"question", "condition", *(("answer",) if _answer else ())}), why=_CONDITION_WHY,
        empty_falls_back=True, required_any=(_SHOWS_QUESTION, *((_SHOWS_ANSWER,) if _answer else ())))
del _name, _answer

#: The fields of ``placeholders.blank``; any other braces in it are text, so
#: a blank written as ``{TBD}`` keeps rendering as written.
BLANK_FIELDS = frozenset({"id", "name", "prompt"})
_BLANK_FIELD_RE = re.compile(r"\{(" + "|".join(sorted(BLANK_FIELDS)) + r")\}")


def blank_has_fields(template: str) -> bool:
    """Whether the blank *template* (``placeholders.blank``) labels each blank."""
    return _BLANK_FIELD_RE.search(template) is not None


def fill_blank(template: str, values: dict[str, str]) -> str:
    """*template* with its :data:`BLANK_FIELDS` filled, in one pass (a value
    holding ``{name}`` is not filled again)."""
    return _BLANK_FIELD_RE.sub(lambda match: values[match.group(1)], template)


def section_qualified(level: LevelFormat) -> bool:
    """Whether *level*, of first-level items or of paragraphs, numbers them with the number of their section, "5.1"
    (§13.2): ``{section}``, or ``{path}`` with a reference that follows the section's number after a period."""
    return "{section}" in level.label or "{path}" in level.label and level.ref.startswith(".")


def qualified_items(enumeration: Enumeration) -> LevelFormat | None:
    """The format of section-qualified first-level list items, None when *enumeration* has none."""
    return enumeration.levels[0] if enumeration.levels and section_qualified(enumeration.levels[0]) else None


def enumeration_levels(enumeration: Enumeration) -> tuple[LevelFormat, ...]:
    """The formats lists take in turn by nesting depth, without a section-qualified first one; the default ones
    where *enumeration* has none left."""
    levels = enumeration.levels[1:] if qualified_items(enumeration) else enumeration.levels
    return levels or Enumeration().levels


def _unused(fields: TemplateFields) -> TemplateFields:
    """*fields* for a setting the style does not use: a typo is still a typo,
    but nothing is missing from a setting nothing reads."""
    return replace(fields, required=frozenset(), required_any=(), why="")


def template_settings(style: Style) -> Iterator[tuple[str, str, TemplateFields]]:
    """Every text template setting of *style* that has been set and substitutes
    fields, as ``(key path, template, fields)``. A label left unset (``None``)
    takes a built-in one, which is correct by construction. A plain label
    (``labels.*`` but those of a condition) substitutes
    nothing, so braces in it are text and it is not listed.

    A ``ref`` that is not in use does not have to tell its units apart: the
    heading levels' under ``numbering.scheme: none`` (a reference shows the
    heading text, §13.3), the item levels' when lists are not enumerated
    (``enumeration.enabled: false`` and ``ordered: renumber``, where a list
    that a reference needs enumerated takes the default formats), the
    paragraph's unless ``paragraphs.numbered``. Their fields are still checked
    for typos."""
    numbered = style.numbering.scheme != "none"
    enumerated = style.enumeration.levels_used
    for name, kind_label, kind_ref, in_use in (
        ("numbering", HEADING_LABEL, HEADING_REF, numbered),
        ("enumeration", ITEM_LABEL, ITEM_REF, enumerated),
    ):
        for index, level in enumerate(getattr(style, name).levels):
            yield f"{name}.levels[{index}].label", level.label, kind_label
            yield f"{name}.levels[{index}].ref", level.ref, kind_ref if in_use else _unused(kind_ref)
    yield "paragraphs.format.label", style.paragraphs.format.label, ITEM_LABEL
    yield ("paragraphs.format.ref", style.paragraphs.format.ref,
           ITEM_REF if style.paragraphs.numbered else _unused(ITEM_REF))
    yield "references.format", style.references.format, REFERENCE_FORMAT
    yield "references.scoped", style.references.scoped, SCOPED_REFERENCE
    for part in ("header", "footer"):
        for side in ("left", "center", "right"):
            yield f"page.{part}.{side}", getattr(getattr(style.page, part), side), PAGE_TEXT
    for item in fields(Labels):
        template = getattr(style.labels, item.name)
        if template is not None and item.name in LABEL_FIELDS:
            yield f"labels.{item.name}", template, LABEL_FIELDS[item.name]
