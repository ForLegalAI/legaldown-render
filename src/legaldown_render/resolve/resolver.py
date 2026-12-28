"""Stage 4: resolve the render tree (docs/architecture.md, docs/decisions/0003).

Resolution computes everything the specification leaves to render time and
writes it into the tree, so that writers only lay it out:

* **structure** — section numbers and designations (§13.1), list and
  paragraph labels (§13.2), and a collision-free output anchor for every
  section, item, paragraph, definition, and attachment (§5.6);
* **inlines** — every directive becomes display text: references (§13.3),
  terms (§7.3), values (§10), attachments (§6.4), and the template view of
  ``{{choose:}}`` (§T8). Anything that does not resolve becomes its bracketed
  marker: a failure marker (§13.5), or ``[NOT PROCESSED: ...]`` where a file that
  was not read may hold what it names (§17.2);
* **frontmatter** — the parties block (§3.6), the attachments (§13.8), and
  signature blocks (§2.2).

The validator has already reported every document-level Error for the
failures shown here, so the resolver only adds the diagnostics that need a
style template or a renderer: the renderer's own of the specification,
``ref-not-enumerated``, ``ref-ambiguous`` and ``content-not-rendered``;
``render-term-too-long`` for a term whose text is longer than a
``{{term:}}`` may show, ``render-term-limit`` for terms that refer to each other too deeply,
``render-text-limit`` for a heading or title that a reference shows cut short,
``render-parties-omitted`` and ``render-signatures-omitted`` for what the style leaves out (§13.7),
and the two file-reference rules of §2.3, for a path the validator does not report:
``path-not-relative`` for a path with a URI scheme or an absolute one, and
``path-outside-root`` for one that leaves the document root, when a root is
configured. They apply to every file reference: an ``{{include:}}``,
``attachments[].file``, ``amends.file``, a ``translations``
value, and an image. What the renderer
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
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, replace
from itertools import accumulate
from typing import Any, NamedTuple, TypeVar
from urllib.parse import unquote

from legaldown import Diagnostic, Document, Party, Representative, ValidationResult
from legaldown.grammar import (
    ALWAYS,
    DECISION_TYPES,
    DIRECTIVE_PARAMS,
    VALID_DURATION_UNITS,
    VALUE_TYPES,
    Presence,
    Questions,
    duration_problem,
    is_identifier,
    is_valid_iso_date,
    money_problem,
    parse_condition,
    slugify_identifier,
    text_problem,
)
from legaldown.syntax import Directive, iter_directives

from ..annexes import Annexes
from ..build import MAX_NESTING, body_sections, build_annex, plain_inlines
from ..diagnostics import KeyLines, covered_by, located, record
from ..errors import DocumentError
from ..style import Style, effective_labels
from ..style.model import (
    LevelFormat,
    blank_has_fields,
    fill_blank,
    section_qualified,
)
from ..tree import (
    AttachmentPart,
    Blank,
    Block,
    Choice,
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
    image_text,
    iter_located_block_inlines,
    map_tree_inlines,
    plain_text,
    unlinked,
)
from ..urls import file_reference_problem, is_empty_path, printable, rebased
from .numbering import PLAIN_PARAGRAPH, RENUMBERED, extend, fill, format_counter, formats_of, heading_levels
from .values import Formatter

#: Definition anchors are prefixed with a character no identifier can hold,
#: so they can never collide with a section or item anchor (§5.6).
DEFINITION_ANCHOR_PREFIX = "def:"
#: What the renderer does with a file reference that fails §2.3 (the rest of
#: a message of ``path-not-relative`` or ``path-outside-root``).
_NEVER_READ = "It is never read."

#: The attachments heading's anchor, with a colon for the same reason.
ATTACHMENTS_ANCHOR = "ld:attachments"

#: The longest plain text a ``{{term:}}`` may show, in characters. No real
#: defined term comes near it; one longer is a term that reads other terms
#: that read other terms (each reference repeating the text of the next, so a
#: short document can ask for a text of 2**n words), and its reference shows
#: the definition id instead (``render-term-too-long``). Checked as each term
#: text is built, so no text grows past the source plus the nested references
#: times this.
_MAX_TERM_TEXT = 1000

#: The most terms open inside one another, and the most inline levels (emphasis,
#: links) between the outermost and the innermost: past either, a ``{{term:}}``
#: shows its label or definition id and the Warning ``render-term-limit`` is
#: reported, or a long chain of terms would exhaust the stack.
_MAX_TERM_DEPTH = 32
_MAX_TERM_NEST = 60

#: The most inlines resolved to work out terms again, whose text depends on where it is read (:meth:`Resolver._term_text`).
_MAX_TERM_WORK = 200_000

#: The most characters of a heading (under the ``none`` scheme, §13.3) or of a
#: title that a reference shows, so that a long one cannot be pasted
#: unbounded by thousands of references (``render-text-limit``).
_MAX_SHOWN_TEXT = 1000


class _TermText(NamedTuple):
    """A term's text, the terms it named, and those open around it that it was cut short at
    (:meth:`Resolver._term_text`)."""

    text: str
    seen: frozenset[str]
    cut: frozenset[str]


@dataclass(frozen=True, slots=True)
class _Target:
    """What a ``{{ref:}}`` to an anchor resolves to."""

    #: Its designation (§13.3); None for a paragraph the style does not number.
    designation: str | None
    anchor: str | None
    #: The id (``Section.unit``, ``ListItem.unit``, ``Paragraph.unit``) of the
    #: section, item or paragraph the anchor is on.
    unit: str
    #: The section the anchor is in (a section's own index), None before a part's first heading.
    section_index: int | None = None
    #: The part of the document the anchor is in (``Resolver.scopes``), and when the unit it is on appears.
    scope: int = 0
    presence: Presence = ALWAYS


class _Definition(NamedTuple):
    """What a ``{{term:}}`` shows: the first ``{{def:}}`` of an id in a part of the document."""

    source: DefinitionSource
    line: int | None
    scope: int
    presence: Presence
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
    """A part of the document with numbers of its own: the body, or an attachment whose content is shown (§13.8)."""

    preamble: tuple[Block, ...]
    sections: tuple[Section, ...]
    #: The decimal number of each section within the part.
    numbers: tuple[str, ...]
    #: Its attachment's index, None for the body.
    attachment: int | None = None
    #: When the part appears: its attachment's condition (§T3).
    presence: Presence = ALWAYS
    #: The directory its paths are relative to, from the document's ("" for the document's own).
    directory: str = ""
    #: When each of its sections appears.
    presences: tuple[Presence, ...] = ()
    #: The index of the first of its sections among all the document's.
    first: int = 0


class _Owner(NamedTuple):
    """What the designation of a list's items is built on (§13.3): a section, a numbered paragraph, or an item."""

    designation: str
    unit: str | None
    #: Whether a piece added to it under the ``none`` scheme is set off by a space, since it is heading text.
    heading: bool = False


@dataclass(frozen=True, slots=True)
class _Place:
    """A section as the numbering of what stands directly in it needs it (§13.2), or an attachment before its first
    heading, which counts as one, or the preamble."""

    owner: _Owner
    presence: Presence
    #: The index of the section among all the document's, None before a part's first heading.
    index: int | None = None
    #: The level of the enumeration that a first-level list takes: 0, or under the mixed scheme as many as the
    #: levels of the section's heading that use the same sequence.
    level: int = 0
    #: Whether numbers of the form 5.1 may be used: not where they are the subsections', nor in the preamble.
    qualified: bool = False
    #: Whether paragraphs are numbered here: not in the preamble.
    numbered: bool = False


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
        # The parts of the document that have sections, the body first, the one being worked on, the part a text is
        # read in and when that is present (see _in).
        self.scopes: list[_Scope] = []
        self._scope = 0
        self._reader = 0
        self._when: Presence = ALWAYS
        # The directory of the document relative to the document root (§2.3),
        # or None when there is no root: the containment rule is then not checked.
        self.base = base
        self.document = document
        self.metadata = document.metadata
        self.result = result
        self.style = style
        self.formatter = formatter
        self.labels = effective_labels(style.labels, tree.language)
        self.formats = formats_of(style)
        self.textual = style.numbering.scheme == "none"
        self.diagnostics: list[Diagnostic] = []
        # The line (§16.9) of what is being resolved, which a diagnostic
        # names: see _at.
        self.line: int | None = None
        # The lines of frontmatter keys (once the document is checked against its source).
        self.key_line = KeyLines(document)
        questions = self.metadata.questions
        self.questions: dict[str, Any] = questions if isinstance(questions, dict) else {}
        self.decisions = Questions(questions)
        # Every unit an identifier is on, the first in each part of the document.
        self.targets: dict[str, list[_Target]] = {}
        self.used_anchors: set[str] = set()
        # For ref-ambiguous: the numbered units — sections, paragraphs, list
        # items — that read as a designation, by the part they are in, each with its kind.
        self.designated: dict[tuple[int, str], list[tuple[str, str]]] = {}
        # What _survey finds: the placeholder ids used with conflicting types, the first {{def:}} of an id in
        # each part, the identifiers that references name, and the section of the body from which on the numbers may
        # be others, since a file included there is not read (None: nowhere, -1: from the preamble).
        self.inconsistent_placeholders: set[str] = set()
        self.definitions: dict[str, list[_Definition]] = {}
        self.referenced: set[str] = set()
        self.unsettled: int | None = None
        # Whether part of the document is not read, which may declare what a reference names (§17.2), and the attachments
        # of which that is so because their file nests too deeply.
        self.incomplete = bool(self.annexes.unread)
        self._deep: set[int] = set()
        # The identifiers the validator names in the findings of a rule (see _reported).
        self._reports: dict[str, frozenset[str]] = {}
        # The text of a term where it is read (see _term_text), and the terms being worked out.
        self._term_texts: dict[tuple[str, int, Presence], list[_TermText]] = {}
        self._terms_open: list[str] = []
        # The terms worked out once, the inlines resolved where one is worked out again, and whether one is.
        self._terms_known: set[str] = set()
        # Since the text being worked out began: the terms it named, and those it was cut short at.
        self._seen: set[str] = set()
        self._cut: set[str] = set()
        self._term_work = 0
        self._repeating = False
        # Whether what is resolved is a string of the frontmatter, where a {{choose:}} is an Error (§T5).
        self._in_frontmatter = False
        # Inline levels being resolved inside one another, and those at which the outermost open term began.
        self._nest = 0
        self._nest_base = 0
        # The sections whose heading a reference shows cut short, and the title of each part as a reference shows it.
        self._cut_sections: set[int] = set()
        self._titles: list[str] = []
        # Whether a list holds the target of a reference, by its id() (see _is_needed).
        self._needed: dict[int, bool] = {}
        # How many item and paragraph unit ids have been given out (see _unit).
        self._units = 0
        # The attachments of each id (attachments that exclude each other may share one, §T4), and by index: what is
        # unique to it in the anchors of its content, and the anchor of its title.
        self.attached: dict[str, list[_Attached]] = {}
        self._part_names: list[str] = []
        self.attachment_anchors: dict[int, str | None] = {}
        # Which of several units of one name is meant, by where (see _meant).
        self._chosen: dict[tuple[int, int, Presence], int] = {}

    # -- entry point ----------------------------------------------------------

    def run(self) -> RenderTree:
        self._references()
        self.scopes = self._parts()
        self._name_attachments()
        self._survey()
        shown = self._attachments()
        structured = self._structure_all()
        self._titles = [self._shown_title(scope.attachment) for scope in self.scopes]
        # In document order, so that the first of several definitions of a
        # term is the one that keeps its anchor.
        resolved_parts: list[tuple[tuple[Block, ...], tuple[Section, ...]]] = []
        for index, (opening, sections) in enumerate(structured):
            scope = self.scopes[index]
            with self._in(index):
                resolved_parts.append((
                    tuple(self._resolve_block(block) for block in opening),
                    tuple(self._resolve_section(section, presence)
                          for section, presence in zip(sections, scope.presences, strict=True))))
        preamble, body = resolved_parts[0]
        contents = {scope.attachment: part for scope, part in zip(self.scopes, resolved_parts, strict=True)}
        attachments = tuple(self._resolve_attachment(index, part, contents.get(index)) for index, part in shown)
        with self._at(self.key_line("title")):
            title = self._frontmatter_inlines(self.tree.title)
        with self._at(self.key_line("subtitle")):
            subtitle = self._frontmatter_inlines(self.tree.subtitle)
        effective_date = self._field("effective_date")
        version = self._field("version")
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
            sides=self._sides(),
            attachments=attachments,
            attachments_label=self.labels.attachments or "",
            contents=self._contents(body, attachments),
            contents_label=self.labels.contents or "",
            formats=self.formats,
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
        # A {{term:}} links to its definition only if that definition was
        # given an anchor: definitions in alt text are not.
        return map_tree_inlines(resolved, self._settle_term_target)

    def _parts(self) -> list[_Scope]:
        """The body, then each attachment whose content is shown, in declared order."""
        parts = [_Scope(self.tree.preamble, self.tree.sections, tuple(s.number for s in body_sections(self.result)))]
        drawn = dict(self.annexes.drawn)
        unread = dict(self.annexes.unread)
        attachments = self.metadata.attachments
        for at, annex in sorted(self.annexes.drawn.items()):
            try:
                preamble, sections = build_annex(annex.document, annex.markers, annex.identifiers,
                                                 language=self.tree.language, file=annex.path)
            except DocumentError:
                # It nests too deeply, which stops only the file it is in.
                del drawn[at]
                unread[at] = attachments[at].file
                self._deep.add(at)
                continue
            parts.append(_Scope(preamble, sections, annex.numbers, at,
                                self._presence(attachments[at].when), annex.path.rpartition("/")[0]))
        self.annexes = Annexes(drawn, unread)
        starts = accumulate((len(part.sections) for part in parts), initial=0)
        return [replace(part, presences=self._section_presences(part), first=first)
                for part, first in zip(parts, starts, strict=False)]

    def _name_attachments(self) -> None:
        scopes = {scope.attachment: number for number, scope in enumerate(self.scopes)}
        for index, attachment in enumerate(self.metadata.attachments):
            known = self.attached.setdefault(attachment.id, [])
            known.append(_Attached(index, scopes.get(index, -1), self._presence(attachment.when)))
            # No identifier is empty, so the name of a later one reads as nothing else does in an anchor.
            self._part_names.append(attachment.id if len(known) == 1 else f"{attachment.id}::{len(known)}")

    def _section_presences(self, scope: _Scope) -> tuple[Presence, ...]:
        """When each section of *scope* appears (§T3): its own level as written, clamped to 1-5 (§4.1), decides which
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

    def _unit(self) -> str:
        """The unit id of the next item or paragraph, in document order."""
        self._units += 1
        return f"u{self._units}"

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
        with self._at(self.key_line("attachments", index, "title")):
            return replace(attachment, title=self._frontmatter_inlines(attachment.title), preamble=preamble,
                           sections=sections)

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

    # -- survey ---------------------------------------------------------------

    def _survey(self) -> None:
        """One pass over the tree before resolving: see the attributes it fills."""
        for number, scope in enumerate(self.scopes):
            for block in scope.preamble:
                self._survey_block(block, None, number, scope.presence)
            for section, around in zip(scope.sections, scope.presences, strict=True):
                for block in section.blocks:
                    self._survey_block(block, section.line, number, around)
        self.incomplete = self.incomplete or bool(self.annexes.unread)
        # The validator lists every placeholder with the type written there; a declared question has one type (§T2).
        types: dict[str, set[str]] = {}
        for identifier, kind in self.result.index.values.placeholders:
            if kind in VALUE_TYPES and self.decisions.type(identifier) is None:
                types.setdefault(identifier, set()).add(kind)
        self.inconsistent_placeholders = {identifier for identifier, found in types.items() if len(found) > 1}
        body = self.scopes[0]
        for index, blocks in enumerate((body.preamble, *(section.blocks for section in body.sections)), start=-1):
            if any(_is_include(block) for block in blocks):
                self.unsettled = index
                break

    def _survey_block(self, block: Block, line: int | None, scope: int, presence: Presence) -> None:
        for inline, at, when in self._written(block, line, presence):
            if isinstance(block, DraftingNote) and isinstance(inline, DefinitionSource):
                continue  # an Error that declares nothing: assembly removes it with the note (§T6)
            self._survey_inline(inline, at, scope, when)

    def _survey_inline(self, inline: Inline, line: int | None, scope: int, presence: Presence) -> None:
        if isinstance(inline, DefinitionSource):
            # The first definition of an id in a part is the one the validator's lookup and the anchor keep; attachments
            # of which only one is ever present may each hold one (§T4).
            identifier = self._definition_id(inline)
            known = self.definitions.setdefault(identifier, [])
            if not known or known[-1].scope != scope:
                anchor = DEFINITION_ANCHOR_PREFIX + identifier
                at = self.scopes[scope].attachment
                if known and at is not None:
                    anchor = self._scoped_anchor(at, anchor)
                known.append(_Definition(inline, line, scope, presence, anchor))
        elif isinstance(inline, DirectiveSource) and not inline.directive.malformed and inline.directive.positional:
            if inline.directive.name == "ref":
                self.referenced.add(inline.directive.positional)
            elif inline.directive.name == "include":
                self.incomplete = True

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
        (§T4), and the first keeps the anchor. A name from the document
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
                known.append(replace(target, scope=self._scope))

    def _meant(self, known: list[_Named] | None) -> _Named | None:
        """Which of the units of one name in different parts of the document is meant where that is written. Units that
        never appear together may share a name (§T4), so it is one that can appear when the reference does, that of
        the reference's own part first; where none can, its own part's, or the first."""
        if not known:
            return None
        if len(known) == 1:
            return known[0]
        # Worked out once for a part and a presence: a document may refer to one any number of times.
        site = id(known), self._scope, self._when
        position = self._chosen.get(site)
        if position is None:
            own = next((at for at, unit in enumerate(known) if unit.scope == self._scope), None)
            if own is not None and self.decisions.together(known[own].presence, self._when):
                position = own
            else:
                position = next((at for at, unit in enumerate(known)
                                 if self.decisions.together(unit.presence, self._when)), own or 0)
            self._chosen[site] = position
        return known[position]

    # -- structure: numbering, labels, anchors ---------------------------------

    def _structure_all(self) -> list[tuple[tuple[Block, ...], tuple[Section, ...]]]:
        """The opening and the sections of every part of the document (:attr:`scopes`), numbered and labelled, part
        after part, so that an identifier two of them share is the anchor of the unit in the first."""
        out = []
        for number, scope in enumerate(self.scopes):
            with self._in(number):
                sections = self._number_sections(scope)
                attached = scope.attachment is not None
                # The preamble is no section (§4.4). In an attachment, what stands before the first heading is numbered as
                # in one, whose subsections the headings are (§13.8).
                opening = _Place(_Owner("", None), scope.presence, qualified=attached and not sections, numbered=attached)
                preamble = self._structure_blocks(scope.preamble, opening)
                structured = []
                for at, (section, presence) in enumerate(zip(sections, scope.presences, strict=True)):
                    place = _Place(
                        _Owner(section.designation or "", section.unit, heading=True), presence, index=scope.first + at,
                        level=section.level - 1 if self.style.numbering.scheme == "mixed" else 0,
                        qualified=not (at + 1 < len(sections) and sections[at + 1].level > section.level), numbered=True)
                    structured.append(replace(section, blocks=self._structure_blocks(section.blocks, place)))
                out.append((preamble, tuple(structured)))
        return out

    def _number_sections(self, scope: _Scope) -> list[Section]:
        """The sections of *scope*, numbered.

        The numbers are the validator's own (``result.index.sections``),
        so a rendered number and a reference to it always agree with the
        validator: alternatives share a number (§T8), and a skipped
        heading level counts as 1. The style only formats them, the n-th
        part of a number ("2.1" has two) with the n-th level format. A
        section's rendered level is how many parts its number has, so its
        number format, heading, and heading style always go together.

        Under the ``none`` scheme a section is designated by its heading's text (§13.3), which is plain (§4.1).
        """
        levels = heading_levels(self.style.numbering)
        open_units: list[tuple[int, str]] = []  # (level, unit) of the sections a section is inside
        first_unit: dict[str, str] = {}  # section number -> unit of the first section that has it
        out: list[Section] = []
        for index, (section, decimal, presence) in enumerate(
                zip(scope.sections, scope.numbers, scope.presences, strict=True), start=scope.first):
            parts = [int(part) for part in decimal.split(".")]
            label = None
            if self.textual:
                designation = " ".join(plain_text(section.title).split())
                if len(designation) > _MAX_SHOWN_TEXT:
                    designation = _cut(designation)
                    self._cut_sections.add(index)
            else:
                designation = ""
                for position, counter in enumerate(parts):
                    fmt = levels[min(position, len(levels) - 1)]
                    designation = extend(designation, fill(fmt.ref, n=format_counter(counter, fmt.counter)),
                                         spaced=False)
                fmt = levels[min(len(parts), len(levels)) - 1]
                label = fill(fmt.label, n=format_counter(parts[-1], fmt.counter), path=designation)
            anchor = self._anchor(section.identifier)
            unit = _section_unit(index)
            self._designate(designation, "section", unit, index)
            self._register(section.identifier, _Target(designation, anchor, unit, index, presence=presence))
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

    def _designate(self, designation: str, kind: str, unit: str, index: int | None) -> None:
        """Note that a numbered unit in section *index* reads as *designation* (ref-ambiguous). Not where the numbers may be
        others, since a file included there is not read (§17.2), and not in a template (§T1.2)."""
        if not self.tree.is_template and not self._is_unsettled(self._scope, index):
            self.designated.setdefault((self._scope, designation), []).append((kind, unit))

    def _is_unsettled(self, scope: int, index: int | None) -> bool:
        return scope == 0 and self.unsettled is not None and (-1 if index is None else index) >= self.unsettled

    def _presence(self, condition: str) -> Presence:
        """The presence a unit's own *condition* adds: empty when there is
        none, or when it is not a valid test of a declared decision question
        (condition-invalid, which the validator reports)."""
        parsed = parse_condition(condition) if condition else None
        return ALWAYS if parsed is None or self.decisions.condition_problem(parsed) else frozenset({parsed})

    def _structure_blocks(self, blocks: tuple[Block, ...], place: _Place) -> tuple[Block, ...]:
        """The blocks that stand directly in *place*, numbered and labelled."""
        paragraphs = _Counter(self.decisions)
        qualified = _Counter(self.decisions)
        owner = place.owner  # what a list belongs to: the last numbered paragraph before it, else the section (§13.3)
        out: list[Block] = []
        for block in blocks:
            if isinstance(block, Paragraph) and block.top_level:
                block, owner = self._structure_paragraph(block, place, paragraphs, owner)
            elif isinstance(block, List):
                block = self._structure_list(block, place, owner, 0, place.presence, qualified)
            else:
                block = self._structure_quote(block)
            out.append(block)
        return tuple(out)

    def _own_presence(self, condition: str, enclosing: Presence) -> Presence | None:
        """A conditional unit's full presence, or None when it has no valid
        condition of its own (and so cannot be an alternative)."""
        own = self._presence(condition)
        return enclosing | own if own else None

    def _structure_paragraph(self, block: Paragraph, place: _Place, counter: _Counter, owner: _Owner
                             ) -> tuple[Paragraph, _Owner]:
        """A top-level paragraph of *place*, and what a list after it belongs to: *owner* where it has no number."""
        own = self._own_presence(block.condition, place.presence)
        presence = place.presence if own is None else own
        unit = self._unit()
        fmt: LevelFormat | None = None
        if self.style.paragraphs.numbered and place.numbered and not _is_include(block):
            fmt = self.style.paragraphs.format
            if section_qualified(fmt) and not place.qualified:
                fmt = PLAIN_PARAGRAPH  # 5.1, 5.2, ... are the subsections (§13.2)
        designation = label = shares = None
        number = None
        if fmt is not None:
            number, shares = counter.next(block.anchor_id, own, unit)
            designation, label = self._numbered(fmt, number, place.owner, place)
            self._designate(designation, "paragraph", unit, place.index)
            owner = _Owner(designation, unit)
        anchor = None
        if block.anchor_id and place.numbered:
            anchor = self._anchor(block.anchor_id)
            self._register(block.anchor_id, _Target(designation, anchor, unit, place.index, presence=presence))
        return replace(block, label=label, anchor=anchor, unit=unit, parent_unit=place.owner.unit, number=number,
                       shares_number_with=shares, format=fmt), owner

    def _numbered(self, fmt: LevelFormat, number: int, owner: _Owner, place: _Place) -> tuple[str, str]:
        """The designation and the label of the unit that is *number* among those of *owner* in *place*."""
        n = format_counter(number, fmt.counter)
        section = place.owner.designation
        designation = extend(owner.designation, fill(fmt.ref, n=n, section=section), spaced=self.textual and owner.heading)
        # Where there is no section number the count stands alone (§13.2).
        return designation, fill(fmt.label, n=n, section="" if self.textual else section, path=designation)

    def _structure_quote(self, block: Block) -> Block:
        """A block that holds no units: a quote's lists are reproduced as written (§8.4)."""
        match block:
            case Quote(blocks=blocks):
                return replace(block, blocks=tuple(self._structure_quote(child) for child in blocks))
            case DraftingNote(blocks=blocks):
                return replace(block, blocks=tuple(self._structure_quote(child) for child in blocks),
                               label=self.labels.drafting_note)
            case List(items=items):
                return self._structure_written(block, items, 0)
        return block

    def _structure_written(self, block: List, items: tuple[ListItem, ...], depth: int) -> List:
        inner: list[ListItem] = []
        for item in items:
            unit = self._unit()  # before those of what it holds: ids follow the document
            inner.append(replace(item, unit=unit, blocks=tuple(
                self._structure_written(child, child.items, depth + 1) if isinstance(child, List)
                else self._structure_quote(child) for child in item.blocks)))
        return replace(block, items=tuple(inner), enumerated=block.ordered, family="written" if block.ordered else "bullet",
                       depth=depth)

    def _list_level(self, block: List, place: _Place, depth: int) -> int | None:
        """The level of the enumeration that a list *depth* lists deep in *place* takes (§13.2), -1 for the
        section-qualified one; None for a list that is not enumerated."""
        enumeration = self.style.enumeration
        if block.ordered:
            if enumeration.ordered == "renumber":
                return None
        elif not enumeration.enabled and not self._is_needed(block):
            return None  # (a reference needs the designation of one of its items, in the default formats)
        if place.qualified and self.formats.qualified is not None:
            return depth - 1
        return place.level + depth

    def _is_needed(self, block: List) -> bool:
        """Whether *block* holds the target of a reference, directly or in a nested list."""
        known = self._needed.get(id(block))
        if known is None:
            known = self._needed[id(block)] = any(
                item.anchor_id in self.referenced
                or any(self._is_needed(child) for child in item.blocks if isinstance(child, List))
                for item in block.items)
        return known

    def _structure_list(self, block: List, place: _Place, owner: _Owner, depth: int, presence: Presence,
                        qualified: _Counter) -> List:
        """*block*, *depth* lists deep in *place*, its items numbered under *owner*. Every list begins at 1; only
        items with the section's number go on through the section, counted by *qualified*."""
        level = self._list_level(block, place, depth)
        family: ListFamily = "enumerated" if level is not None else "renumber" if block.ordered else "bullet"
        fmt = self.formats.qualified if level == -1 else RENUMBERED if family == "renumber" else None
        if level is not None and level >= 0:
            fmt = self.formats.enumerated[level % len(self.formats.enumerated)]
        counter = _Counter(self.decisions)
        if level == -1:
            # Its number is complete in itself, whatever paragraph stands before it (§13.3).
            counter, owner = qualified, place.owner
            counter.new_list()
        items: list[ListItem] = []
        for item in block.items:
            unit = self._unit()
            # An item's nested blocks are present only when the item is.
            inner = presence | self._presence(item.condition)
            designation = label = shares = None
            number = None
            within = owner
            if fmt is not None:
                number, shares = counter.next(item.anchor_id, self._own_presence(item.condition, presence), unit)
                designation, label = self._numbered(fmt, number, owner, place)
                self._designate(designation, "item", unit, place.index)
                within = _Owner(designation, unit)
            anchor = None
            if item.anchor_id and place.numbered:
                anchor = self._anchor(item.anchor_id)
                self._register(item.anchor_id, _Target(designation, anchor, unit, place.index, presence=inner))
            children = tuple(
                self._structure_list(child, place, within, depth + 1, inner, qualified) if isinstance(child, List)
                else self._structure_quote(child) for child in item.blocks)
            items.append(replace(item, blocks=children, label=label, anchor=anchor, unit=unit, number=number,
                                 parent_unit=owner.unit, shares_number_with=shares))
        return replace(block, items=tuple(items), enumerated=fmt is not None, family=family, depth=depth,
                       level=level or 0, format=fmt)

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
            case Quote(blocks=blocks) | DraftingNote(blocks=blocks):
                return replace(block, blocks=tuple(self._resolve_block(child) for child in blocks))
            case Table(header=header, rows=rows):
                return replace(block, header=tuple(resolve(cell) for cell in header),
                               rows=tuple(tuple(resolve(cell) for cell in row) for row in rows))
        return block

    def _resolve_item(self, item: ListItem) -> ListItem:
        with self._here(item.line), self._present(self._presence(item.condition)):
            return replace(item, blocks=tuple(self._resolve_block(child) for child in item.blocks),
                           condition_label=self._condition(item.condition))

    def _condition(self, condition: str) -> str | None:
        """The label of a conditional unit (§T8): the style's label for the
        condition's shape (``labels.condition_true`` and the others) when it
        sets one, else ``labels.condition``. A condition the validator rejects
        (condition-invalid) always takes ``labels.condition``."""
        if not condition:
            return None
        parsed = parse_condition(condition)
        if parsed is not None and not self.decisions.condition_problem(parsed):
            shape = ("condition_is_not" if parsed.negated else "condition_is") if parsed.value is not None \
                else ("condition_false" if parsed.negated else "condition_true")
            template = getattr(self.labels, shape)
            if template is not None:
                values = {"question": parsed.question, "condition": condition}
                if parsed.value is not None:
                    values["answer"] = self._answer_label(parsed.question, parsed.value)
                return fill_fields(template or "{condition}", values)
        return (self.labels.condition or "{condition}").replace("{condition}", condition)

    def _answer_label(self, question: str, value: str) -> str:
        """The label *question* gives *value* in its ``choices`` (§T2), on one
        line; the value id when the label is blank, or when another choice reads
        the same, so that two conditions never read alike (§T8)."""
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
        self._term_work += len(inlines) * self._repeating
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
        marks = self.style.definitions.quotation_marks
        match inline:
            case DirectiveSource(directive=directive):
                return self._directive(directive)
            case DefinitionSource():
                return self._defined(inline)
            case Emphasis(children=children):
                return Emphasis(self._resolve_inlines(children))
            case Strong(children=children):
                return Strong(self._resolve_inlines(children))
            case Link(children=children, title=title):
                # What it leads to is judged by the writers and the validator (``urls.is_link_target``).
                return replace(inline, children=self._resolve_inlines(children),
                               title=self._resolve_inlines(_attribute_text(title, marks)))
            case Image(src=src, children=children, title=title):
                image = replace(inline, src=rebased(src, self._directory),
                                children=self._resolve_inlines(_attribute_text(children, marks)),
                                title=self._resolve_inlines(_attribute_text(title, marks)))
                # markdown-it has percent-encoded the path ("C:\\x" reads
                # "C:%5Cx"); it is read as the URL it is, and shown as written.
                # Without a path there is no picture: <img src=""> would request the page itself.
                if is_empty_path(src) or self._reference("Image path", src, url=True, shown=unquote(src),
                                                         effect="The image is not shown."):
                    # §2.3: an image path is relative and within the document
                    # root, so a remote, absolute or outside image is never
                    # fetched or embedded. Its alt text stands in (§8.7).
                    self._not_rendered(f"the image '{printable(unquote(src))}' is not shown; its alt text stands in its place"
                                       if plain_text(image.children).strip() else
                                       f"the image '{printable(unquote(src))}' is not shown, and has no alt text")
                    return image_text(replace(image, src=src))
                return image
            case _:
                return inline

    def _defined(self, source: DefinitionSource) -> tuple[Inline, ...]:
        """A term where it is defined, in its quotation marks unless the style leaves them out (§7.2)."""
        anchor = None
        if not self._terms_open:  # a definition inside a term keeps its place in document order
            known = self.definitions.get(self._definition_id(source), ())
            mine = next((definition for definition in known if definition.source is source), None)
            anchor = self._anchor(mine.anchor, generated=True) if mine is not None else None
        term = DefinedTerm(self._resolve_inlines(source.children), anchor, self.style.definitions.style)
        if not self.style.definitions.quotation_marks:
            return (term,)
        return (Text(source.opening), term, Text(source.closing))

    def _definition_id(self, source: DefinitionSource) -> str:
        return source.directive.positional or slugify_identifier(source.term)

    def _directive(self, directive: Directive) -> Inline | None:
        name, value = directive.name, directive.positional
        if name not in DIRECTIVE_PARAMS:
            return FailureMarker(f"[UNKNOWN DIRECTIVE: {name}]")
        label = directive.params.get("label") if "label" in DIRECTIVE_PARAMS[name] else None
        if directive.malformed or (label is not None and (not label.strip() or holds_directive(label))):
            return FailureMarker(f"[INVALID DIRECTIVE: {name}]")
        return _HANDLERS[name](self, directive, value or "")

    def _reported(self, rule: str) -> frozenset[str]:
        """The identifiers that the validator's findings of *rule* are about: the first that each quotes (a later one is
        what it suggests in its place)."""
        known = self._reports.get(rule)
        if known is None:
            known = self._reports[rule] = frozenset(
                quoted.group(1) for d in self.result.diagnostics
                if d.rule == rule and (quoted := _QUOTED_RE.search(d.message)) is not None)
        return known

    def _missing(self, name: str, identifier: str, rule: str, marker: str) -> Inline:
        """The marker of a ``{{ref:}}`` or ``{{term:}}``, *name*, to an identifier that is not found (§13.5, §17.2): that
        of *rule*, the validator's Error, or where a file that is not read may declare it, that of content that is not
        rendered."""
        if not is_identifier(identifier) or identifier in self._reported(rule):
            return _marker(marker, identifier)
        # An attachment's identifier is never what a reference may name (§5.6). A term the validator neither finds nor
        # reports is one an unread file may declare, also an earlier document of an amendment (§7.5).
        if name == "term" or (self.incomplete and identifier not in self.attached):
            self._not_rendered(f"'{{{{{name}: {identifier}}}}}' is not resolved: a file that is not read may declare "
                               f"'{identifier}'")
            return FailureMarker(f"[NOT PROCESSED: {name} {identifier}]")
        if identifier not in self.attached:
            # The validator finds it where nothing has an anchor in the output.
            record(self._found(rule, "error", f"'{identifier}' names nothing that is rendered"), self.diagnostics)
        return _marker(marker, identifier)

    def _ref(self, directive: Directive, target_id: str) -> Inline:
        target = self._meant(self.targets.get(target_id))
        if target is None:
            return self._missing("ref", target_id, "ref-broken", "BROKEN REF")
        if target.designation is None:
            record(self._found("ref-not-enumerated", "error",
                               f"'{target_id}' is a paragraph that the style does not number: number the paragraphs, "
                               f"or make it a section or a list item (§13.3)"), self.diagnostics)
            return _marker("BROKEN REF", target_id)
        self._check_ambiguous(target_id, target)
        designation = target.designation
        if target.section_index in self._cut_sections:
            self._warn_cut(designation[:40])
        text = self.style.references.format.replace("{designation}", designation)
        before = after = ""
        title = self._titles[target.scope] if target.scope != self._reader else ""
        if title:
            first, _, last = self.style.references.scoped.partition("{reference}")
            fields = {"scope": title, "reference": text}
            before, after = fill_fields(first, fields), fill_fields(last, fields)
        return CrossRef(before + text + after, target.anchor or "", target.unit,
                        None if target.section_index is None else _section_unit(target.section_index), before, after)

    def _check_ambiguous(self, target_id: str, target: _Target) -> None:
        """Report a reference that reads as one to another section, numbered paragraph or list item would
        (``ref-ambiguous``, §13.3). One into another part of the document reads its title too, which several may have."""
        if self._is_unsettled(target.scope, target.section_index):
            return
        scopes = [target.scope] if target.scope == self._reader else [
            number for number, title in enumerate(self._titles)
            if number != self._reader and title == self._titles[target.scope]]
        kinds = {kind for scope in scopes for kind, unit in self.designated.get((scope, target.designation or ""), ())
                 if unit != target.unit}
        if not kinds:
            return
        names = {"section": "another section", "paragraph": "another numbered paragraph", "item": "another list item"}
        others = " and ".join(name for kind, name in names.items() if kind in kinds)
        advice = "join the lists, give one a subsection of its own, or number the paragraphs" if kinds == {"item"} \
            else "rename one of them" if self.textual and "section" in kinds else "change one of them, or the style's numbering"
        self._warn("ref-ambiguous", f"'{{{{ref: {target_id}}}}}' is rendered as '{target.designation}', and so would "
                                    f"{others} be: {advice} (§13.3)")

    def _shown_title(self, attachment: int | None) -> str:
        """The title of a part of the document as a reference into it shows it, on one line."""
        key: tuple[Any, ...] = ("title",) if attachment is None else ("attachments", attachment, "title")
        if attachment is None:
            source = self.tree.title
        else:
            declared = self.metadata.attachments[attachment]
            source = plain_inlines(declared.title if declared.title.strip() else declared.id)
        with self._at(self.key_line(*key)):
            title = " ".join(plain_text(self._frontmatter_inlines(source)).split())
            if len(title) > _MAX_SHOWN_TEXT and len(self.scopes) > 1:
                self._warn_cut(title[:40])
        return _cut(title)

    def _warn_cut(self, begins: str) -> None:
        self._warn("render-text-limit", f"A reference shows only the first {_MAX_SHOWN_TEXT} characters of the heading or "
                                        f"title '{printable(begins)}...'")

    def _term(self, directive: Directive, definition_id: str) -> Inline:
        label = directive.params.get("label")
        definition = self._meant(self.definitions.get(definition_id))
        imported = self.result.index.definition_lookup.get(definition_id) if definition is None else None
        if definition is None and imported is None:
            if label and definition_id in self._reported("amend-term-unresolvable"):
                return TermRef(label, None, self.style.definitions.term_style)  # §7.5
            return self._missing("term", definition_id, "term-undefined", "UNDEFINED")
        text = label or (imported if definition is None else self._term_text(definition_id, definition)) or definition_id
        # Settled once everything is resolved (see _settle_term_target).
        return TermRef(text, definition.anchor if definition else None, self.style.definitions.term_style)

    def _term_text(self, definition_id: str, definition: _Definition) -> str | None:
        """The plain text of the term at *definition*, as the reader sees it there: its Markdown, references,
        placeholders and other terms resolved (§7.3), not the validator's raw ``anchor.term``.

        Worked out the first time it is needed and kept, for the part of the document it is read in, which decides
        how a reference in it is written, and, where several parts have one name, for what is present there
        (:meth:`_meant`). A term that refers to itself, directly or through others, shows its label or id there (None),
        so what a text reads depends on the terms open around it: a kept one is used again only where exactly those of
        the terms it named are open that cut it short, and a circle reads the same whichever of its terms is used first.
        So does one past :data:`_MAX_TERM_DEPTH`, :data:`_MAX_TERM_NEST` or :data:`_MAX_TERM_WORK`, which
        ``render-term-limit`` says, and one longer than :data:`_MAX_TERM_TEXT` (``render-term-too-long``). What it
        reports is at the definition, whichever reference asks first."""
        self._seen.add(definition.anchor)
        if definition.anchor in self._terms_open:
            self._cut.add(definition.anchor)
            return None
        when = self._when if len(self.scopes) > 1 else ALWAYS
        key = definition.anchor, self._reader, when
        around = frozenset(self._terms_open)
        for kept in self._term_texts.get(key, ()):
            if kept.seen & around == kept.cut:
                self._seen |= kept.seen
                self._cut |= kept.cut
                return kept.text
        repeat = definition.anchor in self._terms_known
        if len(self._terms_open) >= _MAX_TERM_DEPTH or (repeat and self._term_work >= _MAX_TERM_WORK) or (
                self._terms_open and self._nest - self._nest_base >= _MAX_TERM_NEST):
            self._warn("render-term-limit", "Defined terms refer to each other too deeply or too often to resolve fully; "
                                            "some {{term:}} references show their definition id.")
            return None
        outer = self._nest_base, self._repeating, self._seen, self._cut
        self._seen, self._cut = set(), set()
        if not self._terms_open:
            self._nest_base = self._nest
        self._repeating = self._repeating or repeat
        self._terms_known.add(definition.anchor)
        self._terms_open.append(definition.anchor)
        try:
            with self._here(definition.line), \
                    self._in(definition.scope, reader=self._reader, when=self._when | definition.presence):
                text = plain_text(self._resolve_inlines(definition.source.children))
                if len(text) > _MAX_TERM_TEXT:
                    self._warn("render-term-too-long",
                               f"The term of '{printable(definition_id)}' is longer than {_MAX_TERM_TEXT} characters once "
                               f"its references are resolved; '{{{{term: {printable(definition_id)}}}}}' shows the "
                               f"definition id.")
                    text = definition_id
            # (A cut at this term itself, or at one opened in it, is its own business.)
            kept = _TermText(text, frozenset(self._seen), around & self._cut)
            self._term_texts.setdefault(key, []).append(kept)
        finally:
            self._terms_open.pop()
            self._nest_base, self._repeating, self._seen, self._cut = outer
        self._seen |= kept.seen
        self._cut |= kept.cut
        return text

    def _date(self, directive: Directive, value: str) -> Inline:
        if not is_valid_iso_date(value):
            return _marker("INVALID DATE", value)
        return Value("date", self.formatter.date(value))

    def _money(self, directive: Directive, value: str) -> Inline:
        # A parameter ``currency`` is the syntax of an earlier version (old-syntax, §16.13).
        if "currency" in directive.params or money_problem(value):
            return _marker("INVALID AMOUNT", value)
        amount, currency = value.split()
        return Value("money", self.formatter.money(amount, currency))

    def _duration(self, directive: Directive, value: str) -> Inline:
        if "unit" in directive.params or duration_problem(value):
            return _marker("INVALID DURATION", value)
        number, unit = value.split()
        unit = unit.removesuffix("s")
        shown = self.formatter.duration(number, unit)
        if shown is None:
            self._warn("render-locale-fallback", f"There is no pattern for '{unit}' in '{self.formatter.tag}'; the duration "
                                                 "is written as in the source.")
            shown = self.formatter.written_duration(number, unit)
        return Value("duration", shown)

    def _text(self, directive: Directive, value: str) -> Inline:
        if directive.positional is None or holds_directive(value):
            return _marker("INVALID TEXT", value)
        return Value("text", value)

    def _party(self, directive: Directive, party_id: str) -> Inline:
        name = self.result.index.party_lookup.get(party_id)
        if name is None:
            return _marker("UNKNOWN PARTY", party_id)
        path = next((("parties", at, "legal_name") for at, party in enumerate(self.metadata.parties)
                     if party.id == party_id), ())
        return Value("party", directive.params.get("label") or self._plain_value(name if name.strip() else party_id, *path))

    def _placeholder(self, directive: Directive, placeholder_id: str) -> Inline:
        invalid = _marker("INVALID PLACEHOLDER", placeholder_id)
        # The type of a declared question, or else that written here (§T2).
        written = directive.params.get("type", "text")
        kind = self.decisions.type(placeholder_id) or written
        if not is_identifier(placeholder_id) or written not in VALUE_TYPES or kind in DECISION_TYPES \
                or placeholder_id in self.inconsistent_placeholders:
            return invalid
        currency, unit = directive.params.get("currency"), directive.params.get("unit")
        if kind == "money" and currency is not None and not is_currency(currency):
            return invalid
        if kind == "duration" and unit is not None and unit not in VALID_DURATION_UNITS:
            return invalid
        declared = self.questions.get(placeholder_id)
        asked = declared.get("prompt") if isinstance(declared, dict) else None
        prompt = asked if isinstance(asked, str) else ""
        # A style whose blank is empty offers no visual blank (§13.5),
        # and neither does one of whitespace or format characters only
        # (U+200B zero-width space, U+FEFF, bidi controls): it shows nothing.
        blank = self.style.placeholders.blank
        if blank_has_fields(blank):
            name = placeholder_name(placeholder_id)
            # One line: a prompt written over several lines must not break a heading or a table row.
            blank = fill_blank(blank, {"id": placeholder_id, "name": name, "prompt": " ".join(prompt.split()) or name})
        shows = any(not c.isspace() and unicodedata.category(c) != "Cf" for c in blank)
        return Blank(placeholder_id, blank if shows else f"[TBD: {placeholder_id}]",
                     prompt if self.style.placeholders.show_prompt else "")

    def _attach(self, directive: Directive, attachment_id: str) -> Inline:
        meant = self._meant(self.attached.get(attachment_id))
        if meant is None or not attachment_id:
            return _marker("UNKNOWN ATTACHMENT", attachment_id)
        attachment = self.metadata.attachments[meant.index]
        key = "number" if attachment.number.strip() else "title"
        text = directive.params.get("label") or self._plain_value(
            getattr(attachment, key).strip(), "attachments", meant.index, key) or attachment_id
        # One that the style leaves out is not in the output to link to.
        anchor = self.attachment_anchors.get(meant.index)
        return Value("attach", text, f"#{anchor}" if anchor else None)

    def _choose(self, directive: Directive, question_id: str) -> Inline:
        answers = self.decisions.answers(question_id)
        if self._in_frontmatter or not answers or set(directive.params) != set(answers) \
                or any(text_problem(phrase.strip()) for phrase in directive.params.values() if phrase.strip()):
            return _marker("INVALID CHOICE", question_id)
        empty = self.style.template_view.empty_choice
        options = tuple(directive.params[answer] or empty for answer in directive.params)
        return Choice(question_id, options, self.style.template_view.choice_separator)

    def _include(self, directive: Directive, path: str) -> Inline:
        # The path is a file reference (§2.3) whether or not the file is read:
        # the marker shows it as text, never as something to fetch.
        self._reference("Include path", path, effect="It is shown as text and never read.")
        self._not_rendered(f"the file '{printable(path)}' of an '{{{{include:}}}}' is not read, and a marker stands in its "
                           "place")
        return FailureMarker(f"[NOT PROCESSED: include {path}]" if path else "[NOT PROCESSED: include]")

    def _def(self, directive: Directive, identifier: str) -> Inline | None:
        return None  # a {{def:}} with no quoted term: an Error; it shows nothing (§7.2)

    # -- frontmatter ----------------------------------------------------------

    def _plain_value(self, text: str, *key: Any) -> str:
        """A frontmatter string with its placeholders (§3.10)
        resolved, as plain text. *key* is the path of the frontmatter value in
        the document, when the text is shown elsewhere (a title or a name
        in the body): what it reports is at that key, not where it is shown."""
        if "{{" not in text:
            return text
        with self._at(self.key_line(*key)) if key else nullcontext():
            return plain_text(self._frontmatter(text))

    def _frontmatter(self, text: str) -> tuple[Inline, ...]:
        return self._frontmatter_inlines(plain_inlines(text))

    def _frontmatter_inlines(self, inlines: tuple[Inline, ...]) -> tuple[Inline, ...]:
        outer, self._in_frontmatter = self._in_frontmatter, True
        try:
            return self._resolve_inlines(inlines)
        finally:
            self._in_frontmatter = outer

    def _field(self, name: str) -> tuple[Inline, ...]:
        """The frontmatter field *name*, to which the specification gives no meaning (§3.7), as the title block shows it
        where the style asks for it: a valid date formatted, any other text or number as it is; nothing when the document
        has none."""
        value = self.metadata.fields.get(name)
        if value is None or isinstance(value, (dict, list, tuple, bool)) or not str(value).strip():
            return ()
        with self._at(self.key_line(name)):
            return self._date_or_text(str(value))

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

    def _groups(self) -> list[tuple[tuple[Inline, ...], list[tuple[int, Party]]]]:
        """The parties by ``side`` (§3.3), a party without one in a group of its own, in the order of the first party of
        each: the text of the side, and the parties with their positions in the frontmatter."""
        groups: dict[str | int, list[tuple[int, Party]]] = {}
        for index, party in enumerate(self.metadata.parties):
            groups.setdefault(party.side if party.side.strip() else index, []).append((index, party))
        out = []
        for side, parties in groups.items():
            with self._at_key("parties", parties[0][0], "side"):
                out.append((self._frontmatter(side) if isinstance(side, str) else (), parties))
        return out

    def _sides(self) -> tuple[SideInfo, ...]:
        """The parties block (§3.6). A style that leaves it out is not silent about it (§13.7)."""
        if self.metadata.parties and not self.style.title_block.parties:
            with self._at(self.key_line("parties")):
                self._warn("render-parties-omitted", "The style leaves out the parties block (title_block.parties): names, "
                                                     "addresses and numbers of the parties are printed only where the text "
                                                     "gives them.")
            return ()
        return tuple(SideInfo(label, tuple(self._party_info(index, party) for index, party in parties))
                     for label, parties in self._groups())

    def _party_info(self, index: int, party: Party) -> PartyInfo:
        path = ("parties", index)
        details: list[tuple[str, tuple[Inline, ...]]] = []
        if party.identification_number:
            with self._at_key(*path, "identification_number"):
                details.append((self.labels.identification_number or "", self._frontmatter(party.identification_number)))
        if party.date_of_birth:
            with self._at_key(*path, "date_of_birth"):
                details.append((self.labels.date_of_birth or "", self._date_or_text(party.date_of_birth)))
        if party.address:
            with self._at_key(*path, "address"):
                details.append((self.labels.address or "", self._frontmatter(party.address)))
        for at, representative in enumerate(party.representatives):
            name, title = self._representative(path, at, representative)
            value = name + (Text(", "),) + title if name and title else name or title
            if value:
                details.append((self.labels.represented_by or "", value))
        return PartyInfo(name=self._party_name(index, party), details=tuple(details))

    def _party_name(self, index: int, party: Party) -> tuple[Inline, ...]:
        """The name a party is shown by (§3.4): its legal name, or without one, which is an Error, its id."""
        with self._at_key("parties", index, "legal_name"):
            return self._frontmatter(party.legal_name if party.legal_name.strip() else party.id)

    def _representative(self, party: tuple[Any, ...], index: int,
                        representative: Representative) -> tuple[tuple[Inline, ...], tuple[Inline, ...]]:
        """A representative's name and title (§3.5), each at its own key."""
        path = (*party, "representatives", index)
        with self._at_key(*path, "name"):
            name = self._frontmatter(representative.name)
        with self._at_key(*path, "title"):
            title = self._frontmatter(representative.title)
        return name, title

    def _at_key(self, *path: Any) -> AbstractContextManager[None]:
        """:meth:`_here` for the frontmatter value at *path*: the line it is
        written at (a value merged in with ``<<`` is written where it is
        defined), else the line of the nearest key above it, the party's
        (§16.9)."""
        return self._here(self.key_line(*path))

    def _attachments(self) -> list[tuple[int, AttachmentPart]]:
        """The attachments that are shown (§13.8), each with its index, in
        declared order: a LegalDown file by its content (put in when
        that is resolved), or a marker where it is not read (§17.2), and any other as a slip sheet with its title
        and the name of its file, unless the style omits those."""
        parts: list[tuple[int, AttachmentPart]] = []
        for index, attachment in enumerate(self.metadata.attachments):
            name = printable(attachment.title or attachment.id)
            legaldown = index in self.annexes.drawn or index in self.annexes.unread
            with self._at(self.key_line("attachments", index, "file")):
                if index in self.annexes.unread:
                    file, deep = f"the file '{printable(attachment.file)}' of the attachment '{name}'", index in self._deep
                    if deep:  # an Error, as the renderer's limits on the text of the files are
                        record(self._found("render-attachment-limit", "error",
                                           f"{file} nests lists, quotes, and inline formatting more than {MAX_NESTING} "
                                           "levels deep"), self.diagnostics)
                    self._not_rendered(f"{file} is not {'rendered' if deep else 'read'}; a marker stands in its place")
                elif self.style.attachments.render == "omit" and not legaldown:
                    self._not_rendered(f"the style leaves out the attachment '{name}' (attachments.render: omit)")
                    continue
            anchor = self._anchor(attachment.id)
            if anchor is None and self._part_names[index] != attachment.id and is_identifier(attachment.id):
                anchor = self._anchor(f"ld:{self._part_names[index]}", generated=True)
            self.attachment_anchors[index] = anchor
            parts.append((index, AttachmentPart(
                id=attachment.id,
                title=plain_inlines(attachment.title or attachment.id),
                file="" if legaldown else re.split(r"[/\\]", attachment.file.rstrip("/\\"))[-1],
                anchor=anchor,
                condition_label=self._condition(attachment.when),
                preamble=(Paragraph((FailureMarker(f"[NOT PROCESSED: attachment {self.annexes.unread[index]}]"),)),)
                if index in self.annexes.unread else (),
            )))
        return parts

    def _signatures(self) -> tuple[SignatureParty, ...]:
        """A place to sign for every party but one with ``signs: false`` (§2.2)."""
        signing = [(label, [(index, party) for index, party in parties if party.signs])
                   for label, parties in self._groups()]
        if not self.style.signatures.enabled:
            if any(parties for _, parties in signing):
                with self._at(self.key_line("parties")):
                    self._warn("render-signatures-omitted", "The style leaves out the signature blocks (signatures.enabled) "
                                                            "of the parties, which sign the document.")
            return ()
        return tuple(
            SignatureParty(
                side=label,
                name=self._party_name(index, party),
                signatories=tuple(self._representative(("parties", index), at, representative)
                                  for at, representative in enumerate(party.representatives)),
            )
            for label, parties in signing for index, party in parties)

    # -- diagnostics ----------------------------------------------------------

    def _found(self, rule: str, level: str, message: str) -> Diagnostic:
        """A diagnostic of the renderer's, at the line being resolved, in the
        document's file (§16.9)."""
        return Diagnostic(rule=rule, level=level, message=message, **located(self.line, self.document.filename))

    def _warn(self, rule: str, message: str) -> None:
        """Report a Warning; the same one (rule and message) reported again is
        one, at the lowest line it was seen at."""
        record(self._found(rule, "warning", message), self.diagnostics)

    def _not_rendered(self, message: str) -> None:
        """Report content of the document that is not in the output (§17.2)."""
        self._warn("content-not-rendered", message)

    def _reference(self, label: str, path: str, *, effect: str, url: bool = False,
                   shown: str | None = None) -> bool:
        """Check *path*, a file reference of the document (§2.3; *label* says
        which, e.g. "Include path"): True if it is not relative or leaves the
        document root, which is reported as the Error ``path-not-relative``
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
        ``attachments[].file``, ``amends.file``, and ``translations`` value, at the line of its key."""
        metadata = self.metadata
        references: list[tuple[str, str, tuple[Any, ...], str]] = []
        for index, attachment in enumerate(metadata.attachments):
            references.append((self._attachment_label(attachment.id), attachment.file,
                               ("attachments", index, "file"), _NEVER_READ))
        if metadata.amends is not None:
            references.append(("Amended document path", metadata.amends.file, ("amends", "file"), _NEVER_READ))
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
    "duration": Resolver._duration,
    "text": Resolver._text,
    "placeholder": Resolver._placeholder,
    "attach": Resolver._attach,
    "choose": Resolver._choose,
    "include": Resolver._include,
}

#: What a message of the validator quotes.
_QUOTED_RE = re.compile(r"'([^']*)'")
_FIELD_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _marker(words: str, value: str) -> FailureMarker:
    """A failure marker (§13.5), which has no colon where the directive has no value (§11.5)."""
    return FailureMarker(f"[{words}: {value}]" if value else f"[{words}]")


def holds_directive(text: str) -> bool:
    """Whether *text*, the value of a directive, holds the beginning of another, which it must not (§10.6, §11.5)."""
    return next(iter_directives(text.replace("\\", " ")), None) is not None  # (a backslash hides none here)


def is_currency(code: str) -> bool:
    """Whether *code* can be a currency's: three capital letters, recognized or not (§10.3)."""
    return not money_problem(f"1 {code}")


def _is_include(block: Block) -> bool:
    """Whether *block* is a paragraph that is an ``{{include:}}`` (§12.1)."""
    return isinstance(block, Paragraph) and any(
        isinstance(inline, DirectiveSource) and inline.directive.name == "include" and not inline.directive.malformed
        for inline in block.inlines)


def _section_unit(index: int) -> str:
    """The unit id of the section at *index* in document order (``Section.unit``)."""
    return f"s{index + 1}"


def _cut(text: str) -> str:
    """*text*, a heading or a title, as a reference shows it: at most its first :data:`_MAX_SHOWN_TEXT` characters."""
    return text if len(text) <= _MAX_SHOWN_TEXT else text[:_MAX_SHOWN_TEXT].rstrip() + "\u2026"


class _Counter:
    """Numbers sibling units in order (§13.2, §T8). A unit joins the
    previous unit's number when it is an alternative to it: the same
    identifier, and a presence that excludes the presence of every unit
    already holding that number (§T4). Only consecutive units *of this
    counter* are compared, as the validator does for sections: for the
    top-level paragraphs of a section, a list or table between two of them
    does not separate them."""

    def __init__(self, decisions: Questions) -> None:
        self.decisions = decisions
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
                and not any(self.decisions.together(holder, presence) for holder in self.holders)):
            self.holders.append(presence)
            return self.count, self.first_unit
        self.count += 1
        self.identifier = identifier if presence is not None else ""
        self.holders = [presence] if presence is not None else []
        self.first_unit = unit
        return self.count, None


def fill_fields(template: str, values: dict[str, str]) -> str:
    """*template* with each ``{field}`` of *values* filled, in one pass (a value
    holding ``{answer}`` is not filled again); any other braces are kept."""
    return _FIELD_RE.sub(lambda match: values.get(match.group(1), match.group(0)), template)


def placeholder_name(placeholder_id: str) -> str:
    """A placeholder id as words, for ``{name}`` in ``placeholders.blank``:
    ``purchase-price`` is "Purchase price"."""
    words = " ".join(part for part in placeholder_id.split("-") if part)
    return words[:1].upper() + words[1:]


def _attribute_text(inlines: tuple[Inline, ...], marks: bool) -> tuple[Inline, ...]:
    """*inlines* for a plain-text attribute (a title, alt text): a defined
    term there shows its term, in its quotation *marks*, but is not the definition's anchor, since an
    attribute cannot hold one — however deeply it is nested."""
    out: list[Inline] = []
    for inline in inlines:
        if isinstance(inline, DefinitionSource):
            term = _attribute_text(inline.children, marks)
            out.extend((Text(inline.opening), *term, Text(inline.closing)) if marks else term)
            continue
        children = getattr(inline, "children", None)
        if isinstance(children, tuple):
            inline = replace(inline, children=_attribute_text(children, marks))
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
