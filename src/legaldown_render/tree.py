"""The render tree: a format-neutral tree of blocks and inlines.

The build stage (:mod:`.build`) produces the tree with **source** inline
nodes — :class:`DirectiveSource` and :class:`DefinitionSource` — that still
carry LegalDown semantics. The resolve stage (:mod:`.resolve`) replaces every
one of them with a **resolved** node that holds only display text and link
targets, and fills in numbers, labels, and anchors. Writers accept only the
resolved tree (docs/decisions/0003): :func:`assert_resolved` rejects a tree
that still holds a source node.

All nodes are frozen; stages build new trees rather than mutate.

This module is public: the names in ``__all__`` are the tree a host reads
from :attr:`~legaldown_render.RenderResult.tree`, for instance to write its
own output format. What may change between releases is in
``docs/render-tree.md``. The source nodes, ``Inline`` (which holds them) and
the traversal helpers not in ``__all__`` are internal.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import Literal

from legaldown.syntax import Directive

from .errors import InternalError
from .style.model import LevelFormat

__all__ = [
    # The document
    "RenderTree",
    "NumberingFormats",
    "LevelFormat",
    "ContentsEntry",
    "SideInfo",
    "PartyInfo",
    "AttachmentPart",
    "SignatureParty",
    # Blocks
    "Block",
    "Section",
    "Paragraph",
    "List",
    "ListItem",
    "ListFamily",
    "Quote",
    "DraftingNote",
    "CodeBlock",
    "Table",
    "Rule",
    # Inlines
    "ResolvedInline",
    "Text",
    "SoftBreak",
    "HardBreak",
    "Emphasis",
    "Strong",
    "Code",
    "Link",
    "Image",
    "CrossRef",
    "TermRef",
    "DefinedTerm",
    "Value",
    "Blank",
    "Choice",
    "FailureMarker",
    # Helpers
    "assert_resolved",
    "is_resolved",
    "iter_inlines",
    "iter_tree_inlines",
    "plain_text",
    "has_visible_content",
    "image_text",
    "tree_anchors",
]

# ---------------------------------------------------------------------------
# Inlines
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Text:
    text: str


@dataclass(frozen=True, slots=True)
class SoftBreak:
    """A line break in the source that is not a hard break."""


@dataclass(frozen=True, slots=True)
class HardBreak:
    pass


@dataclass(frozen=True, slots=True)
class Emphasis:
    children: tuple[Inline, ...]


@dataclass(frozen=True, slots=True)
class Strong:
    children: tuple[Inline, ...]


@dataclass(frozen=True, slots=True)
class Code:
    text: str


@dataclass(frozen=True, slots=True)
class Link:
    href: str
    children: tuple[Inline, ...]
    #: The link's title, which may hold directives like any other text.
    title: tuple[Inline, ...] = ()


@dataclass(frozen=True, slots=True)
class Image:
    #: The path of the file as written (§2.3), not percent-encoded: ``urls.file_address`` makes the address.
    src: str
    #: The alt text, which may hold directives like any other text.
    children: tuple[Inline, ...]
    title: tuple[Inline, ...] = ()


# Source inlines (build stage only) -----------------------------------------


@dataclass(frozen=True, slots=True)
class DirectiveSource:
    """A directive as lexed by ``legaldown.syntax``, not yet resolved."""

    directive: Directive


@dataclass(frozen=True, slots=True)
class DefinitionSource:
    """``"Term" {{def: id}}``: the quoted term and its anchor (§7.2). The
    term's own inline content is in ``children``; ``opening`` and ``closing``
    are the quotation marks with the spacing written inside them."""

    directive: Directive
    children: tuple[Inline, ...]
    term: str
    opening: str = ""
    closing: str = ""


# Resolved inlines -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CrossRef:
    """A resolved ``{{ref:}}``: display text and the output anchor it links to.

    ``target_unit`` and ``section_unit`` name the units the reference points
    at (see :class:`Section`), for a writer that builds the
    reference from the numbers instead of using ``text``:

    * ``target_unit`` is the unit the identifier is on: a section, a list item
      or a numbered paragraph. When alternatives share the identifier
      (§T4), it is the **first** of them, the one that keeps the anchor, as
      ``target`` does.
    * ``section_unit`` is the section that qualifies the designation: the
      section holding the item or paragraph, and for a section target the
      target itself (so it equals ``target_unit``).
    * Under the ``none`` scheme (§13.3) both are set as above: ``text`` is the
      section's heading text with the item or paragraph piece after it, so
      the section's number is ``None`` and its title is what the designation
      starts from.

    Both are ``None`` in a copy that no longer links (:func:`unlinked`, as in
    the table of contents), which names no unit. A reference that does
    not resolve is a :class:`FailureMarker`, not a ``CrossRef``: one to
    nothing, to a paragraph the style does not number (``ref-not-enumerated``)
    or to an attachment id (§5.6);
    ``{{attach:}}`` is a :class:`Value` of kind ``attach``, whose ``href`` is
    ``"#"`` and the attachment's anchor.
    """

    text: str
    target: str
    target_unit: str | None = None
    section_unit: str | None = None
    #: What ``text`` holds before and after the reference proper when its target is in another file, which is numbered
    #: on its own (``references.scoped``, §13.3): "" and " (Schedule A: Services)". Empty for any other reference.
    before: str = ""
    after: str = ""

    @property
    def reference(self) -> str:
        """``text`` without :attr:`before` and :attr:`after`: the reference as it reads within its target's file."""
        return self.text[len(self.before):len(self.text) - len(self.after)]


@dataclass(frozen=True, slots=True)
class TermRef:
    """A resolved ``{{term:}}``. ``target`` is ``None`` when the definition is
    known but not in this document's body (e.g. imported by an amendment)."""

    text: str
    target: str | None
    style: str


@dataclass(frozen=True, slots=True)
class DefinedTerm:
    """The defining occurrence of a term, with its anchor."""

    children: tuple[Inline, ...]
    anchor: str | None
    style: str
    #: False for a copy shown elsewhere, such as in the table of contents:
    #: it looks the same but does not define the term.
    defining: bool = True


@dataclass(frozen=True, slots=True)
class Value:
    """A formatted value or name: ``kind`` is the directive name
    (date, money, duration, text, party, attach). ``href`` is only of
    an ``attach``: ``"#"`` and the attachment's anchor."""

    kind: str
    text: str
    href: str | None = None


@dataclass(frozen=True, slots=True)
class Blank:
    """A fillable placeholder (§10.7, §13.5)."""

    id: str
    text: str
    prompt: str = ""


@dataclass(frozen=True, slots=True)
class Choice:
    """A ``{{choose:}}`` in the template view (§T8): every phrase, in the
    order written."""

    question: str
    options: tuple[str, ...]
    separator: str


@dataclass(frozen=True, slots=True)
class FailureMarker:
    """A bracketed failure marker such as ``[BROKEN REF: id]`` (§13.5), or that of a file or an image that was not
    read, ``[NOT PROCESSED: include path]`` (§17.2)."""

    text: str


#: The inlines of a resolved tree: every inline a writer can meet, and so every
#: inline of :attr:`~legaldown_render.RenderResult.tree`. The fields are
#: annotated with ``Inline``, the build stage's union, which also holds the two
#: source nodes; a resolved tree never does (:func:`assert_resolved`).
ResolvedInline = (
    Text | SoftBreak | HardBreak | Emphasis | Strong | Code | Link | Image
    | CrossRef | TermRef | DefinedTerm | Value | Blank | Choice | FailureMarker
)

#: Every inline, the source nodes of the build stage included (internal).
Inline = ResolvedInline | DirectiveSource | DefinitionSource

SOURCE_INLINES = (DirectiveSource, DefinitionSource)

# ---------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Paragraph:
    inlines: tuple[Inline, ...]
    #: From the paragraph's marker (§5.7, §T3), as written.
    anchor_id: str = ""
    condition: str = ""
    #: True for a top-level paragraph in a section (numbered when the style
    #: numbers paragraphs).
    top_level: bool = False
    # Filled in by the resolve stage:
    label: str | None = None
    anchor: str | None = None
    condition_label: str | None = None
    #: The numbering of a top-level paragraph of a section (see Section):
    #: its unit id, counter value (None when the style does not number
    #: paragraphs), the section's unit, and the first alternative it shares
    #: its number with. Alternatives are the section's top-level paragraphs
    #: only: a list or table between two of them does not separate them.
    #: Other paragraphs are not units: all four are None.
    unit: str | None = None
    number: int | None = None
    parent_unit: str | None = None
    shares_number_with: str | None = None
    #: The format it is numbered in (:attr:`List.format`), None when it is not
    #: numbered. A section with subsections numbers its paragraphs otherwise
    #: than one without (§13.2).
    format: LevelFormat | None = None
    #: Its first line in the document's file, counted from 1 (§16.9), which the
    #: renderer's diagnostics name; None when the document has no source to
    #: name a line of. Not part of equality: the same content is equal
    #: wherever it stood. A block inside a list item or a quote has the item's
    #: or the quote's line: the validator addresses nothing deeper.
    line: int | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class ListItem:
    blocks: tuple[Block, ...]
    anchor_id: str = ""
    condition: str = ""
    label: str | None = None
    anchor: str | None = None
    condition_label: str | None = None
    #: The item's numbering (see Section): its unit id, counter value (None in
    #: a list that is not enumerated), the unit its designation is built on (for
    #: an item of a list that is not nested in an item, the numbered paragraph
    #: or the section the list belongs to, §13.3; the enclosing item for a nested
    #: one; None before a part's first heading), and the first alternative
    #: it shares its number with. The counter value does not always start at 1
    #: in a list: see :class:`List`. An item of a list in a quote has a unit id
    #: and no number; its ``label`` is the one the source writes (§8.4).
    unit: str | None = None
    number: int | None = None
    parent_unit: str | None = None
    shares_number_with: str | None = None
    #: The item's marker line (see Paragraph.line).
    line: int | None = field(default=None, compare=False)


#: How a list's items are numbered (§13.2): ``renumber``, an ordered list
#: counted 1., 2., ... whatever its source says; ``enumerated``, items counted
#: in the format of their level (``enumeration.levels``); ``written``, an ordered
#: list in a block quote, whose items keep the numbers of the source (§8.4);
#: ``bullet``, no numbers.
ListFamily = Literal["renumber", "enumerated", "written", "bullet"]


@dataclass(frozen=True, slots=True)
class List:
    ordered: bool
    items: tuple[ListItem, ...]
    #: Set by the resolve stage: whether items carry labels.
    enumerated: bool = False
    #: Set by the resolve stage: which numbering the list is under. It is
    #: ``bullet`` exactly when ``enumerated`` is False.
    family: ListFamily = "bullet"
    #: Set by the resolve stage: the nesting depth, from 0 for a list that is
    #: not inside an item. The level its format is taken from also depends on
    #: the section (§13.2): use :attr:`format`, not the depth, to number it.
    #: Where a list nests, follow ``parent_unit``.
    depth: int = 0
    #: Set by the resolve stage, for ``enumerated``: its place in the sequence of formats, ``formats.enumerated``
    #: counted from 0 and begun again after the last; -1 for ``formats.qualified``.
    level: int = 0
    #: Set by the resolve stage: the format its items are numbered in (the
    #: counter, ``label`` and ``ref`` templates of §13.2), None for ``bullet``
    #: and ``written``.
    format: LevelFormat | None = None
    #: True for a list inside a block quote, which is reproduced as written.
    quoted: bool = False

    @property
    def start(self) -> int | None:
        """The number of the first item (``items[0].number``), None when the
        items have none. It is 1 unless the items are numbered through the whole
        section ("5.1", "5.2", ...: ``NumberingFormats.qualified``), where a
        second list goes on from the first. A list has no id of its own: name it by
        ``items[0].unit``."""
        return self.items[0].number if self.items else None


@dataclass(frozen=True, slots=True)
class Quote:
    blocks: tuple[Block, ...]
    #: Its first line (see Paragraph.line); the blocks inside it have it too.
    line: int | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class DraftingNote:
    """A ``> [!DRAFTING]`` block quote (§T6)."""

    blocks: tuple[Block, ...]
    label: str | None = None
    #: Its first line (see Paragraph.line); the blocks inside it have it too.
    line: int | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class CodeBlock:
    text: str
    info: str = ""
    #: Its first line (see Paragraph.line).
    line: int | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Table:
    header: tuple[tuple[Inline, ...], ...]
    rows: tuple[tuple[tuple[Inline, ...], ...], ...]
    #: Per column: "left", "center", "right", or "".
    align: tuple[str, ...]
    #: Its first line (see Paragraph.line); every cell has it too.
    line: int | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class Rule:
    pass


Block = Paragraph | List | Quote | DraftingNote | CodeBlock | Table | Rule

# ---------------------------------------------------------------------------
# Document
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Section:
    """One heading and the blocks up to the next heading. Sections are kept
    flat, in document order; ``level`` gives the hierarchy.

    **Unit numbering.** The resolve stage names the numbered units of the
    document (sections, list items, and the top-level paragraphs of a section)
    so that a writer can follow the structure behind the numbers without
    working out a rule of §13 again. Four fields, the same on :class:`Section`,
    :class:`ListItem` and :class:`Paragraph`:

    * ``unit``: an id that is unique in the document and the same on every
      render of it: ``s<k>`` for the k-th section (from 1), ``u<k>`` for the
      k-th item or paragraph in document order (the preamble first). It is not
      the anchor (which alternatives share and some units lack) and carries no
      meaning beyond identity.
    * ``number``: the unit's own counter value, the one :attr:`RenderTree.formats`
      writes with the unit's counter style: the last part of a section's number
      ("2.1" gives 1), the position of an item in its list, of a paragraph in its
      section. ``None`` for a unit that is not numbered: any section under the
      ``none`` scheme, an item of a list that is not enumerated, a paragraph
      when the style does not number paragraphs.
    * ``parent_unit``: the unit whose designation this one's is built on: for a
      section the nearest section above it with a smaller ``level`` (a skipped
      level counts as 1 and is not a unit, yet that 1 is part of every
      designation below it, and so of the ``{section}`` of an item or paragraph
      there); for a paragraph, the section; for an item of a list that is not
      inside an item, the last numbered paragraph before the list in the same
      section, else the section (always the section where the item's number is
      section-qualified); for a nested item, the item it is nested in. None
      where that would be a section and the unit stands before the first heading.
    * ``shares_number_with``: for a later alternative that shares its number
      (§T8, §T4) the unit of the **first** unit that has that number, else
      None. Items and paragraphs share when they have the same identifier and a
      presence that excludes that of every unit already holding the number;
      sections share by number (the validator's): the subsections of a later
      alternative section repeat the numbers of the earlier one's, whatever
      their identifiers. It is set only on a numbered unit; the first
      alternative is a unit like any other, and each alternative has a
      ``unit`` of its own.
    """

    #: The heading's level as written; after resolution, how many parts
    #: its number has (1 for "2", 2 for "2.1"), clamped to 1-5.
    level: int
    title: tuple[Inline, ...]
    #: The identifier the validator resolved (explicit, or generated by §5.3).
    identifier: str
    condition: str
    blocks: tuple[Block, ...]
    # Filled in by the resolve stage:
    label: str | None = None
    designation: str | None = None
    anchor: str | None = None
    condition_label: str | None = None
    unit: str | None = None
    number: int | None = None
    parent_unit: str | None = None
    shares_number_with: str | None = None
    #: The heading's first line (see Paragraph.line).
    line: int | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class PartyInfo:
    name: tuple[Inline, ...]
    #: (label, value) rows: identification, date of birth, address, and
    #: one row per representative.
    details: tuple[tuple[str, tuple[Inline, ...]], ...]


@dataclass(frozen=True, slots=True)
class SideInfo:
    """A group of the parties block (§3.3): the parties whose ``side`` is the same text."""

    #: The ``side``; empty for a party without one, which is a group of its own.
    label: tuple[Inline, ...]
    parties: tuple[PartyInfo, ...]


@dataclass(frozen=True, slots=True)
class AttachmentPart:
    """An attachment, after the body (§13.8): its title, and its content when it is a LegalDown file that was read
    (``RenderOptions.resolve``); a LegalDown file that was not read has a :class:`FailureMarker` in its
    :attr:`preamble` (§17.2). A file of another format is a slip sheet: its title, and its name."""

    id: str
    title: tuple[Inline, ...]
    #: The name of the file, the last part of its path, for a slip sheet; empty for a LegalDown file.
    file: str
    anchor: str | None
    condition_label: str | None = None
    #: The content, laid out as the document's own: the blocks before the first heading, and the sections, whose
    #: levels and numbers start at 1 again.
    preamble: tuple[Block, ...] = ()
    sections: tuple[Section, ...] = ()


@dataclass(frozen=True, slots=True)
class SignatureParty:
    #: Its group's ``side`` (§3.3), empty when it has none.
    side: tuple[Inline, ...]
    name: tuple[Inline, ...]
    #: (name, title) per representative; empty when none are declared.
    signatories: tuple[tuple[tuple[Inline, ...], tuple[Inline, ...]], ...]


@dataclass(frozen=True, slots=True)
class ContentsEntry:
    """One line of the table of contents: a section, the attachments
    heading, an attachment, or a section of one. Its title reads as in the body, without the
    body's links and anchors (see :func:`unlinked`)."""

    level: int
    label: str | None
    title: tuple[Inline, ...]
    anchor: str | None
    condition_label: str | None = None
    #: The section's :attr:`Section.unit` for an entry that lists a section, so that a writer keys the entry on the
    #: unit and does not count positions; None for the attachments heading and for an attachment.
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class NumberingFormats:
    """The numbering formats in effect, after the style is resolved (§13.1,
    §13.2): the same :class:`~legaldown_render.style.model.LevelFormat` the
    resolver wrote the labels and designations with, so that a writer builds
    its own numbering from the same templates.

    A level's ``counter`` styles its number, ``label`` is what shows next to the
    unit, ``ref`` is its piece of a designation. ``{n}`` is the unit's own
    number, ``{path}`` the designation up to and including the unit, and
    ``{section}`` (items and paragraphs) the designation of the enclosing section
    (nothing for a preamble item, and a ``.`` right after it goes too). A
    designation is the parent's designation followed by the unit's ``ref``
    filled in; under the ``none`` scheme the heading text stands in for a
    section's designation and a space goes before the piece.
    """

    #: The heading scheme: ``decimal``, ``legal-outline``, ``mixed`` or ``none``.
    scheme: str = "decimal"
    #: One format per heading level, 1 to 5 (§4.1); empty under the ``none``
    #: scheme, where headings are not numbered. The n-th part of a section's
    #: number takes the n-th format.
    headings: tuple[LevelFormat, ...] = ()
    #: The formats of ``enumerated`` lists, which a list takes in turn, each a
    #: level deeper than the one around it, and after the last the first again.
    #: The first level takes the first, or, under the ``mixed`` scheme, the one
    #: after its section's heading (§13.2). :attr:`List.format` is the result.
    enumerated: tuple[LevelFormat, ...] = ()
    #: The format of the first-level items of a section that are numbered
    #: with the section's number, "5.1", through the whole section (§13.2); None
    #: when the style does not. A section with subsections, and the preamble,
    #: use :attr:`enumerated` instead.
    qualified: LevelFormat | None = None
    #: The format of every ``renumber`` list, at any depth; None when ordered
    #: lists are enumerated (``enumeration.ordered: enumerate``).
    renumber: LevelFormat | None = None
    #: The format of a section's top-level paragraphs; None when the style does
    #: not number them. :attr:`Paragraph.format` is the one a paragraph has.
    paragraphs: LevelFormat | None = None
    #: What a reference shows around the designation (``references.format``,
    #: with ``{designation}`` for it).
    reference: str = "{designation}"


@dataclass(frozen=True, slots=True)
class RenderTree:
    """The whole document. Built with source inlines; resolved in place of
    them by :mod:`.resolve`."""

    title: tuple[Inline, ...]
    subtitle: tuple[Inline, ...]
    language: str
    preamble: tuple[Block, ...]
    sections: tuple[Section, ...]
    #: True when the document declares ``questions`` or uses template
    #: constructs, so it renders as a template view (§T8).
    is_template: bool = False
    # Filled in by the resolve stage:
    locale: str = ""
    header: tuple[tuple[str, tuple[Inline, ...]], ...] = ()
    sides: tuple[SideInfo, ...] = ()
    attachments: tuple[AttachmentPart, ...] = ()
    attachments_label: str = ""
    signatures: tuple[SignatureParty, ...] = ()
    signature_labels: dict[str, str] = field(default_factory=dict)
    #: The table of contents; empty unless the style enables it.
    contents: tuple[ContentsEntry, ...] = ()
    contents_label: str = ""
    #: The attachments heading's anchor, when there are attachments.
    attachments_anchor: str = ""
    #: Between a generated label and its value ("Name: ..."), per language.
    colon: str = ": "
    #: The numbering formats the labels and designations were made with.
    formats: NumberingFormats = NumberingFormats()
    #: The frontmatter's ``version`` and ``effective_date`` as plain text, two fields
    #: the specification gives no meaning (§3.7), exactly as the title block shows
    #: them where a style asks for them (a valid date formatted for the locale): the
    #: running header and footer of a paged format use them too. Empty when absent.
    version: str = ""
    effective_date: str = ""


# ---------------------------------------------------------------------------
# Traversal
# ---------------------------------------------------------------------------


def iter_inlines(inlines: tuple[Inline, ...]) -> Iterator[Inline]:
    """Every inline in *inlines*, depth first."""
    for inline in inlines:
        yield inline
        for nested in (getattr(inline, "children", None), getattr(inline, "title", None)):
            if isinstance(nested, tuple):
                yield from iter_inlines(nested)


def iter_block_inlines(block: Block) -> Iterator[Inline]:
    """Every inline inside *block*, depth first."""
    for inline, _ in iter_located_block_inlines(block):
        yield inline


def iter_located_block_inlines(block: Block, line: int | None = None) -> Iterator[tuple[Inline, int | None]]:
    """Every inline inside *block*, depth first, with the line of the unit
    holding it: that of the nearest enclosing node that has one, else *line*."""
    line = getattr(block, "line", None) or line
    match block:
        case Paragraph(inlines=inlines):
            yield from ((inline, line) for inline in iter_inlines(inlines))
        case List(items=items):
            for item in items:
                for child in item.blocks:
                    yield from iter_located_block_inlines(child, item.line or line)
        case Quote(blocks=blocks) | DraftingNote(blocks=blocks):
            for child in blocks:
                yield from iter_located_block_inlines(child, line)
        case Table(header=header, rows=rows):
            for cell in header:
                yield from ((inline, line) for inline in iter_inlines(cell))
            for row in rows:
                for cell in row:
                    yield from ((inline, line) for inline in iter_inlines(cell))


def iter_located_body_inlines(tree: RenderTree) -> Iterator[tuple[Inline, int | None]]:
    """Every inline in the document's body (the preamble, then each section's
    heading and blocks), with its line (:func:`iter_located_block_inlines`)."""
    yield from iter_located_inlines(tree.preamble, tree.sections)


def iter_located_attachment_inlines(tree: RenderTree) -> Iterator[tuple[Inline, int | None]]:
    """:func:`iter_located_body_inlines` for the content of the attachments, each line that of the attachment's own
    file."""
    for attachment in tree.attachments:
        yield from iter_located_inlines(attachment.preamble, attachment.sections)


def iter_located_inlines(preamble: tuple[Block, ...], sections: tuple[Section, ...]
                         ) -> Iterator[tuple[Inline, int | None]]:
    """Every inline of *preamble* and *sections*, with its line."""
    for block in preamble:
        yield from iter_located_block_inlines(block)
    for section in sections:
        yield from ((inline, section.line) for inline in iter_inlines(section.title))
        for block in section.blocks:
            yield from iter_located_block_inlines(block, section.line)


def all_sections(tree: RenderTree) -> Iterator[Section]:
    """Every section of the document: the body's, then each attachment's."""
    yield from tree.sections
    for attachment in tree.attachments:
        yield from attachment.sections


def iter_tree_inlines(tree: RenderTree) -> Iterator[Inline]:
    yield from iter_inlines(tree.title)
    yield from iter_inlines(tree.subtitle)
    yield from (inline for inline, _ in iter_located_body_inlines(tree))
    for _, value in tree.header:
        yield from iter_inlines(value)
    for side in tree.sides:
        yield from iter_inlines(side.label)
        for party in side.parties:
            yield from iter_inlines(party.name)
            for _, value in party.details:
                yield from iter_inlines(value)
    for attachment in tree.attachments:
        yield from iter_inlines(attachment.title)
        yield from (inline for inline, _ in iter_located_inlines(attachment.preamble, attachment.sections))
    for entry in tree.contents:
        yield from iter_inlines(entry.title)
    for signature in tree.signatures:
        yield from iter_inlines(signature.side)
        yield from iter_inlines(signature.name)
        for name, title in signature.signatories:
            yield from iter_inlines(name)
            yield from iter_inlines(title)


def map_inlines(inlines: tuple[Inline, ...], fn: Callable[[Inline], Inline]) -> tuple[Inline, ...]:
    """*inlines* with *fn* applied to every inline, innermost first."""
    out: list[Inline] = []
    for inline in inlines:
        children = getattr(inline, "children", None)
        if isinstance(children, tuple):
            inline = replace(inline, children=map_inlines(children, fn))
        title = getattr(inline, "title", None)
        if isinstance(title, tuple):
            inline = replace(inline, title=map_inlines(title, fn))
        out.append(fn(inline))
    return tuple(out)


def map_block_inlines(block: Block, fn: Callable[[Inline], Inline]) -> Block:
    """*block* with *fn* applied to every inline inside it."""
    match block:
        case Paragraph(inlines=inlines):
            return replace(block, inlines=map_inlines(inlines, fn))
        case List(items=items):
            return replace(block, items=tuple(
                replace(item, blocks=tuple(map_block_inlines(child, fn) for child in item.blocks)) for item in items))
        case Quote(blocks=blocks) | DraftingNote(blocks=blocks):
            return replace(block, blocks=tuple(map_block_inlines(child, fn) for child in blocks))
        case Table(header=header, rows=rows):
            return replace(block, header=tuple(map_inlines(cell, fn) for cell in header),
                           rows=tuple(tuple(map_inlines(cell, fn) for cell in row) for row in rows))
    return block


def map_tree_inlines(tree: RenderTree, fn: Callable[[Inline], Inline]) -> RenderTree:
    """*tree* with *fn* applied to every inline it holds, wherever it is."""
    def pair(value: tuple[Inline, ...]) -> tuple[Inline, ...]:
        return map_inlines(value, fn)

    def blocks(value: tuple[Block, ...]) -> tuple[Block, ...]:
        return tuple(map_block_inlines(block, fn) for block in value)

    def sections(value: tuple[Section, ...]) -> tuple[Section, ...]:
        return tuple(replace(section, title=pair(section.title), blocks=blocks(section.blocks)) for section in value)

    return replace(
        tree,
        title=pair(tree.title),
        subtitle=pair(tree.subtitle),
        preamble=blocks(tree.preamble),
        sections=sections(tree.sections),
        header=tuple((label, pair(value)) for label, value in tree.header),
        sides=tuple(replace(side, label=pair(side.label), parties=tuple(
            replace(party, name=pair(party.name),
                    details=tuple((label, pair(value)) for label, value in party.details))
            for party in side.parties)) for side in tree.sides),
        attachments=tuple(replace(attachment, title=pair(attachment.title), preamble=blocks(attachment.preamble),
                                  sections=sections(attachment.sections)) for attachment in tree.attachments),
        contents=tuple(replace(entry, title=pair(entry.title)) for entry in tree.contents),
        signatures=tuple(replace(signature, side=pair(signature.side), name=pair(signature.name),
                                 signatories=tuple((pair(name), pair(title)) for name, title in signature.signatories))
                         for signature in tree.signatures),
    )


def unlinked(inlines: tuple[Inline, ...]) -> tuple[Inline, ...]:
    """*inlines* as they read, without links or anchors: for text shown a
    second time, such as a heading in the table of contents, which links
    to the heading itself and must not repeat an anchor from the body."""
    out: list[Inline] = []
    for inline in inlines:
        match inline:
            case Link(children=children):
                out.extend(unlinked(children))
                continue
            case CrossRef():
                inline = CrossRef(inline.text, "")
            case TermRef():
                inline = replace(inline, target=None)
            case DefinedTerm():
                inline = replace(inline, anchor=None, defining=False)
            case Value():
                inline = replace(inline, href=None)
        children = getattr(inline, "children", None)
        if isinstance(children, tuple) and not isinstance(inline, Image):
            inline = replace(inline, children=unlinked(children))
        out.append(inline)
    return tuple(out)


def _first_source_inline(tree: RenderTree) -> Inline | None:
    return next((inline for inline in iter_tree_inlines(tree) if isinstance(inline, SOURCE_INLINES)), None)


def tree_anchors(tree: RenderTree) -> frozenset[str]:
    """Every output anchor of *tree*: of its sections, list items and
    paragraphs (wherever they are nested), defining terms, attachments and the
    attachments heading. They are the targets of its ``CrossRef`` and
    ``TermRef`` links and of an ``{{attach:}}`` value's ``#`` href."""
    found: set[str | None] = {tree.attachments_anchor}

    def blocks(items: tuple[Block, ...]) -> None:
        for block in items:
            match block:
                case Paragraph(anchor=anchor):
                    found.add(anchor)
                case List(items=list_items):
                    for item in list_items:
                        found.add(item.anchor)
                        blocks(item.blocks)
                case Quote(blocks=children) | DraftingNote(blocks=children):
                    blocks(children)

    blocks(tree.preamble)
    for attachment in tree.attachments:
        found.add(attachment.anchor)
        blocks(attachment.preamble)
    for section in all_sections(tree):
        found.add(section.anchor)
        blocks(section.blocks)
    found.update(inline.anchor for inline in iter_tree_inlines(tree) if isinstance(inline, DefinedTerm))
    return frozenset(anchor for anchor in found if anchor)


def is_resolved(tree: RenderTree) -> bool:
    """True if *tree* holds no source inline, so that every inline in it is a
    :data:`ResolvedInline`. A tree from :func:`~legaldown_render.render` always is."""
    return _first_source_inline(tree) is None


def assert_resolved(tree: RenderTree) -> None:
    """Raise :class:`~legaldown_render.InternalError` if *tree* still holds a
    source inline: a writer must never see LegalDown semantics
    (docs/decisions/0003). Every built-in writer's input passes this check; a
    host's writer can make the same one."""
    inline = _first_source_inline(tree)
    if inline is not None:
        raise InternalError(f"an unresolved {type(inline).__name__} reached a writer. This is a bug; "
                            "please report it with the document that triggers it.")


def plain_text(inlines: tuple[Inline, ...]) -> str:
    """The visible text of resolved *inlines*, without formatting."""
    parts: list[str] = []
    for inline in inlines:
        match inline:
            case Text(text=text) | Code(text=text) | CrossRef(text=text) | TermRef(text=text) \
                    | Value(text=text) | Blank(text=text) | FailureMarker(text=text):
                parts.append(text)
            case SoftBreak() | HardBreak():
                parts.append(" ")
            case Choice(options=options, separator=separator):
                parts.append("[" + separator.join(options) + "]")
            case DirectiveSource(directive=directive):
                parts.append(directive.source)
            case _ if getattr(inline, "children", None) is not None:
                parts.append(plain_text(inline.children))
    return "".join(parts)


def image_text(image: Image) -> tuple[Inline, ...]:
    """What stands for *image* in a format that shows none (§8.7): its alt text, else a marker with its path."""
    if plain_text(image.children).strip():
        return image.children
    path = image.src.strip()
    return (FailureMarker(f"[NOT PROCESSED: image {path}]" if path else "[NOT PROCESSED: image]"),)


def has_visible_content(inlines: tuple[Inline, ...]) -> bool:
    """True if resolved *inlines* show anything: text other than white space,
    or an image (which has a picture even when its alt text is empty)."""
    if plain_text(inlines).strip():
        return True
    return any(isinstance(inline, Image) or has_visible_content(getattr(inline, "children", None) or ())
               for inline in inlines)
