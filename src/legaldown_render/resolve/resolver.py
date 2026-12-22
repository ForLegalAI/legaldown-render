"""Stage 4: resolve the render tree (docs/architecture.md, docs/decisions/0003).

Resolution computes everything the specification leaves to render time and
writes it into the tree, so that writers only lay it out:

* **structure** — section numbers and designations (§13.1), list and
  paragraph labels (§13.2), and a collision-free output anchor for every
  section, item, paragraph, definition, and attachment (§5.6);
* **inlines** — every directive becomes display text: references (§13.3),
  terms (§13.4), field specs (§13.5), parties and sides (§3.6), attachments
  (§6.4), and the template view of ``{{choose:}}`` (§15.8). Anything that
  does not resolve becomes its bracketed failure marker (§11.5);
* **frontmatter** — the title block, attachment placeholders (§13.8), and
  signature blocks (§2.2).

The validator has already reported every document-level Error for the
failures shown here, so the resolver only adds the diagnostics that need a
style template or a renderer: ``ref-not-enumerated``, ``render-ref-ambiguous``,
and ``render-not-processed`` for constructs beyond the Rendering level (§17.5),
``render-link-refused`` for a link whose URL scheme is not one links may use
(§8.7), ``render-term-too-long`` for a term whose text is longer than a
``{{term:}}`` may show, ``render-term-limit`` for terms that refer to each other too deeply or too often
(or are nested too deeply inside one another's formatting), ``render-designation-cycle`` and
``render-designation-limit`` for headings that cannot be designated in full under the ``none`` scheme (§13.3),
``render-title-cycle`` and ``render-title-limit`` for the title of an attachment that is not shown in full where another
text shows it, and the two file-reference rules of §2.3, which the validator does not check yet:
``path-not-relative`` for a path with a URI scheme or an absolute one, and
``path-outside-root`` for one that leaves the document root, when a root is
configured. They apply to every file reference: an ``{{include:}}``,
``attachments[].file``, ``amends.file``, ``supersedes.file``, a ``translations``
value, and an image. The files are never read at this level; what the renderer
does with a path that fails is in :meth:`Resolver._reference`.

Every one of them names the file and the line it is at (§16.9): the first line
of the block, list item or heading being resolved, or the line of a frontmatter
key (``diagnostics.KeyLines``), tracked in :attr:`Resolver.line`. A finding in
a term's text is at the term's definition, since that is where the text is
worked out whatever reference asked for it first.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, replace
from itertools import accumulate
from typing import Any, NamedTuple, TypeVar
from urllib.parse import unquote

from legaldown import Amends, CustomField, Diagnostic, Document, Party, Representative, ValidationResult
from legaldown.grammar import (
    ALWAYS,
    DECISION_QUESTION_TYPES,
    IDENTIFIER_RE,
    KNOWN_CURRENCIES,
    VALID_PLACEHOLDER_TYPES,
    Presence,
    condition_problem,
    exclusive,
    is_positive_numeric,
    is_valid_iso_date,
    is_valid_money_amount,
    parse_condition,
    slugify_identifier,
)
from legaldown.syntax import Directive

from ..annexes import Annexes, shown
from ..build import MAX_NESTING, build_annex, plain_inlines
from ..diagnostics import KeyLines, covered_by, located, record
from ..errors import DocumentError
from ..style import Style, effective_labels
from ..style.model import LevelFormat, blank_has_fields, fill_blank
from ..tree import (
    AttachmentPart,
    Blank,
    Block,
    Choice,
    CodeBlock,
    ContentsEntry,
    CrossRef,
    DefinedTerm,
    DefinitionSource,
    DirectiveSource,
    DraftingNote,
    Emphasis,
    FailureMarker,
    Image,
    Inline,
    Link,
    List,
    ListFamily,
    ListItem,
    NumberingFormats,
    Paragraph,
    PartyInfo,
    Quote,
    RenderTree,
    Section,
    SideInfo,
    SignatureParty,
    Strong,
    Table,
    TermRef,
    Text,
    Value,
    iter_inlines,
    iter_located_block_inlines,
    iter_tree_inlines,
    map_tree_inlines,
    plain_text,
    unlinked,
)
from ..urls import file_reference_problem, is_empty_path, is_link_target, printable, rebased
from .numbering import RENUMBERED, extend, fill, format_counter, formats_of, heading_levels
from .values import DURATION_UNITS, Formatter

#: Definition anchors are prefixed with a character no identifier can hold,
#: so they can never collide with a section or item anchor (§5.6).
DEFINITION_ANCHOR_PREFIX = "def:"
#: What the renderer does with a file reference that fails §2.3 (the rest of
#: a message of ``path-not-relative`` or ``path-outside-root``). An attachment's
#: path is shown as the placeholder's text and is not linked to, wherever it is
#: reported from (the frontmatter, a ``{{attach:}}``), so that it is one message.
_NEVER_READ = "It is never read."
_ATTACHMENT_EFFECT = "It is shown as text, not linked to, and never read."

#: The attachments heading's anchor, with a colon for the same reason.
ATTACHMENTS_ANCHOR = "ld:attachments"

#: Markers for a directive that breaks the §11.2 grammar: it carries no
#: arguments, so its type's marker is shown without a value.
_MALFORMED = {
    "ref": "[BROKEN REF]",
    "term": "[UNDEFINED]",
    "date": "[INVALID DATE]",
    "money": "[INVALID AMOUNT]",
    "party": "[INVALID PARTY]",
    "side": "[INVALID SIDE]",
    "duration": "[INVALID DURATION]",
    "field": "[INVALID FIELD]",
    "placeholder": "[INVALID PLACEHOLDER]",
    "attach": "[UNKNOWN ATTACHMENT]",
    "choose": "[INVALID CHOICE]",
    "include": "[NOT PROCESSED: include]",
}


#: The longest plain text a ``{{term:}}`` may show, in characters. No real
#: defined term comes near it; one longer is a term that reads other terms
#: that read other terms (each reference repeating the text of the next, so a
#: short document can ask for a text of 2**n words), and its reference shows
#: the definition id instead (``render-term-too-long``). Checked as each term
#: text is built, so no text grows past the source plus the nested references
#: times this.
_MAX_TERM_TEXT = 1000

#: The most inline nodes resolved, in one document, inside a term text that is
#: worked out again (a second or later text of a term, for another set of open
#: terms: only terms that name each other cause these), nested ones included;
#: and the most terms open inside one another. Past either, a ``{{term:}}``
#: shows its label or definition id and the Warning ``render-term-limit`` is
#: reported. A term's first text costs nothing (it is bounded by the number of
#: terms), so this bounds the extra work cycles can cause to a small multiple of
#: the document, where k terms each naming all k would otherwise take time
#: exponential in k, and a long chain of terms would exhaust the stack. No real
#: document comes near them.
_MAX_TERM_WORK = 200_000
_MAX_TERM_DEPTH = 32

#: How many texts (one per different set of open terms around it) are kept for
#: one term, so that a pathological tangle of cycles cannot fill memory.
_TERM_TEXTS_PER_TERM = 32

#: How many titles of attachments are worked out inside one another (``Resolver._titled``): with the terms and headings that
#: may be open around them, as many as the Python stack has room for.
_MAX_TITLE_DEPTH = 16

#: The most work, in inline nodes and pieces of a title as written, thrown away in one document because a title has to be
#: worked out again (``Resolver._titled``). Past it what was cut short is kept, and ``render-title-limit`` says so: without
#: a limit the time grows with the square of the document, or worse. No real one comes near.
_MAX_TITLE_WORK = 100_000

#: ``Resolver._cut_at`` where nothing was cut short.
_UNCUT = 1 << 30

#: What a text that is shown in several places may depend on (``Resolver._depends``): the part of the document it is
#: read in, since a reference into another names that, and when it is read, since an identifier may name one unit under
#: one answer and another under the other.
_ON_PART, _ON_PRESENCE = 1, 2

#: The most inline levels (emphasis, links, a term's text, a heading read for a
#: reference) resolved inside one another where one unit is read inside another,
#: which is where the Python stack can run out: the builder allows 100 levels in
#: one block (``build.MAX_NESTING``), but terms read inside terms, and headings
#: read through the references in other headings, stack one block's levels on
#: another's. Counted from where the outermost open term began (or from the
#: start of the walk that works out designations, which has no block around
#: it): the levels a block already has where its first term opens are its own.
#: A ``{{term:}}`` met inside an open term, or while designations are worked
#: out, that is nested this deep shows its label or id (``render-term-limit``);
#: a heading this deep stops reading others (``render-designation-limit``).
#: The first term of a block opens however deep the block is nested, up to the
#: builder's limit.
_MAX_NEST = 60

#: Under the ``none`` scheme (§13.3) a section is designated by its heading with
#: the references in it resolved. The most headings read inside one another (a
#: heading that refers to a heading that refers to...), so that a long chain
#: does not exhaust the stack; and the longest designation: a heading that
#: reads longer once its references are resolved (``# H1 {{ref: h2}} {{ref:
#: h2}}`` down a chain would otherwise grow as 2**n) is designated by its text
#: without them, and a reference never shows more than this many characters.
_MAX_DESIGNATION_DEPTH = 32
_MAX_DESIGNATION_TEXT = 1000

_DESIGNATION_LIMIT = (
    f"Headings and the terms in them refer to each other too deeply or too often (more than "
    f"{_MAX_DESIGNATION_DEPTH} headings, or terms or formatting nested too far), or a heading reads longer than "
    f"{_MAX_DESIGNATION_TEXT} characters once its references are resolved; under the none scheme such a heading is "
    f"designated by its text as written, without the references in it."
)

#: What a reference can be resolved from: before the targets are known, only the
#: headings' own text; then, under the ``none`` scheme, the designations of the
#: headings that refer to each other being worked out; then everything (see
#: ``Resolver.run``).
_EARLY, _DESIGNATING, _FINAL = range(3)


class _Title(NamedTuple):
    """A title as it is shown elsewhere (see ``Resolver._titled``)."""

    #: The index of its attachment, None for the document's.
    attachment: int | None
    #: What references can be resolved from meanwhile (``Resolver._stage``).
    stage: int


class _TermText(NamedTuple):
    """A term's text, the terms it named, and those it was cut short at
    because an enclosing term had them open (see ``Resolver._while_open``)."""

    text: str
    seen: frozenset[str]
    cut: frozenset[str]
    #: Where it reads so (``Resolver._site``).
    site: tuple[int | None, Presence | None]


@dataclass(frozen=True, slots=True)
class _Target:
    """What a ``{{ref:}}`` to an anchor resolves to."""

    designation: str
    anchor: str | None
    #: False for an item or paragraph whose list or paragraphs the style does
    #: not number: the designation is then its section's (§6.3).
    enumerated: bool = True
    #: The numbered unit the anchor is on, for render-ref-ambiguous.
    slot: _Slot | None = None
    #: The id (``Section.unit``, ``ListItem.unit``, ``Paragraph.unit``) of the
    #: section, item or paragraph the anchor is on.
    unit: str | None = None
    #: The section the anchor is in (a section's own index), None in the preamble.
    section_index: int | None = None
    #: For an item or paragraph: the (``ref`` template, counter text) of each
    #: level below the section, so that its designation can be put together
    #: again on another section designation (see ``_compose``).
    parts: tuple[tuple[str, str], ...] = ()
    #: The part of the document the anchor is in (``Resolver.scopes``), and when the unit it is on appears.
    scope: int = 0
    presence: Presence = ALWAYS


class _Definition(NamedTuple):
    """What a ``{{term:}}`` shows: the first ``{{def:}}`` of an id in a part of the document."""

    source: DefinitionSource
    line: int | None
    scope: int
    presence: Presence
    #: What its text is kept and marked open under: the id, or for a later one of it, that and its part.
    key: str
    #: Its anchor, if it is given one.
    anchor: str


class _Attached(NamedTuple):
    """An attachment, as what its id names."""

    index: int
    #: The part of the document its content is; -1 when that is not shown.
    scope: int
    presence: Presence


_Named = TypeVar("_Named", _Target, _Definition, _Attached)


@dataclass(frozen=True, slots=True)
class _Scope:
    """A part of the document with sections of its own: the body, or an attachment whose content is shown (§13.8)."""

    preamble: tuple[Block, ...]
    sections: tuple[Section, ...]
    #: The decimal number of each section within the part.
    numbers: tuple[str, ...]
    #: Its attachment's index, None for the body.
    attachment: int | None = None
    #: When the part appears: its attachment's condition (§15.3).
    presence: Presence = ALWAYS
    #: The directory its paths are relative to, from the document's ("" for the document's own).
    directory: str = ""
    #: When each of its sections appears.
    presences: tuple[Presence, ...] = ()
    #: The index of the first of its sections among all the document's.
    first: int = 0


class Resolver:
    def __init__(
        self,
        tree: RenderTree,
        document: Document,
        result: ValidationResult,
        style: Style,
        formatter: Formatter,
        base: str | None = None,
        annexes: Annexes | None = None,
    ) -> None:
        self.tree = tree
        self.annexes = annexes or Annexes()
        # The parts of the document that have sections, the body first, the one being worked on, and the part each
        # section (by its index among all of them) is in: see _structure_all.
        self.scopes: list[_Scope] = []
        self._scope = 0
        # The part a text is read in and when that is present (see _in), and which of the two what is being worked
        # out depends on (_ON_PART, _ON_PRESENCE).
        # Or ~part while the title of that part is (_title_reader).
        self._reader = 0
        self._when: Presence = ALWAYS
        self._depends = 0
        self._section_scopes: list[int] = []
        self._starts: dict[int, int] = {}  # the first number of each attachment's sections (AttachmentPart.start)
        # The titles shown elsewhere (see _titled).
        self._titles_kept: dict[_Title, str] = {}
        # Those being worked out, how many are inside one another, and how many terms are open around the innermost.
        self._titles_pending: dict[_Title, int] = {}
        self._titles_open = 0
        self._terms_below = 0
        # Titles, terms and headings that are being worked out are counted from the outermost: the count at each open
        # heading, and the least at which what is read since was cut short, since that one was open (0: by a limit on
        # how many are). What a title reads is kept, for others to show, only if nothing outside it cut it (see _spare).
        self._opened = 0
        self._stack_opened: list[int] = []
        self._cut_at = _UNCUT
        # The ids of the references the validator reports as broken, once asked for (see _ref).
        self._reported_broken: frozenset[str] | None = None
        # The work done on titles, that thrown away, and whether one was left short for it.
        self._title_nodes = self._title_waste = 0
        self._titles_short = False
        self.restart = style.attachments.numbering == "restart"
        # The directory of the document relative to the document root (§2.3),
        # or None when there is no root: the containment rule is then not checked.
        self.base = base
        self.document = document
        self.metadata = document.metadata
        self.result = result
        self.style = style
        self.formatter = formatter
        self.labels = effective_labels(style.labels, tree.language)
        self.textual = style.numbering.scheme == "none"
        self.diagnostics: list[Diagnostic] = []
        # The line (§16.9) of what is being resolved, which a diagnostic
        # names: see _at.
        self.line: int | None = None
        # The lines of frontmatter keys (once the document is checked against its source).
        self.key_line = KeyLines(document)
        # Every unit an identifier is on, the first in each part of the document.
        self.targets: dict[str, list[_Target]] = {}
        self.used_anchors: set[str] = set()
        # For render-ref-ambiguous: every designation a numbered unit — a
        # section, a paragraph, a list item — reads as, with each unit's slot.
        self.designation_slots: dict[tuple[int, str], list[_Slot]] = {}
        questions = self.metadata.questions
        self.questions: dict[str, Any] = questions if isinstance(questions, dict) else {}
        self.inconsistent_placeholders: set[str] = set()
        # A definition id -> the first {{def:}} of it in each part of the document (see _survey),
        # and -> the plain text of its term as rendered there, worked out the
        # first time a {{term:}} needs it (see _term_text).
        self.definitions: dict[str, list[_Definition]] = {}
        self.term_texts: dict[str, list[_TermText]] = {}
        # The same for the text-only pass before the targets are known, and
        # for the validator's term text where a definition is not in the body.
        self.term_texts_early: dict[str, list[_TermText]] = {}
        # And for the text-only pass that works out designations (see _designate).
        self.term_texts_designating: dict[str, list[_TermText]] = {}
        self.term_texts_plain: dict[str, list[_TermText]] = {}
        # The definitions whose term text is being worked out, so that a
        # {{term:}} inside a term, directly or through other terms, cannot
        # send the computation round in a circle.
        self._terms_open: list[str] = []
        # Since the text now being worked out began (see _while_open): every
        # term a {{term:}} named, and those of them it was cut short at
        # because they were open.
        self._seen: set[str] = set()
        self._cut: set[str] = set()
        # Inline nodes resolved inside repeat computations (see _while_open).
        self._term_work = 0
        self._repeating = 0
        # What a reference can be resolved from (see run()).
        self._stage = _EARLY
        # Inline levels being resolved inside one another (see _MAX_NEST).
        self._nest = 0
        # The level at which the outermost open term began (see _while_open).
        self._nest_base = 0
        # Under the none scheme, while designations are worked out (see
        # _designate): each section's designation (None until known), its
        # text-only reading, its title, the sections open inside one another,
        # the sections a reference came back to, and whether a limit was hit
        # (and in which section first).
        self._memo: list[str | None] = []
        self._provisional: list[str] = []
        self._titles: list[tuple[Inline, ...]] = []
        self._stack: list[int] = []
        self._cycles: list[int] = []
        self._limited = False
        self._limited_at: int | None = None
        # The designation of each section, once numbered (for a long one, see _cut_text).
        self._section_texts: list[str] = []
        # The section being structured, for the targets it holds.
        self._section_index: int | None = None
        # How many item and paragraph unit ids have been given out (see _unit).
        self._units = 0
        # The attachments of each id (attachments that exclude each other may share one, §15.4), and by index: what is
        # unique to it in the anchors of its content, and the anchor of its title.
        self.attached: dict[str, list[_Attached]] = {}
        self._part_names: list[str] = []
        # By attachment, None for the body: the number of the part (in scopes) that is its content.
        self._scope_of: dict[int | None, int] = {}
        # Which of several units of one name is meant, by where (see _meant).
        self._chosen: dict[tuple[int, int, int, Presence], int] = {}
        self.attachment_anchors: dict[int, str | None] = {}
        # What _clashes looks through, by part of the document and designation, and the parts of each title, None until
        # it can be asked (see _gather_titles).
        self._pools: dict[tuple[tuple[int, ...], str], _Pool] = {}
        self._same_title: dict[str, list[int]] | None = None

    # -- entry point ----------------------------------------------------------

    def run(self) -> RenderTree:
        self._references()
        self.scopes = self._parts()
        self._name_attachments()
        self._survey()
        shown = self._attachments()
        anchors = set(self.used_anchors)
        sections, preambles = self._structure_all(None)
        if self.textual and self._reads_references(sections):
            # §13.3: a section is designated by its heading as rendered, which
            # may hold references to sections, items and paragraphs, all
            # numbered by now under their provisional (text-only)
            # designations. Work the final ones out, and where any differs
            # number everything again on them: the anchors come out the same,
            # since which unit gets which depends on identifiers and order alone.
            designations = self._designate(sections)
            if designations != [section.designation for section in sections]:
                self.used_anchors = anchors
                self.targets, self.designation_slots, self._chosen = {}, {}, {}
                sections, preambles = self._structure_all(designations)
        self._section_texts = [section.designation or "" for section in sections]
        self._stage = _FINAL
        self._gather_titles(index for index, _ in shown)
        resolve = self._resolve_inlines
        # In document order, so that the first of several definitions of a
        # term is the one that keeps its anchor.
        resolved_parts: list[tuple[tuple[Block, ...], tuple[Section, ...]]] = []
        for index in range(len(self.scopes)):
            scope = self.scopes[index]
            with self._in(index):
                resolved_parts.append((
                    tuple(self._resolve_block(block) for block in preambles[index]),
                    tuple(self._resolve_section(section, presence) for section, presence in
                          zip(sections[scope.first:scope.first + len(scope.sections)], scope.presences,
                              strict=True))))
        preamble, body = resolved_parts[0]
        contents = {scope.attachment: part for scope, part in zip(self.scopes, resolved_parts, strict=True)}
        attachments = tuple(self._resolve_attachment(index, part, contents.get(index)) for index, part in shown)
        with self._at(self.key_line("title")):
            title = resolve(self.tree.title)
        with self._at(self.key_line("subtitle")):
            subtitle = resolve(self.tree.subtitle)
        effective_date = self._effective_date()
        version = self._version()
        resolved = replace(
            self.tree,
            title=title,
            subtitle=subtitle,
            locale=self.formatter.tag,
            preamble=preamble,
            sections=body,
            header=self._header(effective_date, version),
            version=plain_text(version),
            effective_date=plain_text(effective_date),
            sides=self._sides() if self.style.title_block.parties else (),
            attachments=attachments,
            attachments_label=self.labels.attachments or "",
            contents=self._contents(body, attachments),
            contents_label=self.labels.contents or "",
            formats=self._formats(),
            colon=self.labels.colon or "",
            attachments_anchor=ATTACHMENTS_ANCHOR if attachments else "",
            signatures=self._signatures(),
            signature_labels={
                "date": self.labels.signature_date or "",
                "place": self.labels.signature_place or "",
                "name": self.labels.signature_name or "",
                "title": self.labels.signature_title or "",
                "heading": self.labels.signatures or "",
            },
        )
        if self._titles_short:
            # Once, whenever it was: what is read before the last pass may be what a reference shows.
            with self._at(self.key_line("attachments")):
                self._warn("render-title-limit", "Titles of attachments show each other too deeply or too often to resolve "
                                                 "fully; some show the attachment's id.")
        # A {{term:}} links to its definition only if that definition was
        # given an anchor: definitions in titles or alt text are not, and a
        # definition may live in an attachment that is not shown or an amended original.
        return map_tree_inlines(resolved, self._settle_term_target)

    def _parts(self) -> list[_Scope]:
        """The body, then each attachment whose content is shown, in declared order."""
        index = self.result.index
        parts = [_Scope(self.tree.preamble, self.tree.sections, tuple(s.number for s in index.sections))]
        for at, annex in sorted(self.annexes.drawn.items()):
            try:
                preamble, sections = build_annex(annex.document, annex.markers, annex.identifiers,
                                                 language=self.tree.language, file=annex.path)
            except DocumentError:
                # It nests too deeply, which stops only the file it is in.
                self.annexes = replace(
                    self.annexes, drawn={n: other for n, other in self.annexes.drawn.items() if n != at},
                    refused={**self.annexes.refused, at: annex.path})
                with self._at(self.key_line("attachments", at, "file")):
                    record(self._found(
                        "render-not-processed", "error",
                        f"{shown(self.metadata.attachments[at], annex.path)} is not rendered: it nests lists, quotes, "
                        f"and inline formatting more than {MAX_NESTING} levels deep."), self.diagnostics)
                continue
            parts.append(_Scope(preamble, sections, annex.numbers, at,
                                self._presence(self.metadata.attachments[at].when), annex.path.rpartition("/")[0]))
        starts = accumulate((len(part.sections) for part in parts), initial=0)
        return [replace(part, presences=self._section_presences(part), first=first)
                for part, first in zip(parts, starts, strict=False)]

    def _name_attachments(self) -> None:
        scopes = self._scope_of = {scope.attachment: number for number, scope in enumerate(self.scopes)}
        for index, attachment in enumerate(self.metadata.attachments):
            known = self.attached.setdefault(attachment.id, [])
            known.append(_Attached(index, scopes.get(index, -1), self._presence(attachment.when)))
            # No identifier is empty, so the name of a later one reads as nothing else does in an anchor.
            self._part_names.append(attachment.id if len(known) == 1 else f"{attachment.id}::{len(known)}")

    def _section_presences(self, scope: _Scope) -> tuple[Presence, ...]:
        """When each section of *scope* appears (§15.3): its own level as written, clamped to 1-5 (§4.1), decides which
        sections enclose it."""
        out: list[Presence] = []
        around: dict[int, Presence] = {}  # level -> presence of the open section
        for section in scope.sections:
            level = min(max(section.level, 1), 5)
            around = {lvl: p for lvl, p in around.items() if lvl < level}
            enclosing = around[max(around)] if around else scope.presence
            around[level] = enclosing | self._presence(section.condition)
            out.append(around[level])
        return tuple(out)

    @contextmanager
    def _in(self, scope: int, *, reader: int | None = None, when: Presence | None = None) -> Iterator[None]:
        """Work on what is written in part *scope* of the document (:attr:`scopes`): what an identifier names there
        (:meth:`_target`) and what a path is relative to. It is read there too, which decides how a reference is
        written (§13.3), unless *reader* is another part: the text of a term is shown wherever the term is used. It
        is present *when*, by default as the part is."""
        outer = self._scope, self._reader, self._when
        self._scope, self._reader = scope, scope if reader is None else reader
        self._when = when if when is not None else self.scopes[scope].presence if self.scopes else ALWAYS
        try:
            yield
        finally:
            self._scope, self._reader, self._when = outer

    @contextmanager
    def _present(self, presence: Presence) -> Iterator[None]:
        """Work on what is present only when *presence* holds as well as what is around it."""
        outer, self._when = self._when, self._when | presence
        try:
            yield
        finally:
            self._when = outer

    def _site(self) -> tuple[int | None, Presence | None]:
        """Where what is being worked out reads as it does: of the part it is read in and when, what it depends on."""
        return (self._reader if self._depends & _ON_PART else None,
                self._when if self._depends & _ON_PRESENCE else None)

    def _structure_all(self, designations: list[str] | None
                       ) -> tuple[tuple[Section, ...], list[tuple[Block, ...]]]:
        """Every section of the document, part after part (:attr:`scopes`;
        ``_section_scopes`` says which each is in), and the preamble of each
        part, numbered and labelled; under the ``none`` scheme with the
        section *designations* worked out by :meth:`_designate`, or else the
        headings' text alone."""
        self._units = 0  # the same ids on every pass: they follow document order
        self._section_scopes = []
        out: list[Section] = []
        preambles: list[tuple[Block, ...]] = []
        ends: dict[Presence, int] = {}  # the last number of the parts so far, by when they appear
        # Part after part, so that an identifier two of them share is the anchor of the unit in the first.
        for number, scope in enumerate(self.scopes):
            before = 0
            if not self.restart:
                before = max((end for presence, end in ends.items() if not self._exclusive(presence, scope.presence)),
                             default=0)
            if scope.attachment is not None:
                self._starts[scope.attachment] = before + 1
            last = before + max((int(n.split(".")[0]) for n in scope.numbers), default=0)
            ends[scope.presence] = max(ends.get(scope.presence, 0), last)
            with self._in(number):
                self._section_index = None
                sections = self._number_part(scope, before, len(out), designations)
                self._section_scopes += [number] * len(sections)
                preambles.append(tuple(self._structure_opening(block, scope) for block in scope.preamble))
                for section, presence in zip(sections, scope.presences, strict=True):
                    self._section_index = len(out)
                    out.append(replace(section, blocks=self._structure_section(section, presence)))
        self._section_index = None
        return tuple(out), preambles

    def _structure_opening(self, block: Block, scope: _Scope) -> Block:
        """A block before the first heading of a part, which has no section to be numbered in. In an attachment such a
        paragraph may hold an anchor, as one of a section does (§12.4); in the body it is not an anchor's place."""
        if scope.attachment is not None and isinstance(block, Paragraph) and block.anchor_id:
            unit = self._unit()
            anchor = self._anchor(block.anchor_id)
            self._register(block.anchor_id, _Target("", anchor, enumerated=False, unit=unit,
                                                    presence=scope.presence | self._presence(block.condition)))
            return replace(block, anchor=anchor, unit=unit)
        return self._structure(block, section=None, depth=0, presence=scope.presence)

    def _formats(self) -> NumberingFormats:
        """The numbering formats in effect (``RenderTree.formats``): those the
        labels and designations were made with (:meth:`_number_part`,
        :meth:`_structure_list`, :meth:`_number_paragraph`)."""
        return formats_of(self.style)

    def _unit(self) -> str:
        """The unit id of the next item or paragraph, in document order."""
        self._units += 1
        return f"u{self._units}"

    # -- designations under the none scheme (§13.3) ------------------------------

    def _reads_references(self, sections: tuple[Section, ...]) -> bool:
        """True if a section's designation may depend on a ``{{ref:}}``: one
        stands in a heading or in the text of a term the headings use,
        directly or through other terms, or in the validator's own text of
        such a term where its definition is not in the body (that text is
        what the term shows then). Without one, the text-only reading of a
        heading is its designation. The titles of attachments it shows are
        read for one too, another value of the frontmatter (``{{party:}}``) is not."""
        lookup = self.result.index.definition_lookup
        seen: set[str] = set()
        titles: set[str] = set()
        pending = [section.title for section in sections]
        while pending:
            for inline in _walk(pending.pop()):
                if not isinstance(inline, DirectiveSource):
                    continue
                directive = inline.directive
                if directive.name == "ref":
                    return True
                if directive.name == "attach" and directive.positional and directive.positional not in titles:
                    titles.add(directive.positional)
                    pending += [plain_inlines(self.metadata.attachments[attached.index].title)
                                for attached in self.attached.get(directive.positional, ())]
                if directive.name == "term" and directive.positional and directive.positional not in seen:
                    seen.add(directive.positional)
                    known = self.definitions.get(directive.positional)
                    if known:
                        pending += [definition.source.children for definition in known]
                    elif "{{" in (lookup.get(directive.positional) or ""):
                        return True
        return False

    def _designate(self, sections: tuple[Section, ...]) -> list[str]:
        """The designation of every section under the ``none`` scheme: its
        heading as rendered, plain, with the references and terms in it
        resolved (§13.3). Each is worked out once, by a depth-first walk in
        document order that reads the designation of a referenced heading
        where the reference stands (:meth:`_designation`).

        The walk reports nothing and gives out no anchor itself: the heading
        is read again in its place, once every designation is known, and a
        diagnostic about it is made there, once. The terms it works out are
        kept apart from those of that later pass, which the designations
        decide. What the walk could not do in full is reported here, at the
        heading it concerns."""
        self._provisional = [section.designation or "" for section in sections]
        self._titles = [section.title for section in sections]
        self._memo = [None] * len(sections)
        self._stack, self._cycles = [], []
        self._limited, self._limited_at = False, None
        kept, work = list(self.diagnostics), self._term_work
        self._stage = _DESIGNATING
        try:
            for index in range(len(sections)):
                self._designation(index)
        finally:
            self._stage = _EARLY
            self.diagnostics[:] = kept  # a repeat may also have lowered the line of one
            self._term_work = work
            self.term_texts_designating = {}
        for index in sorted(set(self._cycles)):
            with self._at(sections[index].line):
                self._warn(
                    "render-designation-cycle",
                    f"The heading '{printable(sections[index].identifier or self._provisional[index])}' refers to "
                    f"itself, directly or through other headings or terms; under the none scheme the reference "
                    f"that closes the circle shows the heading without its references.",
                )
        if self._limited:
            with self._at(sections[self._limited_at].line if self._limited_at is not None else self.line):
                self._warn("render-designation-limit", _DESIGNATION_LIMIT)
        return [memo or "" for memo in self._memo]

    def _designation(self, index: int) -> str:
        """The designation of section *index*, worked out the first time it is
        asked for. A section that is open already (a reference that comes back
        to a heading it is read from) reads as its text-only reading, and is
        reported by ``render-designation-cycle``; so does one asked for past
        :data:`_MAX_DESIGNATION_DEPTH` open sections or :data:`_MAX_NEST` levels
        (``render-designation-limit``), which is worked out when it is next
        reached by a shorter way, or in its turn. Neither is kept. A designation
        that reads longer than :data:`_MAX_DESIGNATION_TEXT` characters once its
        references are resolved is its text-only reading too, which is kept. A
        heading read from the text of a term that it uses itself is a circle
        through that term: what it reads here is not kept (it is worked out
        again where that term is not open), and ``render-designation-cycle``
        reports it."""
        memo = self._memo[index]
        if memo is not None:
            return memo
        provisional = self._provisional[index]
        if index in self._stack:
            self._cycles.append(index)
            self._cut_at = min(self._cut_at, self._stack_opened[self._stack.index(index)])
            return provisional
        if len(self._stack) >= _MAX_DESIGNATION_DEPTH or self._nest - self._nest_base >= _MAX_NEST:
            self._limit_hit()
            return provisional
        # A term open around this heading (the heading is read from that term's
        # text) is cut short wherever the heading uses it, so what the heading
        # reads depends on where it was asked for (see _while_open).
        around = set(self._terms_open)
        outer_cut, self._cut = self._cut, set()
        cut_at, self._cut_at, before = self._cut_at, _UNCUT, self._title_nodes
        self._stack.append(index)
        self._opened += 1
        self._stack_opened.append(self._opened)
        try:
            number = self._section_scopes[index]
            scope = self.scopes[number]
            with self._in(number, when=scope.presences[index - scope.first]):
                text = self._title_text(self._titles[index])
        finally:
            self._stack.pop()
            self._stack_opened.pop()
            self._opened -= 1
            cut, self._cut = self._cut, outer_cut | (self._cut & around)
            self._cut_at = min(cut_at, self._cut_at)
        if len(text) > _MAX_DESIGNATION_TEXT and text != provisional:
            self._limit_hit(index)
            text = provisional
        if cut & around:
            # Not kept: it is worked out afresh where no such term is open. The
            # heading reads through itself by way of the term, a circle.
            self._cycles.append(index)
            self._cut_at = 0  # so that no title that reads this is kept either
            return text
        if self._titles_open and self._cut_at == 0 and self._spare(before):
            return text  # nor is one cut for being inside so many titles: it has a turn of its own
        self._memo[index] = text
        return text

    def _limit_hit(self, index: int | None = None) -> None:
        """Note, while designations are worked out, that a limit was reached
        in section *index*, else in the one being read."""
        self._limited = True
        if index is None:
            self._cut_at = 0
        if self._limited_at is None:
            self._limited_at = index if index is not None else self._stack[-1] if self._stack else None

    def _designation_of(self, target: _Target) -> str:
        """What a reference to *target* reads as while designations are worked
        out: the designation of its section, with its item or paragraph pieces."""
        if target.section_index is None:
            return target.designation
        base = self._designation(target.section_index)
        designation = _compose(target.parts, base)
        if len(designation) > _MAX_DESIGNATION_TEXT:
            designation = _compose(target.parts, self._cut_text(base))
        return designation

    def _resolve_section(self, section: Section, presence: Presence) -> Section:
        with self._at(section.line), self._present(presence):
            return replace(
                section,
                title=self._resolve_inlines(section.title),
                blocks=tuple(self._resolve_block(block) for block in section.blocks),
                condition_label=self._condition(section.condition),
            )

    def _resolve_attachment(self, index: int, attachment: AttachmentPart,
                            content: tuple[tuple[Block, ...], tuple[Section, ...]] | None) -> AttachmentPart:
        """The *attachment* declared at *index*, with its resolved *content* when that is shown."""
        preamble, sections = content or (attachment.preamble, ())
        with self._at(self.key_line("attachments", index, "title")), \
                self._in(0, reader=self._title_reader(index),
                         when=self._presence(self.metadata.attachments[index].when)):
            return replace(attachment, title=self._resolve_inlines(attachment.title), preamble=preamble,
                           sections=sections, start=self._starts.get(index, 1))

    def _contents(
        self, sections: tuple[Section, ...], attachments: tuple[AttachmentPart, ...],
    ) -> tuple[ContentsEntry, ...]:
        """The table of contents, when the style enables it: every section
        whose number is at most *depth* levels deep, indented by that depth,
        then the attachments under the attachments heading, each with its own
        sections below its title, as deep."""
        settings = self.style.contents
        if not settings.enabled:
            return ()
        entries = [
            ContentsEntry(section.level, section.label, unlinked(section.title), section.anchor,
                          section.condition_label, section.unit)
            for section in sections
            if section.level <= settings.depth
        ]
        if settings.attachments and attachments:
            # Under the attachments heading, unless a style blanks its label.
            level = 1
            if self.labels.attachments:
                entries.append(ContentsEntry(1, None, (Text(self.labels.attachments),), ATTACHMENTS_ANCHOR))
                level = 2
            for attachment in attachments:
                entries.append(ContentsEntry(level, None, unlinked(attachment.title), attachment.anchor,
                                             attachment.condition_label))
                entries += [
                    ContentsEntry(level + section.level, section.label, unlinked(section.title), section.anchor,
                                  section.condition_label, section.unit)
                    for section in attachment.sections
                    if level + section.level <= settings.depth
                ]
        return tuple(entries)

    def _settle_term_target(self, inline: Inline) -> Inline:
        if isinstance(inline, TermRef) and inline.target and inline.target not in self.used_anchors:
            return replace(inline, target=None)
        return inline

    def _survey(self) -> None:
        """One pass over the tree before resolving: which placeholder ids
        are used with conflicting types (§10.7), and which definition each
        defined term reads as, for ``{{term:}}`` (§7.3): the term's own text is worked out
        later, by :meth:`_term_text`, when its references can be resolved."""
        types: dict[str, set[str]] = {}
        # A frontmatter string has no line of its own here (one of a definition is that of the first in the body).
        for inline in iter_tree_inlines(replace(self.tree, preamble=(), sections=())):
            self._survey_inline(inline, None, 0, ALWAYS, types)
        for number, scope in enumerate(self.scopes):
            for block in scope.preamble:
                for inline, line, presence in self._written(block, None, scope.presence):
                    self._survey_inline(inline, line, number, presence, types)
            for section, around in zip(scope.sections, scope.presences, strict=True):
                for inline in iter_inlines(section.title):
                    self._survey_inline(inline, section.line, number, around, types)
                for block in section.blocks:
                    for inline, line, presence in self._written(block, section.line, around):
                        self._survey_inline(inline, line, number, presence, types)
        self.inconsistent_placeholders = {pid for pid, found in types.items() if len(found) > 1}

    def _survey_inline(self, inline: Inline, line: int | None, scope: int, presence: Presence,
                       types: dict[str, set[str]]) -> None:
        if isinstance(inline, DefinitionSource):
            # The first definition of an id in a part is the one the validator's lookup and the anchor keep; attachments
            # of which only one is ever present may each hold one (§15.4).
            identifier = self._definition_id(inline)
            known = self.definitions.setdefault(identifier, [])
            if not known or known[-1].scope != scope:
                key, anchor = identifier, DEFINITION_ANCHOR_PREFIX + identifier
                at = self.scopes[scope].attachment
                if known and at is not None:
                    key, anchor = f"{identifier}\0{scope}", self._scoped_anchor(at, anchor)
                known.append(_Definition(inline, line, scope, presence, key, anchor))
            elif known[-1].line is None:
                known[-1] = known[-1]._replace(line=line)
        elif isinstance(inline, DirectiveSource):
            directive = inline.directive
            if directive.name == "placeholder" and directive.positional and not directive.malformed:
                types.setdefault(directive.positional, set()).add(self._placeholder_type(directive))

    def _written(self, block: Block, line: int | None, presence: Presence
                 ) -> Iterator[tuple[Inline, int | None, Presence]]:
        """Every inline inside *block* with its line (:func:`iter_located_block_inlines`) and when it appears."""
        line = getattr(block, "line", None) or line
        match block:
            case List(items=items):
                for item in items:
                    inner = presence | self._presence(item.condition)
                    for child in item.blocks:
                        yield from self._written(child, item.line or line, inner)
            case Quote(blocks=blocks) | DraftingNote(blocks=blocks):
                for child in blocks:
                    yield from self._written(child, line, presence)
            case _:
                if isinstance(block, Paragraph):
                    presence |= self._presence(block.condition)
                for inline, at in iter_located_block_inlines(block, line):
                    yield inline, at, presence

    def _definition(self, definition_id: str) -> _Definition | None:
        """The definition a ``{{term:}}`` means where it is written, chosen as :meth:`_target` chooses."""
        return self._meant(self.definitions.get(definition_id))

    @contextmanager
    def _at(self, line: int | None) -> Iterator[None]:
        """Name *line* in the diagnostics reported meanwhile; None for a
        finding with no line (a document built without a source)."""
        outer, self.line = self.line, line
        try:
            yield
        finally:
            self.line = outer

    def _here(self, line: int | None) -> AbstractContextManager[None]:
        """:meth:`_at` for a unit that may have no line of its own, which
        then has the line of the unit around it."""
        return self._at(self.line if line is None else line)

    # -- anchors --------------------------------------------------------------

    def _anchor(self, name: str, *, generated: bool = False) -> str | None:
        """An output anchor for *name*, or None when an earlier unit already
        took it — alternatives in a template view share an identifier
        (§15.4), and the first keeps the anchor. A name from the document
        never holds a colon (an Error the validator reports): that form is
        kept for the renderer's own *generated* anchors, so none can clash."""
        if not name or (":" in name and not generated):
            return None
        if name in self.used_anchors:
            # Attachments that never appear together may hold the same identifiers: each has anchors of its own.
            at = self.scopes[self._scope].attachment if self.scopes else None
            if at is None or generated or any(t.scope == self._scope for t in self.targets.get(name, ())):
                return None
            return self._anchor(self._scoped_anchor(at, name), generated=True)
        self.used_anchors.add(name)
        return name

    def _scoped_anchor(self, attachment: int, name: str) -> str:
        """The anchor of what is *name* in an attachment, where an earlier part of the document has that name."""
        return f"ld:{self._part_names[attachment]}:{name}"

    def _register(self, identifier: str, target: _Target) -> None:
        if identifier:
            known = self.targets.setdefault(identifier, [])
            if all(other.scope != self._scope for other in known):
                known.append(replace(target, scope=self._scope) if self._scope else target)

    def _target(self, identifier: str) -> _Target | None:
        """What *identifier* names where it is written (:meth:`_meant`)."""
        return self._meant(self.targets.get(identifier))

    def _meant(self, known: list[_Named] | None) -> _Named | None:
        """Which of the units of one name in different parts of the document is meant where that is written. Units that
        never appear together may share a name (§15.4), so it is one that can appear when the reference does, that of
        the reference's own part first; where none can, its own part's, or the first."""
        if not known:
            return None
        if len(known) == 1:
            return known[0]
        self._depends |= _ON_PRESENCE
        # Worked out once for a part and a presence, while the units of the name are the same: a document may refer to one
        # any number of times.
        site = id(known), len(known), self._scope, self._when
        position = self._chosen.get(site)
        if position is None:
            own = next((at for at, unit in enumerate(known) if unit.scope == self._scope), None)
            if own is not None and not self._exclusive(known[own].presence, self._when):
                position = own
            else:
                position = next((at for at, unit in enumerate(known) if not self._exclusive(unit.presence, self._when)),
                                own or 0)
            self._chosen[site] = position
        return known[position]

    # -- structure: numbering, labels, anchors ---------------------------------

    def _number_part(self, scope: _Scope, before: int, first: int, designations: list[str] | None) -> list[Section]:
        """The sections of *scope*, numbered on from *before*; *first* is the index of the first of them among all
        the document's.

        The numbers are the validator's own (``result.index.sections``),
        so a rendered number and a reference to it always agree with the
        validator: alternatives share a number (§15.8), and a skipped
        heading level counts as 1. The style only formats them, the n-th
        part of a number ("2.1" has two) with the n-th level format. A
        section's rendered level is how many parts its number has, so its
        number format, heading, and heading style always go together.

        Under the ``none`` scheme a section's designation is given in
        *designations* once they are worked out (:meth:`_designate`); until
        then it is the heading's text-only reading.

        Each part of the document is numbered in itself, and its numbers are
        then either left so or, under ``attachments.numbering: continue``,
        moved past the highest number before them that can appear together
        with them (§13.8): attachments of which only one is ever present
        begin at the same number.
        """
        levels = heading_levels(self.style.numbering)
        open_units: list[tuple[int, str]] = []  # (level, unit) of the sections a section is inside
        first_unit: dict[str, str] = {}  # section number -> unit of the first section that has it
        out: list[Section] = []
        for index, (section, decimal, presence) in enumerate(
                zip(scope.sections, scope.numbers, scope.presences, strict=True), start=first):
            parts = [int(part) for part in decimal.split(".")]
            parts[0] += before
            if self.textual:
                label = None
                if designations is not None:
                    designation = designations[index]
                else:
                    with self._at(section.line), self._present(presence):
                        designation = self._title_text(section.title)
            else:
                designation = ""
                for position, counter in enumerate(parts):
                    fmt = levels[min(position, len(levels) - 1)]
                    designation = extend(designation, fill(fmt.ref, n=format_counter(counter, fmt.counter)),
                                         textual=False)
                fmt = levels[min(len(parts), len(levels)) - 1]
                label = fill(fmt.label, n=format_counter(parts[-1], fmt.counter), path=designation)
            anchor = self._anchor(section.identifier)
            # Sections of one part with one number are alternatives (the validator's).
            slot = _Slot(_SECTIONS, (self._scope, decimal), presence, "section", section.identifier)
            self._record(designation, slot)
            unit = _section_unit(index)
            self._register(section.identifier, _Target(designation, anchor, slot=slot, section_index=index, unit=unit,
                                                       presence=presence))
            rendered = min(len(parts), 5)
            # The section a section is under is the nearest one above it with
            # a smaller number of parts: a skipped level is no section.
            while open_units and open_units[-1][0] >= rendered:
                open_units.pop()
            parent = open_units[-1][1] if open_units else None
            open_units.append((rendered, unit))
            holder = first_unit.setdefault(decimal, unit)
            out.append(replace(section, level=rendered, label=label, designation=designation, anchor=anchor,
                               unit=unit, number=None if self.textual else parts[-1], parent_unit=parent,
                               shares_number_with=holder if holder != unit and not self.textual else None))
        return out

    def _presence(self, condition: str) -> Presence:
        """The presence a unit's own *condition* adds: empty when there is
        none, or when it is not a valid test of a declared decision question
        (condition-invalid, which the validator reports)."""
        if not condition or condition_problem(condition, self.questions) is not None:
            return ALWAYS
        parsed = parse_condition(condition)
        return frozenset({parsed}) if parsed else ALWAYS

    def _exclusive(self, first: Presence, second: Presence) -> bool:
        """True if units with these presences can never both appear (§15.4)."""
        return exclusive(first, second, self.questions)

    def _title_text(self, title: tuple[Inline, ...]) -> str:
        """A heading's text, as the ``none`` scheme designates it (§13.3).

        A text-only pass: it gives out no anchors. Before the designations
        are known it leaves references out wherever they are, since their
        targets are not all known yet, which makes it the provisional
        designation; while they are worked out (:meth:`_designate`) a reference
        shows the designation of its target. Other directives show their
        display text; a defined term its term.
        """
        def text(inlines: tuple[Inline, ...]) -> str:
            parts: list[str] = []
            self._nest += 1
            try:
                for inline in inlines:
                    self._title_nodes += self._titles_open > 0
                    if self._repeating:
                        self._term_work += 1
                    match inline:
                        case DirectiveSource(directive=directive):
                            if directive.name != "ref" or self._stage == _DESIGNATING:
                                resolved = self._directive(directive)
                                parts.append(plain_text((resolved,)) if resolved is not None else "")
                        case DefinitionSource(children=children) | Emphasis(children=children) \
                                | Strong(children=children) | Link(children=children) | Image(children=children):
                            parts.append(text(children))
                        case _:
                            parts.append(plain_text((inline,)))
            finally:
                self._nest -= 1
            return "".join(parts)

        return " ".join(text(title).split())

    def _structure_section(self, section: Section, presence: Presence) -> tuple[Block, ...]:
        paragraphs = _Counter(self._exclusive)
        out: list[Block] = []
        for block in section.blocks:
            if isinstance(block, Paragraph) and block.top_level:
                # Alternative paragraphs share a number, as sections do (§15.8).
                own = self._own_presence(block.condition, presence)
                unit = self._unit()
                number, shares = paragraphs.next(block.anchor_id, own, unit)
                block = self._number_paragraph(block, section, paragraphs, number, unit, shares,
                                               presence if own is None else own)
            out.append(self._structure(block, section=section, depth=0, presence=presence))
        return tuple(out)

    def _own_presence(self, condition: str, enclosing: Presence) -> Presence | None:
        """A conditional unit's full presence, or None when it has no valid
        condition of its own (and so cannot be an alternative)."""
        own = self._presence(condition)
        return enclosing | own if own else None

    def _number_paragraph(self, block: Paragraph, section: Section, counter: _Counter, number: int,
                          unit: str, shares: str | None, presence: Presence) -> Paragraph:
        numbering = self.style.paragraphs
        base = section.designation or ""
        if numbering.numbered:
            fmt = numbering.format
            n = format_counter(number, fmt.counter)
            designation = extend(base, fill(fmt.ref, n=n, section=base), textual=self.textual)
            label = fill(fmt.label, n=n, section=base, path=designation)
            slot = _Slot(counter, number, presence, "paragraph", block.anchor_id)
            target = _Target(designation, None, slot=slot, section_index=self._section_index,
                             parts=((fmt.ref, n),), unit=unit, presence=presence)
            self._record(designation, slot)
        else:
            label = None
            target = _Target(base, None, enumerated=False, section_index=self._section_index, unit=unit,
                             presence=presence)
        anchor = self._anchor(block.anchor_id)
        if block.anchor_id:
            self._register(block.anchor_id, replace(target, anchor=anchor))
        return replace(block, label=label, anchor=anchor, unit=unit, parent_unit=section.unit,
                       number=number if numbering.numbered else None,
                       shares_number_with=shares if numbering.numbered else None)

    def _structure(self, block: Block, *, section: Section | None, depth: int, presence: Presence,
                   quoted: bool = False) -> Block:
        """*block* numbered and labelled. *quoted*: inside a quote, whose
        items the validator does not treat as units (they hold no marker)."""
        match block:
            case List():
                return self._structure_list(block, section=section, depth=depth,
                                            parent=section.designation if section else "",
                                            parent_unit=section.unit if section else None, presence=presence,
                                            quoted=quoted)
            case Quote(blocks=blocks):
                return replace(block, blocks=tuple(self._structure(child, section=section, depth=depth,
                                                                   presence=presence, quoted=True)
                                                   for child in blocks))
            case DraftingNote(blocks=blocks):
                return replace(block, blocks=tuple(self._structure(child, section=section, depth=depth,
                                                                   presence=presence, quoted=True)
                                                   for child in blocks),
                               label=self.labels.drafting_note)
            case _:
                return block

    def _structure_list(self, block: List, *, section: Section | None, depth: int, parent: str,
                        parent_unit: str | None, presence: Presence,
                        counters: dict[tuple[str, str] | None, _Counter] | None = None,
                        quoted: bool = False, parts: tuple[tuple[str, str], ...] = ()) -> List:
        """*block* numbered under *parent*. Sibling lists nested in the same
        item share *counters*, one per way of writing a designation (counter
        style and reference form): a second list whose designations would
        read like the first's goes on from it, so none repeats. *parent_unit* is
        the unit of *parent*: the section, or the item the list is nested in."""
        enumeration = self.style.enumeration
        fmt: LevelFormat | None
        family: ListFamily = "enumerated"
        if block.ordered and enumeration.ordered == "renumber":
            fmt, family = RENUMBERED, "renumber"
        elif block.ordered or enumeration.enabled:
            fmt = enumeration.levels[depth % len(enumeration.levels)] if enumeration.levels else None
        else:
            fmt = None
        if fmt is None:
            family = "bullet"
        base = section.designation if section else ""
        items: list[ListItem] = []
        if counters is None:
            counter = _Counter(self._exclusive)
        else:
            key = (fmt.counter, fmt.ref) if fmt is not None else None
            counter = counters.setdefault(key, _Counter(self._exclusive))
            counter.new_list()
        for item in block.items:
            unit = self._unit()
            index, shares = counter.next(item.anchor_id, self._own_presence(item.condition, presence), unit)
            # An item's nested blocks are present only when the item is.
            inner = presence | self._presence(item.condition)
            if fmt is not None:
                n = format_counter(index, fmt.counter)
                designation = extend(parent, fill(fmt.ref, n=n, section=base), textual=self.textual)
                label = fill(fmt.label, n=n, section=base, path=designation)
                item_parts = (*parts, (fmt.ref, n))
                target = _Target(designation, None, section_index=self._section_index, parts=item_parts,
                                 unit=unit, presence=inner)
                if not quoted:
                    slot = _Slot(counter, index, inner, "item", item.anchor_id)
                    target = replace(target, slot=slot)
                    self._record(designation, slot)
            else:
                designation, label, item_parts = parent, None, parts
                target = _Target(base, None, enumerated=False, section_index=self._section_index, unit=unit,
                                 presence=inner)
            anchor = self._anchor(item.anchor_id)
            if item.anchor_id and (section is not None or self.scopes[self._scope].attachment is not None):
                self._register(item.anchor_id, replace(target, anchor=anchor))
            siblings: dict[tuple[str, str] | None, _Counter] = {}
            children = tuple(
                self._structure_list(child, section=section, depth=depth + 1, parent=designation,
                                     parent_unit=unit, presence=inner, counters=siblings, quoted=quoted,
                                     parts=item_parts)
                if isinstance(child, List)
                else self._structure(child, section=section, depth=depth + 1, presence=inner, quoted=quoted)
                for child in item.blocks
            )
            items.append(replace(item, blocks=children, label=label, anchor=anchor, unit=unit,
                                 number=index if fmt is not None else None, parent_unit=parent_unit,
                                 shares_number_with=shares if fmt is not None else None))
        return List(block.ordered, tuple(items), enumerated=fmt is not None, family=family, depth=depth, format=fmt)

    # -- blocks ---------------------------------------------------------------

    def _resolve_block(self, block: Block) -> Block:
        with self._here(getattr(block, "line", None)):
            return self._resolved_block(block)

    def _resolved_block(self, block: Block) -> Block:
        resolve = self._resolve_inlines
        match block:
            case Paragraph():
                with self._present(self._presence(block.condition)):
                    inlines = resolve(block.inlines)
                return replace(block, inlines=inlines, condition_label=self._condition(block.condition))
            case List(items=items):
                return replace(block, items=tuple(self._resolve_item(item) for item in items))
            case Quote(blocks=blocks):
                return replace(block, blocks=tuple(self._resolve_block(child) for child in blocks))
            case DraftingNote(blocks=blocks):
                return replace(block, blocks=tuple(self._resolve_block(child) for child in blocks))
            case Table(header=header, rows=rows):
                return replace(block, header=tuple(resolve(cell) for cell in header),
                               rows=tuple(tuple(resolve(cell) for cell in row) for row in rows))
            case CodeBlock():
                return block
            case _:
                return block

    def _resolve_item(self, item: ListItem) -> ListItem:
        with self._here(item.line), self._present(self._presence(item.condition)):
            return replace(item, blocks=tuple(self._resolve_block(child) for child in item.blocks),
                           condition_label=self._condition(item.condition))

    def _condition(self, condition: str) -> str | None:
        """The label of a conditional unit (§15.8): the style's label for the
        condition's shape (``labels.condition_true`` and the others) when it
        sets one, else ``labels.condition``. A condition the validator rejects
        (condition-invalid) always takes ``labels.condition``."""
        if not condition:
            return None
        parsed = parse_condition(condition) if condition_problem(condition, self.questions) is None else None
        if parsed is not None:
            shape = ("condition_is_not" if parsed.negated else "condition_is") if parsed.value is not None \
                else ("condition_false" if parsed.negated else "condition_true")
            template = getattr(self.labels, shape)
            if template is not None:
                values = {"question": parsed.question, "condition": condition}
                if parsed.value is not None:
                    values["answer"] = self._answer_label(parsed.question, parsed.value)
                return fill_fields(template or "{condition}", values)
        return fill_condition(self.labels.condition or "{condition}", condition)

    def _answer_label(self, question: str, value: str) -> str:
        """The label *question* gives *value* in its ``choices`` (§15.2), on one
        line; the value id when the label is blank, or when another choice reads
        the same, so that two conditions never read alike (§15.8)."""
        declared = self.questions.get(question)
        choices = declared.get("choices") if isinstance(declared, dict) else None
        if not isinstance(choices, dict):
            return value

        def label_of(choice: object) -> str:
            return " ".join(choice.split()) if isinstance(choice, str) else ""
        label = label_of(choices.get(value))
        if not label or sum(1 for other in choices.values() if label_of(other) == label) > 1:
            return value
        return label

    # -- inlines --------------------------------------------------------------

    def _resolve_inlines(self, inlines: tuple[Inline, ...]) -> tuple[Inline, ...]:
        out: list[Inline] = []
        self._nest += 1
        try:
            for inline in inlines:
                resolved = self._resolve_inline(inline)
                if isinstance(resolved, tuple):
                    out.extend(resolved)
                elif resolved is not None:
                    out.append(resolved)
        finally:
            self._nest -= 1
        return tuple(out)

    def _resolve_inline(self, inline: Inline) -> Inline | tuple[Inline, ...] | None:
        self._title_nodes += self._titles_open > 0
        if self._repeating:
            self._term_work += 1
        match inline:
            case DirectiveSource(directive=directive):
                return self._directive(directive)
            case DefinitionSource(children=children):
                known = self.definitions.get(self._definition_id(inline), ())
                mine = next((definition for definition in known if definition.scope == self._scope), None)
                return DefinedTerm(self._resolve_inlines(children),
                                   self._anchor(mine.anchor, generated=True) if mine is not None else None,
                                   self.style.definitions.style)
            case Emphasis(children=children):
                return Emphasis(self._resolve_inlines(children))
            case Strong(children=children):
                return Strong(self._resolve_inlines(children))
            case Link(href=href, children=children, title=title):
                if href.strip() and not is_link_target(href):
                    self._link_refused(href)
                return replace(inline, href=self._link(href), children=self._resolve_inlines(children),
                               title=self._resolve_inlines(_attribute_text(title)))
            case Image(src=src, children=children, title=title):
                alt = self._resolve_inlines(_attribute_text(children))
                if is_empty_path(src):
                    # No path, no picture: <img src=""> would request the page
                    # itself. §2.3 says nothing of an empty path, so no rule fires.
                    return alt
                # markdown-it has percent-encoded the path ("C:\\x" reads
                # "C:%5Cx"); it is read as the URL it is, and shown as written.
                if self._reference("Image path", src, url=True, shown=unquote(src),
                                   effect="Its alt text is shown instead."):
                    # §2.3: an image path is relative and within the document
                    # root, so a remote, absolute or outside image is never
                    # fetched or embedded. Its alt text stands in; the finding is
                    # the validator's where it made it (``covered_by``).
                    return alt
                return replace(inline, src=rebased(src, self._directory), children=alt,
                               title=self._resolve_inlines(_attribute_text(title)))
            case _:
                return inline

    def _link(self, href: str) -> str:
        """*href* as the document writes it: a path from the document, and a link to an identifier (``#name``) to the
        anchor of the unit that is meant where it is written, which has another where an earlier part of the document
        holds that name."""
        if not href.startswith("#"):
            return rebased(href, self._directory)
        name = unquote(href[1:])
        target = self._target(name)
        if target is not None:
            anchor = target.anchor
        else:
            attached = self._meant(self.attached.get(name))
            anchor = self.attachment_anchors.get(attached.index) if attached is not None else None
        return href if anchor is None or anchor == name else f"#{anchor}"

    def _definition_id(self, source: DefinitionSource) -> str:
        return source.directive.positional or slugify_identifier(source.term)

    def _directive(self, directive: Directive) -> Inline | None:
        name = directive.name
        if name not in _HANDLERS:
            return FailureMarker(f"[UNKNOWN DIRECTIVE: {name}]")
        if directive.malformed:
            return FailureMarker(_MALFORMED[name]) if name in _MALFORMED else None
        return _HANDLERS[name](self, directive, directive.positional or "")

    def _ref(self, directive: Directive, target_id: str) -> Inline:
        target = self._target(target_id)
        if target is None:
            if self._stage == _FINAL and (self.annexes.drawn or self.annexes.refused) and target_id not in self.attached:
                if self._reported_broken is None:
                    self._reported_broken = frozenset(d.message.partition("'")[2].rpartition("'")[0]
                                                      for d in self.result.diagnostics if d.rule == "ref-broken")
                if target_id not in self._reported_broken:
                    # The validator finds it in a file that is included as well as attached, or that is refused here:
                    # neither is rendered.
                    record(self._found("ref-broken", "error", f"Broken section reference: '{printable(target_id)}'."),
                           self.diagnostics)
            return FailureMarker(f"[BROKEN REF: {target_id}]")
        if self._stage != _FINAL:
            # Only the text matters: what is wrong with the reference is
            # reported where the heading is read again, not for a designation
            # that is still being worked out.
            before, text, after = self._scoped(target, self._designation_of(target) if self._stage == _DESIGNATING else
                                               target.designation[:_MAX_DESIGNATION_TEXT])
            return CrossRef(before + text + after, "")
        if not target.enumerated:
            reads = f"its section's designation, '{target.designation}'" if target.section_index is not None else \
                "the title of its attachment, since it stands before the first heading there"
            self._warn(
                "ref-not-enumerated",
                f"'{{{{ref: {target_id}}}}}' targets an item or paragraph that the style does not number; "
                f"it renders as {reads} (§6.3).",
            )
        elif target.slot is not None and (clashes := self._clashes(target)):
            self._warn("render-ref-ambiguous", self._ambiguity_message(target_id, target, clashes))
        designation = target.designation
        if len(designation) > _MAX_DESIGNATION_TEXT:
            if self.textual and target.section_index is not None:
                designation = _compose(target.parts, self._cut_text(self._section_texts[target.section_index]))
            else:
                designation = self._cut_text(designation)
        before, text, after = self._scoped(target, designation)
        if not designation and target.scope:
            # There is no number to build the reference from: it is the attachment's title.
            return CrossRef(text, target.anchor or "")
        return CrossRef(before + text + after, target.anchor or "", target.unit,
                        None if target.section_index is None else _section_unit(target.section_index), before, after)

    def _scoped(self, target: _Target, designation: str) -> tuple[str, str, str]:
        """A reference to *target*, which is designated *designation*: what stands before it, the reference
        (:meth:`_reference_text`), and what stands after it. Where each attachment is numbered on its own, a
        reference from one part of the document into another says which part it means, by the title of the attachment
        or of the document (§13.3): "2.1" is a number in each of them. What stands in an attachment before its
        first heading and has no number of its own is referred to by the attachment's title alone."""
        if len(self.scopes) > 1:
            self._depends |= _ON_PART
        if not designation and target.scope:
            return "", self._scope_title(target.scope) or self._reference_text(designation), ""
        text = self._reference_text(designation)
        elsewhere = self._says_part(target.scope) and (self.restart or target.section_index is None)
        title = self._scope_title(target.scope) if elsewhere else ""
        if not title:
            return "", text, ""
        before, _, after = self.style.references.scoped.partition("{reference}")
        fill = {"scope": title, "reference": text}
        return fill_fields(before, fill), text, fill_fields(after, fill)

    def _title_reader(self, attachment: int | None) -> int:
        """Where the title of *attachment* (None: the document's) is read (:attr:`_reader`): ``~part`` for the title of that
        part, 0 for the title of an attachment that is no part."""
        return ~self._scope_of.get(attachment, 0)

    def _says_part(self, scope: int) -> bool:
        """Whether a reference written here into part *scope* says which part that is. A title does so for any but the
        document, whose text it is, and the part it is the title of: it would be in itself. It reads so wherever it is
        shown, as the heading of its part does."""
        return scope not in ((0, ~self._reader) if self._reader < 0 else (self._reader,))

    def _scope_title(self, scope: int) -> str:
        """The title of a part of the document as a reference into it shows it: the attachment's or the document's, its
        blanks filled in, on one line, at most :data:`_MAX_DESIGNATION_TEXT` characters of it."""
        return " ".join(self._titled(_Title(self.scopes[scope].attachment, self._stage)).split())

    def _titled(self, title: _Title) -> str:
        """The text of *title*, worked out once.

        A title may show others, through ``{{attach:}}``, ``{{ref:}}`` or a term, up to :data:`_MAX_TITLE_DEPTH` inside one
        another; past that one reads as its id, and ``render-title-limit`` says so. So does a title that shows itself, and
        ``render-title-cycle`` says so, unless a heading is what closes the circle: under the ``none`` scheme that is the
        heading's to cut and report (:meth:`_designation`). What a title reads where something outside it cuts it (a heading,
        or its place in a chain too long) is not kept, up to :data:`_MAX_TITLE_WORK`: it is worked out again elsewhere."""
        known = self._titles_kept.get(title)
        if known is not None:
            return known
        opened = self._titles_pending.get(title)
        if opened is not None and not (self._stack_opened and self._stack_opened[-1] > opened):
            if self._stage == _FINAL and title.attachment is not None:
                with self._at(self.key_line("attachments", title.attachment, "title")):
                    self._warn("render-title-cycle",
                               f"The title of attachment '{printable(self._title_source(title)[0])}' shows itself, directly "
                               f"or through other titles or terms; where the circle closes it shows the attachment's id.")
            self._cut_at = min(self._cut_at, opened)
            return self._title_source(title)[0]
        if self._titles_open >= _MAX_TITLE_DEPTH:
            self._titles_short, self._cut_at = True, 0
            return self._title_source(title)[0]
        return self._title_worked_out(title)

    def _title_source(self, title: _Title) -> tuple[str, str, tuple[Any, ...]]:
        """What *title* reads inside itself, the title as written, and its place in the frontmatter."""
        at = title.attachment
        if at is None:
            return "", self.metadata.title, ("title",)
        attachment = self.metadata.attachments[at]
        return attachment.id, attachment.title or attachment.id, ("attachments", at, "title")

    def _title_worked_out(self, title: _Title) -> str:
        """The text of *title*, with no term open: what a term's text asks for is the whole title. How deep it is inside
        terms still counts (``_terms_below``)."""
        at = title.attachment
        _, written, key = self._title_source(title)
        state = self._terms_open, self._seen, self._cut, self._depends, self._terms_below
        pending, cut_at, before = self._titles_pending.get(title), self._cut_at, self._title_nodes
        self._terms_below += len(self._terms_open)
        self._terms_open, self._seen, self._cut = [], set(), set()
        self._titles_open += 1
        self._opened += 1
        self._title_nodes += 1 + len(written) // 16
        self._titles_pending[title], self._cut_at = self._opened, _UNCUT
        try:
            with self._in(0, reader=self._title_reader(at), when=self._presence(self.metadata.attachments[at].when)
                          if at is not None else ALWAYS):
                text = self._plain_value(written, *key)
                if len(text) > _MAX_DESIGNATION_TEXT:
                    text = text[:_MAX_DESIGNATION_TEXT].rstrip() + "\u2026"
                    if self._stage == _FINAL:
                        with self._at(self.key_line(*key)):
                            self._warn("render-title-limit",
                                       f"A reference that shows the title '{printable(text[:40])}...' shows only its first "
                                       f"{_MAX_DESIGNATION_TEXT} characters.")
            if self._cut_at < self._opened:
                cut_at = min(cut_at, self._cut_at)
                inside = self._stage == _DESIGNATING or (self._cut_at == 0 and self._opened > 1)
                if inside and self._spare(before):
                    return text
            self._titles_kept[title] = text
        finally:
            if pending is None:
                del self._titles_pending[title]
            else:
                self._titles_pending[title] = pending
            self._titles_open -= 1
            self._opened -= 1
            self._cut_at = cut_at
            self._terms_open, self._seen, self._cut, self._depends, self._terms_below = state
        return text

    def _spare(self, before: int) -> bool:
        """Whether a text need not be kept, though it is work done again if it is read elsewhere: what was done for it, since
        there were *before*, is counted against :data:`_MAX_TITLE_WORK`."""
        self._title_waste += self._title_nodes - before
        if self._title_waste < _MAX_TITLE_WORK:
            return True
        self._titles_short = True
        return False

    def _gather_titles(self, shown: Iterable[int]) -> None:
        """Work out the title of every part as a reference shows it, and those of the attachments *shown* as a link shows
        them, before any reference is resolved for good. No reference is ambiguous until the first are known, so what is
        wrong with one in a title is said where that is read again: as the heading of its attachment, or for a link to
        an attachment (whose text is worked out anew for that)."""
        same_title: dict[str, list[int]] = {}
        if len(self.scopes) > 1:
            for number in range(len(self.scopes)):
                same_title.setdefault(self._scope_title(number), []).append(number)
            self._titles_kept = {title: text for title, text in self._titles_kept.items() if title.attachment in self._scope_of}
        self._same_title = same_title
        for index in shown:
            self._titled(_Title(index, self._stage))

    def _cut_text(self, text: str) -> str:
        """*text*, a heading's designation, as a reference shows it: at most
        its first :data:`_MAX_DESIGNATION_TEXT` characters, so that a heading
        that is long as written cannot be pasted unbounded by thousands of
        references. An item or paragraph keeps its own piece after it."""
        if len(text) <= _MAX_DESIGNATION_TEXT:
            return text
        self._warn(
            "render-designation-limit",
            f"A reference to the heading '{printable(text[:40])}...' shows only its first "
            f"{_MAX_DESIGNATION_TEXT} characters: under the none scheme it refers to the heading's text, "
            f"which is longer.",
        )
        return text[:_MAX_DESIGNATION_TEXT].rstrip() + "\u2026"

    def _reference_text(self, designation: str) -> str:
        """What a reference shows for *designation*, formatted as the style asks."""
        return self.style.references.format.replace("{designation}", designation)

    def _record(self, designation: str, slot: _Slot) -> None:
        """Note that a numbered unit reads as *designation* (render-ref-ambiguous)."""
        space = self._space(self._scope, slot.kind != "section" and self._section_index is None)
        self.designation_slots.setdefault((space, designation), []).append(slot)

    def _space(self, scope: int, opening: bool) -> int:
        """The part of the document whose numbers a designation in *scope* is one of: that part itself where each is
        numbered on its own, and for what stands before a part's first heading (*opening*), whose lists start again
        in each; else the whole document, 0."""
        return scope if self.restart or opening else 0

    def _clashes(self, target: _Target) -> list[_Slot]:
        """The other numbered units that a reference to *target* may read as
        well, one of each kind and presence, in a document where both appear: units of the same designation,
        in the same part of the document where each is numbered on its own, or
        in one of the same title when the reference names it. Its own
        alternatives share its number and are not others; a second use of
        its identifier is left to the validator (anchor-duplicate). A hint,
        not a proof: units under exclusive conditions never appear together
        (§15.4), but where the reference itself stands is not considered."""
        slot, designation = target.slot, target.designation
        assert slot is not None
        if self._same_title is None:
            return []
        opening = target.section_index is None
        parts = [self._space(target.scope, opening)]
        if self._says_part(target.scope) and (self.restart or opening):
            title = self._scope_title(target.scope)
            parts = [*parts, *self._same_title[title]]
            if not title:  # nothing says that the number is not one of the reference's own part (see _scoped)
                parts.append(self._space(max(self._reader, 0), opening))
            parts = sorted(set(parts))
        elif self._reader < 0 and target.scope:  # nor in a title, whether the number is the document's (see _says_part)
            parts = sorted({*parts, self._space(0, opening)})
        pool = self._pools.get((tuple(parts), designation))
        if pool is None:
            pool = self._pools[tuple(parts), designation] = _Pool({}, {})
            for part in parts:
                for found in self.designation_slots.get((part, designation), ()):
                    pool.alike.setdefault((found.kind, found.presence), []).append(found)
                    pool.presences.setdefault(found.key, set()).add(found.presence)
        own = pool.presences.get(slot.key, ())
        clashes = []
        for (_, presence), alike in pool.alike.items():
            other = next((other for other in alike if other.key != slot.key
                          and not (slot.anchor and other.anchor == slot.anchor)), None)
            if other is not None and any(not self._exclusive(mine, presence) for mine in own):
                clashes.append(other)
        return clashes

    def _ambiguity_message(self, target_id: str, target: _Target, clashes: list[_Slot]) -> str:
        """render-ref-ambiguous, with advice for what clashes."""
        start = f"'{{{{ref: {target_id}}}}}' renders as '{target.designation}', which "
        kinds = {target.slot.kind} | {other.kind for other in clashes} if target.slot else set()
        if kinds == {"item"}:
            return (start + "another list item also reads as: each list starts again at its first number. "
                    "Make them one list, or refer to the item in words.")
        if "section" in kinds and self.textual:
            return (start + "another heading also reads as: the none scheme refers to a section by its "
                    "heading text. Rename one, or refer to it in words.")
        names = sorted({{"section": "a section", "paragraph": "a numbered paragraph", "item": "a list item"}[kind]
                        for kind in (other.kind for other in clashes)})
        return (start + f"{' or '.join(names)} also reads as. Refer to it in words, or change the style's "
                "numbering so that they differ.")

    def _term(self, directive: Directive, definition_id: str) -> Inline:
        term = self.result.index.definition_lookup.get(definition_id)
        if term is None:
            return FailureMarker(f"[UNDEFINED: {definition_id}]")
        label = directive.params.get("label")
        definition = self._definition(definition_id)
        key = definition.key if definition is not None else definition_id
        if key in self._terms_open:
            # A term that refers to itself, directly or through others: the
            # reference shows its label, else the id, and goes no further.
            text = label or definition_id
            self._seen.add(key)
            self._cut.add(key)
        else:
            self._seen.add(key)
            # The term as rendered at its definition; the validator's own
            # text (an empty term reads as its id, a definition not in the
            # body) is the fallback.
            text = label or self._term_text(definition_id, definition)
            if text == "":
                first = definition is None or key == definition_id
                text = self._plain_open(key, term) if first else definition_id
            if text is None:
                text = definition_id  # past the limits (see _while_open)
        # Settled once everything is resolved (see _settle_term_target).
        target = definition.anchor if definition is not None else DEFINITION_ANCHOR_PREFIX + definition_id
        return TermRef(text, target, self.style.definitions.term_style)

    def _term_text(self, definition_id: str, definition: _Definition | None) -> str | None:
        """The plain text of the term at *definition*, of *definition_id*,
        in the body or an attachment that is shown, as the reader sees it there: its Markdown, references,
        placeholders and other terms resolved exactly as at the definition
        (§7.3), not the validator's raw ``anchor.term``. Empty when the
        definition is not in the body.

        Worked out the first time it is needed and kept, which is once every
        target is registered and the placeholder types are known. Before that
        (a heading read as text by the ``none`` scheme, §13.3) a text-only pass
        stands in, which leaves references out, and while designations are
        worked out one that reads them (:meth:`_designate`); each is kept apart
        from the text of the later pass. Resolving the term gives out no anchor: a
        definition inside a term keeps its place in document order. The
        definition is open meanwhile, so a ``{{term:}}`` inside it, directly or
        through others, shows its label or id and goes no further (see
        :meth:`_while_open`). A text longer than :data:`_MAX_TERM_TEXT` is the
        definition id instead, and the Warning ``render-term-too-long`` says
        so, once per id. ``None`` is a term past the limits of
        :meth:`_while_open`."""
        if definition is None:
            return ""
        source, stage = definition.source, self._stage

        def work() -> str:
            # Worked out where the term is defined, whichever reference asks
            # first, so what it reports is at the definition.
            with self._here(definition.line), \
                    self._in(definition.scope, reader=self._reader, when=self._when | definition.presence):
                if stage != _FINAL:
                    text = self._title_text(source.children)
                else:
                    anchors = set(self.used_anchors)
                    try:
                        text = plain_text(self._resolve_inlines(source.children))
                    finally:
                        self.used_anchors = anchors
                if len(text) > _MAX_TERM_TEXT:
                    self._warn(
                        "render-term-too-long",
                        f"The term of '{printable(definition_id)}' is longer than {_MAX_TERM_TEXT} characters once "
                        f"its references are resolved; '{{{{term: {printable(definition_id)}}}}}' shows the "
                        f"definition id.",
                    )
                    return definition_id
                return text

        cache = (self.term_texts_early, self.term_texts_designating, self.term_texts)[stage]
        return self._while_open(cache, definition.key, work)

    def _plain_open(self, definition_id: str, term: str) -> str | None:
        """The validator's *term* text of a definition as plain text, with
        the definition marked open while its directives resolve."""
        key = f"{definition_id}\0{self._stage}"
        return self._while_open(self.term_texts_plain, definition_id, lambda: self._plain_value(term), key=key)

    def _while_open(self, cache: dict[str, list[_TermText]], definition_id: str, work: Callable[[], str],
                    *, key: str | None = None) -> str | None:
        """The text *work* gives with *definition_id* open, kept in *cache*
        (under *key*, default the id), so a chain of terms that each use the
        next one twice is worked out once per term, not once per use.

        What a text reads depends on which terms are open around it: a
        reference to an open term is cut short and shows its label or id. A
        kept text records the terms it named (``seen``) and those it was cut
        short at that were open *before* this one (``cut``: a cycle back
        through an enclosing term). It is reused only where exactly those of
        the terms it named are open, so it reads as it would if worked out
        afresh there. A text with a reference in it is reused only in the part
        of the document it was worked out for (``reader``), since how that is
        written depends on it (:meth:`_scoped`); one with a name in it that several parts have is reused only
        where the text is present under the same conditions (:meth:`_meant`). A cut at this term itself, or at one opened inside it, is
        its own business and does not count. Without a cycle every term is
        worked out once.

        A cycle can still ask for a great many different texts (k terms that
        each name all k have more ways round than any cache holds), so the work
        is limited. A text worked out when the cache already holds one for
        this term (for other open terms, or another part of the document) is a repeat, and the inline nodes
        resolved inside a repeat, nested ones included, are counted; first
        texts are free. Past :data:`_MAX_TERM_WORK` such nodes, with
        :data:`_MAX_TERM_DEPTH` terms open at once, or inside an open term (or
        while designations are worked out) at :data:`_MAX_NEST` levels (counted
        from the outermost open term), the
        result is ``None`` (the reference shows its label or id), and the
        Warning ``render-term-limit`` says so, once. While designations are
        worked out nothing is reported there: the walk notes it
        (:meth:`_limit_hit`), and ``render-designation-limit`` says so.
        """
        key = definition_id if key is None else key
        around = set(self._terms_open)
        for kept in cache.get(key, ()):
            if kept.seen & around == kept.cut and kept.site[0] in (None, self._reader) \
                    and kept.site[1] in (None, self._when):
                self._depends |= _ON_PART * (kept.site[0] is not None) | _ON_PRESENCE * (kept.site[1] is not None)
                self._seen |= kept.seen
                self._cut |= kept.cut
                return kept.text
        repeat = bool(cache.get(key))
        depth = self._terms_below + len(self._terms_open)
        too_nested = self._nest - self._nest_base >= _MAX_NEST and (depth or self._stage == _DESIGNATING)
        if depth >= _MAX_TERM_DEPTH or too_nested or (repeat and self._term_work >= _MAX_TERM_WORK):
            # Terms that refer to each other this deeply or this often are
            # not resolved further: like a cut, the reference shows its label
            # or id, and nothing is kept.
            if depth >= _MAX_TERM_DEPTH or too_nested:
                self._cut_at = 0
            if self._stage == _DESIGNATING:
                self._limit_hit()
            else:
                self._warn(
                    "render-term-limit",
                    "Defined terms refer to each other too deeply or too often to resolve fully; "
                    "some {{term:}} references show their definition id.",
                )
            return None
        self._repeating += repeat
        outermost = not depth
        outer_base = self._nest_base
        if outermost:
            self._nest_base = self._nest
        self._terms_open.append(definition_id)
        outer = self._seen, self._cut
        cut_at, self._cut_at, before = self._cut_at, _UNCUT, self._title_nodes
        self._opened += 1
        outer_depends, self._depends = self._depends, 0
        self._seen, self._cut = set(), set()
        try:
            text = work()
            seen, cut = frozenset(self._seen), frozenset(self._cut & around)
            inside = self._titles_open and self._cut_at < self._opened
            if not (inside and self._spare(before)) and len(cache.setdefault(key, [])) < _TERM_TEXTS_PER_TERM:
                cache[key].append(_TermText(text, seen, cut, self._site()))
        finally:
            self._depends |= outer_depends
            self._opened -= 1
            self._cut_at = min(cut_at, self._cut_at)
            self._repeating -= repeat
            self._terms_open.pop()
            self._nest_base = outer_base
            self._seen = outer[0] | self._seen
            self._cut = outer[1] | (self._cut & around)
        return text

    def _date(self, directive: Directive, value: str) -> Inline:
        if not is_valid_iso_date(value):
            return FailureMarker(f"[INVALID DATE: {value}]")
        return Value("date", self.formatter.date(value))

    def _money(self, directive: Directive, amount: str) -> Inline:
        currency = directive.params.get("currency")
        if not is_valid_money_amount(amount):
            return FailureMarker(f"[INVALID AMOUNT: {amount}]")
        if currency is not None and currency not in KNOWN_CURRENCIES:
            return FailureMarker(f"[UNKNOWN CURRENCY: {currency}]")
        return Value("money", self.formatter.money(amount, currency))

    def _party(self, directive: Directive, name: str) -> Inline:
        return self._named("party", name, self.result.index.party_lookup, directive)

    def _side(self, directive: Directive, name: str) -> Inline:
        return self._named("side", name, self.result.index.side_lookup, directive)

    def _named(self, kind: str, name: str, lookup: dict[str, str], directive: Directive) -> Inline:
        """``{{party:}}`` and ``{{side:}}`` (§13.5): failure markers first — a
        label never hides one (§11.5) — then the label, then the display name
        the validator resolved (§3.6)."""
        if not IDENTIFIER_RE.fullmatch(name):
            return FailureMarker(f"[INVALID {kind.upper()}: {name}]")
        if name not in lookup:
            return FailureMarker(f"[UNKNOWN {kind.upper()}: {name}]")
        key = self._side_key(name) if kind == "side" else self._party_key(name)
        return Value(kind, directive.params.get("label") or self._plain_value(lookup[name], *key))

    def _side_key(self, name: str) -> tuple[Any, ...]:
        """The frontmatter path of side *name*, or ``()``."""
        return next((("sides", i) for i, side in enumerate(self.metadata.sides) if side.name == name), ())

    def _party_key(self, name: str) -> tuple[Any, ...]:
        """The frontmatter path of party *name*, or ``()``."""
        return next((("sides", i, "parties", j) for i, side in enumerate(self.metadata.sides)
                     for j, party in enumerate(side.parties) if party.name == name), ())

    def _duration(self, directive: Directive, value: str) -> Inline:
        unit = directive.params.get("unit")
        if not is_positive_numeric(value):
            return FailureMarker(f"[INVALID DURATION: {value}]")
        if unit not in DURATION_UNITS:
            return FailureMarker(f"[INVALID DURATION UNIT: {unit}]" if unit else "[INVALID DURATION UNIT]")
        shown = self.formatter.format_duration(value, unit)
        if shown.english_fallback:
            # One Warning per locale and unit: _warn drops a repeat. A value
            # is never shown as a raw CLDR unit id (§10.5).
            self._warn("render-locale-fallback",
                       f"No CLDR pattern for '{DURATION_UNITS[unit]}' in '{self.formatter.tag}'; English used.")
        return Value("duration", shown.text)

    def _field(self, directive: Directive, value: str) -> Inline:
        field_type = directive.params.get("type")
        if not field_type or not IDENTIFIER_RE.fullmatch(field_type):
            return FailureMarker(f"[INVALID FIELD: {value}]" if value else "[INVALID FIELD]")
        return Value("field", value)

    def _placeholder_type(self, directive: Directive) -> str:
        """The effective type of a placeholder (§10.7): as written, else its
        declared question's, else ``text``."""
        declared = self.questions.get(directive.positional or "")
        declared_type = declared.get("type") if isinstance(declared, dict) else None
        return directive.params.get("type") or (declared_type if isinstance(declared_type, str) else None) or "text"

    def _placeholder(self, directive: Directive, placeholder_id: str) -> Inline:
        invalid = FailureMarker(f"[INVALID PLACEHOLDER: {placeholder_id}]" if placeholder_id else "[INVALID PLACEHOLDER]")
        if not IDENTIFIER_RE.fullmatch(placeholder_id):
            return invalid
        placeholder_type = self._placeholder_type(directive)
        declared = self.questions.get(placeholder_id)
        declared_type = declared.get("type") if isinstance(declared, dict) else None
        if isinstance(declared_type, str) and declared_type in DECISION_QUESTION_TYPES:
            return invalid  # a decision question's id is not a blank (§15.2)
        if placeholder_type not in VALID_PLACEHOLDER_TYPES or placeholder_id in self.inconsistent_placeholders:
            return invalid
        currency = directive.params.get("currency")
        if placeholder_type == "money" and currency is not None and currency not in KNOWN_CURRENCIES:
            return FailureMarker(f"[UNKNOWN CURRENCY: {currency}]")
        unit = directive.params.get("unit")
        if placeholder_type == "duration" and unit is not None and unit not in DURATION_UNITS:
            return FailureMarker(f"[INVALID DURATION UNIT: {unit}]")
        prompt = ""
        if self.style.placeholders.show_prompt and isinstance(declared, dict):
            prompt = str(declared.get("prompt") or "")
        # §13.5 rule 6: a style whose blank is empty offers no visual blank,
        # and neither does one of whitespace or format characters only
        # (U+200B zero-width space, U+FEFF, bidi controls): it shows nothing.
        blank = self.style.placeholders.blank
        if blank_has_fields(blank):
            name = placeholder_name(placeholder_id)
            question_prompt = declared.get("prompt") if isinstance(declared, dict) else None
            blank = fill_blank(blank, {
                "id": placeholder_id, "name": name,
                # One line: a prompt written over several lines must not break a heading or a table row.
                "prompt": " ".join(question_prompt.split()) if isinstance(question_prompt, str)
                and question_prompt.strip() else name})
        shows = any(not c.isspace() and unicodedata.category(c) != "Cf" for c in blank)
        return Blank(placeholder_id, blank if shows else f"[TBD: {placeholder_id}]", prompt)

    def _attach(self, directive: Directive, attachment_id: str) -> Inline:
        title = self.result.index.attachment_lookup.get(attachment_id)
        if title is None:
            return FailureMarker(f"[UNKNOWN ATTACHMENT: {attachment_id}]")
        meant = self._meant(self.attached.get(attachment_id))
        index = meant.index if meant is not None else None
        anchor = self.attachment_anchors.get(index) if index is not None else None
        if anchor is not None:
            href = "#" + anchor
        else:
            file = self.metadata.attachments[index].file if index is not None else ""
            href = file or None
            # A link to the file is a URL: its path is read as one (%2e%2e is
            # "..") and must be relative and within the root (§2.3), or the
            # attachment's title is text. A path with the same problem as
            # written is the same finding, reported once (see _references).
            with self._in(0):  # a path of the frontmatter, wherever it is referred to
                if href and self._reference(self._attachment_label(attachment_id), href, url=True,
                                            effect=_ATTACHMENT_EFFECT):
                    href = None
        text = directive.params.get("label")
        if not text:
            # As the attachment's own heading reads, wherever this stands (see _resolve_attachment).
            text = self._titled(_Title(index, self._stage)) if index is not None else title
        return Value("attach", text, href)

    def _choose(self, directive: Directive, question_id: str) -> Inline:
        invalid = FailureMarker(f"[INVALID CHOICE: {question_id}]" if question_id else "[INVALID CHOICE]")
        question = self.questions.get(question_id)
        if not isinstance(question, dict):
            return invalid
        if question.get("type") == "boolean":
            expected = {"true", "false"}
        elif question.get("type") == "choice" and isinstance(question.get("choices"), dict):
            expected = {str(value) for value in question["choices"]}
        else:
            return invalid
        if directive.duplicates or set(directive.params) != expected:
            return invalid
        empty = self.style.template_view.empty_choice
        options = tuple(value if value else empty for value in directive.params.values())
        return Choice(question_id, options, self.style.template_view.choice_separator)

    def _include(self, directive: Directive, path: str) -> Inline:
        # The path is a file reference (§2.3) whether or not the file is read:
        # the marker shows it as text, never as something to fetch.
        self._reference("Include path", path, effect="It is shown as text and never read.")
        # Includes are a Full-level capability (§17.4): never dropped silently.
        self._warn(
            "render-not-processed",
            f"'{{{{include: {path}}}}}' was not processed: file inclusion is beyond the Rendering "
            f"conformance level (§17.5).",
        )
        return FailureMarker(f"[NOT PROCESSED: include {path}]")

    def _def(self, directive: Directive, identifier: str) -> Inline | None:
        return None  # a {{def:}} with no quoted term: an Error; it shows nothing (§7.2)

    # -- frontmatter ----------------------------------------------------------

    def _plain_value(self, text: str, *key: Any) -> str:
        """A frontmatter string with its directives (placeholders, §3.10)
        resolved, as plain text. *key* is the path of the frontmatter value in
        the document, when the text is shown elsewhere (a title or a name
        in the body): what it reports is at that key, not where it is shown."""
        if "{{" not in text:
            return text
        with self._at(self.key_line(*key)) if key else nullcontext():
            return plain_text(self._resolve_inlines(plain_inlines(text)))

    def _frontmatter(self, text: str) -> tuple[Inline, ...]:
        return self._resolve_inlines(plain_inlines(text))

    def _effective_date(self) -> tuple[Inline, ...]:
        """The effective date as the title block shows it (a valid date formatted, any
        other text resolved), or nothing when the document has none."""
        if not self.metadata.effective_date:
            return ()
        with self._at(self.key_line("effective_date")):
            return self._date_or_text(self.metadata.effective_date)

    def _version(self) -> tuple[Inline, ...]:
        """The version as the title block shows it, or nothing when the document has none."""
        if not self.metadata.version:
            return ()
        with self._at(self.key_line("version")):
            return self._frontmatter(self.metadata.version)

    def _header(self, effective_date: tuple[Inline, ...],
                version: tuple[Inline, ...]) -> tuple[tuple[str, tuple[Inline, ...]], ...]:
        rows: list[tuple[str, tuple[Inline, ...]]] = []
        if self.style.title_block.effective_date and effective_date:
            rows.append((self.labels.effective_date or "", effective_date))
        if self.style.title_block.version and version:
            rows.append((self.labels.version or "", version))
        return tuple(rows)

    def _date_or_text(self, value: str) -> tuple[Inline, ...]:
        if is_valid_iso_date(value):
            return (Value("date", self.formatter.date(value)),)
        return self._frontmatter(value)

    def _sides(self) -> tuple[SideInfo, ...]:
        sides: list[SideInfo] = []
        for side_index, side in enumerate(self.metadata.sides):
            parties = tuple(self._party_info(side_index, party_index, party)
                            for party_index, party in enumerate(side.parties))
            label = self.result.index.side_lookup.get(side.name) or side.label or side.name
            with self._at(self.key_line("sides", side_index, "label")):
                sides.append(SideInfo(self._frontmatter(label), parties))
        return tuple(sides)

    def _party_info(self, side_index: int, party_index: int, party: Party) -> PartyInfo:
        party_path = ("sides", side_index, "parties", party_index)
        details: list[tuple[str, tuple[Inline, ...]]] = []
        if party.identification_number:
            with self._at_key(*party_path, "identification_number"):
                details.append((self.labels.identification_number or "", self._frontmatter(party.identification_number)))
        if party.date_of_birth:
            with self._at_key(*party_path, "date_of_birth"):
                details.append((self.labels.date_of_birth or "", self._date_or_text(party.date_of_birth)))
        if party.address:
            with self._at_key(*party_path, "address"):
                details.append((self.labels.address or "", self._frontmatter(party.address)))
        for index, custom in enumerate(party.custom_fields):
            with self._at_key(*self._custom_field_path(party_path, index, custom)):
                details.append((custom.label, self._frontmatter(custom.value)))
        for index, rep in enumerate(party.representatives):
            name, title = self._representative(party_path, index, rep)
            value = name + (Text(", "),) + title if name and title else name or title
            if value:
                details.append((self.labels.represented_by or "", value))
        return PartyInfo(
            name=self._party_name(party_path, party),
            details=tuple(details),
        )

    def _party_name(self, party_path: tuple[Any, ...], party: Party) -> tuple[Inline, ...]:
        """The name a party is shown by (§3.4): its legal name, else its label,
        else its name, at the key of the one shown."""
        field = "legal_name" if party.legal_name else "label" if party.label else "name"
        with self._at_key(*party_path, field):
            return self._frontmatter(party.legal_name or party.label or party.name)

    def _representative(self, party_path: tuple[Any, ...], index: int,
                        rep: Representative) -> tuple[tuple[Inline, ...], tuple[Inline, ...]]:
        """A representative's name and title (§3.4), each at its own key."""
        representative = (*party_path, "representatives", index)
        with self._at_key(*representative, "name"):
            name = self._frontmatter(rep.name)
        with self._at_key(*representative, "title"):
            title = self._frontmatter(rep.title)
        return name, title

    def _custom_field_path(self, party_path: tuple[Any, ...], index: int, custom: CustomField) -> tuple[Any, ...]:
        """The frontmatter path of a custom field's value (§3.4): its key in
        the party when the source writes one, else its ``value`` in the
        party's ``custom_fields`` list."""
        if self.key_line.has(*party_path, custom.label):
            return (*party_path, custom.label)
        return (*party_path, "custom_fields", index, "value")

    def _at_key(self, *path: Any) -> AbstractContextManager[None]:
        """:meth:`_here` for the frontmatter value at *path*: the line it is
        written at (a value merged in with ``<<`` is written where it is
        defined), else the line of the nearest key above it, the party's
        (§16.9)."""
        return self._here(self.key_line(*path))

    def _attachments(self) -> list[tuple[int, AttachmentPart]]:
        """The attachments that are shown (§13.8), each with its index, in
        declared order: one whose file is read by its content (put in when
        that is resolved), and any other as a placeholder that shows its title
        and names its file, unless the style omits those. One whose file was
        asked for and cannot be shown says so (§17.5), whatever the style."""
        parts: list[tuple[int, AttachmentPart]] = []
        for index, attachment in enumerate(self.metadata.attachments):
            drawn = index in self.annexes.drawn
            refused = self.annexes.refused.get(index)
            if self.style.attachments.render == "omit" and not drawn and refused is None:
                continue
            anchor = self._anchor(attachment.id)
            if anchor is None and self._part_names[index] != attachment.id and IDENTIFIER_RE.fullmatch(attachment.id):
                anchor = self._anchor(f"ld:{self._part_names[index]}", generated=True)
            self.attachment_anchors[index] = anchor
            parts.append((index, AttachmentPart(
                id=attachment.id,
                title=plain_inlines(attachment.title or attachment.id),
                file=fill_condition(self.labels.attachment_file or "{file}", attachment.file, key="file")
                if attachment.file and not drawn else "",
                anchor=anchor,
                condition_label=self._condition(attachment.when),
                preamble=() if refused is None else
                (Paragraph((FailureMarker(f"[NOT PROCESSED: attachment {refused}]"),)),),
            )))
        return parts

    def _signatures(self) -> tuple[SignatureParty, ...]:
        if not (self.style.signatures.enabled and self.metadata.include_signatures):
            return ()
        blocks: list[SignatureParty] = []
        for side_index, side in enumerate(self.metadata.sides):
            with self._at(self.key_line("sides", side_index, "label")):
                label = self._frontmatter(self.result.index.side_lookup.get(side.name) or side.label or side.name)
            for party_index, party in enumerate(side.parties):
                party_path = ("sides", side_index, "parties", party_index)
                # Where signature blocks are generated, legal_name MUST appear (§3.6).
                blocks.append(SignatureParty(
                    side=label,
                    name=self._party_name(party_path, party),
                    signatories=tuple(
                        self._representative(party_path, index, rep)
                        for index, rep in enumerate(party.representatives)
                    ),
                ))
        return tuple(blocks)

    # -- diagnostics ----------------------------------------------------------

    def _found(self, rule: str, level: str, message: str) -> Diagnostic:
        """A diagnostic of the renderer's, at the line being resolved, in the
        document's file (§16.9)."""
        return Diagnostic(rule=rule, level=level, message=message, **located(self.line, self.document.filename))

    def _warn(self, rule: str, message: str) -> None:
        """Report a Warning; the same one (rule and message) reported again is
        one, at the lowest line it was seen at."""
        record(self._found(rule, "warning", message), self.diagnostics)

    def _link_refused(self, href: str) -> None:
        """Report a link whose URL does not use a scheme links may use
        (:data:`~legaldown_render.urls.LINK_SCHEMES`) as ``render-link-refused``:
        the writers show its text and say nothing (ADR 0003), so the reader of
        the document would not otherwise know a link was lost."""
        shown = printable(unquote(href.strip()))
        self._warn(
            "render-link-refused",
            f"Link to '{shown}' is not rendered as a link: only http, https, mailto, tel, ftp, ftps, sftp, sip, "
            f"sips, sms, urn, geo, news and relative links are; its text is shown.",
        )

    def _reference(self, label: str, path: str, *, effect: str, url: bool = False,
                   shown: str | None = None) -> bool:
        """Check *path*, a file reference of the document (§2.3; *label* says
        which, e.g. "Include path"): True if it is not relative or leaves the
        document root, which is reported as the Core Error ``path-not-relative``
        or ``path-outside-root`` (§16.2), with *effect* saying what the renderer
        does instead (it never reads the file). *url* says the path is read as
        a URL (see :func:`~legaldown_render.urls.file_reference_problem`);
        *shown* is the path as the document wrote it, if that is not *path*.

        A report is left out when the validator made it already
        (:func:`~legaldown_render.diagnostics.covered_by`: its report of the
        path, at any line); one this resolver made is kept once, at the lowest
        line (:func:`~legaldown_render.diagnostics.record`). The
        validator quotes the path in its message as '<path>', as written (and
        an image's as it reads percent-decoded); matching the quoted form keeps
        a path that is a prefix of another ("/a" and "/ab") from being counted
        as already reported."""
        base = self.base
        if base is not None and self._directory:
            base = f"{base}/{self._directory}" if base != "." else self._directory
        problem = file_reference_problem(path, base=base, url=url)
        if problem is None:
            return False
        shown = path if shown is None else shown
        if problem == "not-relative":
            rule, what = "path-not-relative", ("is not relative (§2.3): file references are relative paths "
                                               "with no URI scheme.")
        else:
            rule, what = "path-outside-root", ("is outside the document root (§2.3): a file reference may "
                                               "not leave the root.")
        diagnostic = self._found(rule, "error", f"{label} '{printable(shown)}' {what} {effect}")
        if not covered_by(diagnostic, shown, self.result.diagnostics):
            record(diagnostic, self.diagnostics)
        return True

    @property
    def _directory(self) -> str:
        """The directory of the file being resolved, from the document's: what its paths are relative to (§2.3)."""
        return self.scopes[self._scope].directory if self._scope else ""

    def _attachment_label(self, attachment_id: str) -> str:
        return f"Attachment '{printable(attachment_id)}' file path"

    def _references(self) -> None:
        """Check the file references in the frontmatter (§2.3): each
        ``attachments[].file``, ``amends.file``, ``supersedes.file``, and
        ``translations`` value, at the line of its key. They are shown, never
        read: an attachment's path is the placeholder's text, and the
        amended and translated documents are not loaded below Full (§17.4).
        ``supersedes`` as a plain string describes the superseded document
        (§3.2) and is not a path."""
        metadata = self.metadata
        references: list[tuple[str, str, tuple[Any, ...], str]] = []
        for index, attachment in enumerate(metadata.attachments):
            references.append((self._attachment_label(attachment.id), attachment.file,
                               ("attachments", index, "file"), _ATTACHMENT_EFFECT))
        if metadata.amends is not None:
            references.append(("Amended document path", metadata.amends.file, ("amends", "file"), _NEVER_READ))
        if isinstance(metadata.supersedes, Amends):
            references.append(("Superseded document path", metadata.supersedes.file, ("supersedes", "file"),
                               _NEVER_READ))
        for language, path in metadata.translations.items():
            references.append((f"Translation '{printable(language)}' path", path, ("translations", language),
                               _NEVER_READ))
        for label, path, key, effect in references:
            if path:
                with self._at(self.key_line(*key)):
                    self._reference(label, path, effect=effect)


_HANDLERS: dict[str, Callable[[Resolver, Directive, str], Inline | None]] = {
    "ref": Resolver._ref,
    "term": Resolver._term,
    "def": Resolver._def,
    "date": Resolver._date,
    "money": Resolver._money,
    "party": Resolver._party,
    "side": Resolver._side,
    "duration": Resolver._duration,
    "field": Resolver._field,
    "placeholder": Resolver._placeholder,
    "attach": Resolver._attach,
    "choose": Resolver._choose,
    "include": Resolver._include,
}


def _section_unit(index: int) -> str:
    """The unit id of the section at *index* in document order (``Section.unit``)."""
    return f"s{index + 1}"


#: What numbers sections, in a unit's slot: the validator (its numbers).
_SECTIONS = object()


class _Counter:
    """Numbers sibling units in order (§13.2, §15.8). A unit joins the
    previous unit's number when it is an alternative to it: the same
    identifier, and a presence that excludes the presence of every unit
    already holding that number (§15.4). Only consecutive units *of this
    counter* are compared, as the validator does for sections: for the
    top-level paragraphs of a section, a list or table between two of them
    does not separate them."""

    def __init__(self, exclusive: Callable[[Presence, Presence], bool]) -> None:
        self.exclusive = exclusive
        self.count = 0
        self.identifier = ""
        self.holders: list[Presence] = []
        # The unit that first held the current number (see next).
        self.first_unit: str | None = None

    def new_list(self) -> None:
        """Go on counting in another list: its first unit is no alternative
        to the last unit of the list before, which is not its sibling."""
        self.identifier = ""
        self.holders = []

    def next(self, identifier: str, presence: Presence | None, unit: str) -> tuple[int, str | None]:
        """The number for the next unit, *unit*, and the unit that first held
        it when *unit* is a later alternative, else None. *presence* is None
        for a unit with no valid condition of its own, which is never an
        alternative."""
        if (presence is not None and identifier and identifier == self.identifier
                and all(self.exclusive(holder, presence) for holder in self.holders)):
            self.holders.append(presence)
            return self.count, self.first_unit
        self.count += 1
        self.identifier = identifier if presence is not None else ""
        self.holders = [presence] if presence is not None else []
        self.first_unit = unit
        return self.count, None


class _Pool(NamedTuple):
    """The numbered units that read alike in some parts of the document (:meth:`Resolver._clashes`)."""

    #: By kind and presence.
    alike: dict[tuple[str, Presence], list[_Slot]]
    #: When each unit, or an alternative of it, appears, by :attr:`_Slot.key`.
    presences: dict[tuple[object, object], set[Presence]]


class _Slot(NamedTuple):
    """Where a numbered unit's designation comes from, for render-ref-ambiguous."""

    #: What numbers the unit: its list's or paragraphs' _Counter, or
    #: _SECTIONS for a section (the validator numbers those).
    source: object
    #: Its number there; alternatives share one (§15.8).
    number: object
    #: When the unit appears (§15.3).
    presence: Presence
    #: "section", "paragraph", or "item".
    kind: str
    #: The identifier it anchors, or "".
    anchor: str

    @property
    def key(self) -> tuple[object, object]:
        """The unit and its alternatives: its source and number."""
        return (self.source, self.number)


def _compose(parts: tuple[tuple[str, str], ...], base: str) -> str:
    """The designation of an item or paragraph whose pieces are *parts* in a
    section designated *base*, under the ``none`` scheme: what
    ``_structure_list`` and ``_number_paragraph`` write for it, for a *base*
    that is not the one they were given."""
    designation = base
    for template, n in parts:
        designation = extend(designation, fill(template, n=n, section=base), textual=True)
    return designation


def _walk(inlines: tuple[Inline, ...]) -> Iterator[Inline]:
    """Every inline in *inlines*, and in the children of each."""
    for inline in inlines:
        yield inline
        children = getattr(inline, "children", None)
        if isinstance(children, tuple):
            yield from _walk(children)


def fill_condition(template: str, value: str, *, key: str = "condition") -> str:
    return template.replace("{" + key + "}", value)


_LABEL_FIELD_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def fill_fields(template: str, values: dict[str, str]) -> str:
    """*template* with each ``{field}`` of *values* filled, in one pass (a value
    holding ``{answer}`` is not filled again); any other braces are kept."""
    return _LABEL_FIELD_RE.sub(lambda match: values.get(match.group(1), match.group(0)), template)


def placeholder_name(placeholder_id: str) -> str:
    """A placeholder id as words, for ``{name}`` in ``placeholders.blank``:
    ``purchase-price`` is "Purchase price"."""
    words = " ".join(part for part in placeholder_id.split("-") if part)
    return words[:1].upper() + words[1:]


def _attribute_text(inlines: tuple[Inline, ...]) -> tuple[Inline, ...]:
    """*inlines* for a plain-text attribute (a title, alt text): a defined
    term there shows its term but is not the definition's anchor, since an
    attribute cannot hold one — however deeply it is nested."""
    out: list[Inline] = []
    for inline in inlines:
        if isinstance(inline, DefinitionSource):
            out.extend(_attribute_text(inline.children))
            continue
        children = getattr(inline, "children", None)
        if isinstance(children, tuple):
            inline = replace(inline, children=_attribute_text(children))
        out.append(inline)
    return tuple(out)


def resolve_tree(
    tree: RenderTree,
    document: Document,
    result: ValidationResult,
    style: Style,
    formatter: Formatter,
    base: str | None = None,
    annexes: Annexes | None = None,
) -> tuple[RenderTree, list[Diagnostic]]:
    """The resolved tree, and the diagnostics only rendering can produce.
    *base* is the document's directory relative to the document root (§2.3),
    or None when no root is configured; *annexes* are the attachments whose files
    were read."""
    resolver = Resolver(tree, document, result, style, formatter, base, annexes)
    resolved = resolver.run()
    return resolved, resolver.diagnostics


__all__ = ["DEFINITION_ANCHOR_PREFIX", "Resolver", "resolve_tree"]

