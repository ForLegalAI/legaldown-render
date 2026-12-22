"""The LegalDown attachment files of a document: read, checked, and put in one numbering and one namespace with it
(§12.4, §13.8, docs/decisions/0009).

The renderer opens no file. A caller gives ``RenderOptions.resolve``, a function from the path an attachment declares to
its text; without one an attachment is drawn as a placeholder, as at the Rendering level (§17.3).

Everything here is worked out with the validator's public API. Three questions need the document and its annexes
together, and the validator's index answers them for the body alone:

* the **identifiers** its headings get: an automatic one yields to any explicit anchor and to an earlier heading,
  in whichever file that is (§5.5);
* the **anchors and conditions** of a paragraph or an item that stands before an annex's first heading;
* the **numbers** of an annex's sections.

The first is read from a *combined document* of their headings (:func:`_combine`), in which every annex is a section headed
by its attachment; the others from the annex alone, under the document's metadata. Nothing else is taken from these
validations: what is wrong with the files is reported by the one validation of the document itself, which names each
finding's own file and line.
"""
from __future__ import annotations

import posixpath
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from hashlib import sha256

import yaml
from legaldown import (
    Attachment,
    Block,
    Diagnostic,
    Document,
    LoadFile,
    Metadata,
    PlacedMarker,
    Section,
    ValidationResult,
    is_template,
    parse,
    validate,
)
from legaldown.files import loader_identity
from legaldown.grammar import LEGALDOWN_EXTENSIONS, parse_condition

from .build import normalize_source
from .diagnostics import key_line
from .urls import file_reference_problem, printable

#: The most annex text read in one render, in characters, a file counted once for every attachment that declares it: a
#: short document can name one long file any number of times. Far beyond any real contract.
MAX_ANNEX_TEXT = 5_000_000

#: The same in lines. The validator checks references across no more than 50,000 blocks and 200,000 lines of attachment
#: files: a file it left out would be drawn while every reference into it is reported as broken. A block has a line of
#: its own, so what is within this is within both.
MAX_ANNEX_LINES = 50_000

#: What makes a file no annex (§12.4, §15.3): it is reported by the validator, once, and by the other name where the
#: document includes the file too. It is not drawn.
_NO_ANNEX = frozenset({"attachment-has-frontmatter", "attachment-has-h1", "include-has-frontmatter", "include-has-h1",
                       "template-fragment-invalid"})


class AnnexReader:
    """The reader the validator and the assembler are given: *resolve*, asked for the files *document* declares as
    attachments and for no other, once each.

    They would also ask for its includes and for the document it amends, which the renderer does not process (§17.5): a
    reference into an included fragment would then be valid to the validator and broken in the output. Those are
    answered as files that are not there; :meth:`own` drops what the validator says of it, since the renderer
    reports each include itself (``render-not-processed``).

    A file that would take the text of the annexes past :data:`MAX_ANNEX_TEXT` or :data:`MAX_ANNEX_LINES` is answered as
    not there too, so that the validator, which works through every declaration, is not given it either; it is in
    :attr:`excess`. So is, without asking for it, a path that leaves the document's directory or is not relative as
    the renderer reads paths, which is more strictly than the validator does: ``.. `` is ``..`` on Windows."""

    def __init__(self, resolve: LoadFile, document: Document) -> None:
        self._resolve = resolve
        self._declared = Counter(path for a in document.metadata.attachments if (path := annex_path(a.file)))
        self._size = self._lines = 0
        self.excess: set[str] = set()
        #: The text of each file that was asked for, None for one that is not there.
        self.texts: dict[str, str | None] = {}

    def __call__(self, path: str) -> str | None:
        if path not in self._declared:
            return None
        if path not in self.texts:
            text = self._resolve(path) if self._within_directory(path) else None
            if text is not None and not isinstance(text, str):
                raise TypeError(f"resolve must return the text of the file or None, not {type(text).__name__}")
            self.texts[path] = None if text is None else self._within(path, text)
        return self.texts[path]

    def identify(self, path: str) -> str | None:
        """Which file is read for *path*, when the caller's reader can say (``file_loader``'s can): the validator and the
        assembler refuse one file declared by two paths, as a symbolic link makes it."""
        return loader_identity(self._resolve, path) if path in self._declared and self._within_directory(path) else None

    @staticmethod
    def _within_directory(path: str) -> bool:
        # Percent-encoded too: a reader that makes a URL of the path decodes it.
        return all(file_reference_problem(path, base=".", url=url) is None for url in (False, True))

    def _within(self, path: str, text: str) -> str | None:
        """The *text* of the file at *path*, normalized as the document is, so that the lines the validator names are the
        renderer's; None past the limits."""
        times = self._declared[path]
        size = self._size + len(text) * times
        if size <= MAX_ANNEX_TEXT:
            text = normalize_source(text)
            lines = self._lines + (text.count("\n") + 1) * times
            if lines <= MAX_ANNEX_LINES:
                self._size, self._lines = size, lines
                return text
        self.excess.add(path)
        return None

    @staticmethod
    def own(diagnostics: Iterable[Diagnostic]) -> list[Diagnostic]:
        """*diagnostics* without those about includes, which were not asked for."""
        return [d for d in diagnostics if d.rule != "include-file-missing"]


def annex_path(file: str) -> str:
    """*file*, as an attachment declares it, as a reader is asked for it: relative to the document, normalized."""
    return posixpath.normpath(file.strip()) if file.strip() else ""


def shown(attachment: Attachment, path: str) -> str:
    """*attachment* and the *path* of its file, for a message."""
    return f"Attachment '{printable(attachment.id)}' file '{printable(path)}'"


def excess(name: str) -> str:
    """What is said of *name* (:func:`shown`), a file past :data:`MAX_ANNEX_TEXT` or :data:`MAX_ANNEX_LINES`."""
    return (f"{name} is not rendered: with it the attachments would hold more than {MAX_ANNEX_TEXT} characters or "
            f"{MAX_ANNEX_LINES} lines together.")


@dataclass(frozen=True, slots=True)
class Annex:
    """One attachment whose file is drawn."""

    path: str
    document: Document
    #: By section of the file: its identifier in the combined document, and its number within the annex.
    identifiers: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()
    markers: tuple[PlacedMarker, ...] = ()


@dataclass(frozen=True, slots=True)
class Annexes:
    """The annexes of a document, by the index of their attachment."""

    drawn: dict[int, Annex] = field(default_factory=dict)
    #: The attachments whose file was asked for and cannot be drawn, with its path: each shows a marker (§17.5).
    refused: dict[int, str] = field(default_factory=dict)
    #: The identifiers of the document's own sections, where an annex may change them (§5.5); None without one.
    body_identifiers: tuple[str, ...] | None = None
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def paths(self) -> list[str]:
        return list(dict.fromkeys(annex.path for _, annex in sorted(self.drawn.items())))


def read_annexes(document: Document, result: ValidationResult, reader: AnnexReader) -> Annexes:
    """The annexes of *document*, which *result* is the validation of with *reader*. What the validator asked the
    reader for is what it takes for an annex (a LegalDown file within the document's directory); any other attachment
    is a placeholder. One that is asked for and not drawn is an Error: a part of the document is missing from the
    output."""
    unusable = {d.file for d in result.diagnostics if d.rule in _NO_ANNEX}
    drawn: dict[int, Annex] = {}
    refused: dict[int, str] = {}
    diagnostics: list[Diagnostic] = []
    parsed: dict[str, Document | None] = {}
    read = {identity: path for path in reader.texts if (identity := reader.identify(path))}

    def report(rule: str, level: str, message: str, index: int) -> None:
        diagnostics.append(Diagnostic(rule=rule, level=level, message=message, file=document.filename,
                                      line=key_line(document, "attachments", index, "file")))

    for index, attachment in enumerate(document.metadata.attachments):
        path = annex_path(attachment.file)
        if path not in reader.texts:
            if path and path == document.filename and path.endswith(LEGALDOWN_EXTENSIONS):
                # The validator does not ask for it, and does not say so as an Error.
                refused[index] = path
                report("render-not-processed", "error",
                       f"{shown(attachment, path)} is the document itself and is not rendered in it.", index)
            elif path.endswith(LEGALDOWN_EXTENSIONS) and (same := read.get(reader.identify(path) or "")) is not None:
                # Nor for a file it has by another path, which is an Error of its own.
                refused[index] = path
                report("render-not-processed", "error",
                       f"{shown(attachment, path)} is the file '{printable(same)}' and is not rendered again.", index)
            elif path.lower().endswith(LEGALDOWN_EXTENSIONS) and file_reference_problem(attachment.file, base=".") is None:
                # Nor for a name it reads as another kind of path (a colon, a backslash) or file (capitals).
                refused[index] = path
                report("render-not-processed", "error", f"{shown(attachment, path)} is not read and is not rendered: "
                       "a file is named with '/' between directories, without ':', and its extension in lower case.",
                       index)
            continue
        text = reader.texts[path]
        name = shown(attachment, path)
        if path in reader.excess:
            refused[index] = path
            report("render-not-processed", "error", excess(name), index)
            continue
        if text is None:
            refused[index] = path
            report("attachment-file-missing", "error", f"{name} does not exist or cannot be read (§16.10).", index)
            continue
        if path in unusable:
            refused[index] = path
            report("render-not-processed", "error", f"{name} is not a LegalDown attachment file (§12.4) and is not "
                                                      "rendered.", index)
            continue
        if path not in parsed:
            try:
                parsed[path] = parse(text, filename=path)
            except (ValueError, yaml.YAMLError):
                parsed[path] = None
        annex = parsed[path]
        if annex is None:
            refused[index] = path
            report("render-not-processed", "error", f"{name} cannot be parsed and is not rendered.", index)
            continue
        drawn[index] = Annex(path, annex)
    if not drawn:
        return Annexes(refused=refused, diagnostics=diagnostics)
    placed, body = _combine(document, result, drawn, reader)
    return Annexes(placed, refused, body, diagnostics)


def undecided(document: Document, annexes: Annexes, reader: AnnexReader) -> list[Diagnostic]:
    """An Error for each attachment of an assembled *document* that still holds a condition. The assembler takes what
    stands before a file's first heading for a preamble, where only a paragraph's own condition counts (§5.7), and leaves
    the others as they are: what the answers exclude would be in the contract, whether they are conditions there, under a
    heading of the document, or text."""
    return [Diagnostic(rule="render-not-processed", level="error", file=document.filename,
                       line=key_line(document, "attachments", index, "file"),
                       message=f"{shown(document.metadata.attachments[index], annex.path)} is not assembled: "
                               f"'{printable(left.source)}' stands before its first heading, where the answers do not "
                               "decide it. Put a heading above it.")
            for index, annex in sorted(annexes.drawn.items())
            if (left := next((marker for marker in _markers(annex, reader, headed=True, template=True)
                              if marker.condition), None)) is not None]


def _combine(document: Document, result: ValidationResult, drawn: dict[int, Annex], reader: AnnexReader
             ) -> tuple[dict[int, Annex], tuple[str, ...]]:
    """*drawn* with the identifiers, markers and numbers of each annex, and the identifiers of the document's own
    sections among them. *result* is the validation of the document.

    The combined document is the document's sections, then for each annex a section headed by its attachment (the
    attachment's ``when``) and under it the annex's sections: so an annex is present when its attachment is. The
    attachments stay declared, since their ids are anchors too (§5.6). It holds no text, only the anchors that are in
    the text: a document that was not parsed is written out to be validated, which takes time that grows with the
    square of a long paragraph.

    To the validator an annex simply follows the document's text, so its opening is part of the section above it, whose
    paragraphs may hold an anchor (§5.7); with no heading anywhere above, it is the document's preamble, which holds none
    (§4.4). It is read so here too, so that a reference the validator finds broken is broken in the output."""
    attachments = document.metadata.attachments
    template = result.index.is_template or any(is_template(annex.document) for annex in drawn.values())
    # Its section is at level 1 whatever level the document begins at, and its shallowest heading at level 2, so that none
    # of its own is deeper than it was written: past level 5 the validator would lose what it is inside.
    sections = [replace(section, blocks=[]) for section in document.sections]
    anchors = {marker.identifier for marker in result.index.placed_markers}
    # The section of an attachment needs an id: without any, the validator would make one of the title, and take it from a
    # heading, as that of the attachment would be taken from a heading with the same (an Error). This one is of the text
    # of every heading, so that none of them has it.
    headings = (f"{section.title}\0{section.identifier}" for one in (document, *(a.document for a in drawn.values()))
                for section in one.sections)
    unused = "a" + sha256("\0".join(headings).encode("utf-8", "surrogatepass")).hexdigest()
    headed = bool(document.sections)
    #: By file, and by whether a heading stands anywhere above it.
    read: dict[tuple[str, bool], tuple[PlacedMarker, ...]] = {}
    numbers: dict[str, tuple[str, ...]] = {}
    firsts: dict[int, int] = {}
    out: dict[int, Annex] = {}
    for index, annex in sorted(drawn.items()):
        if annex.path not in numbers:
            own = replace(annex.document, metadata=_numbering(document, annex.document), path=None)
            numbers[annex.path] = tuple(section.number for section in validate(own).index.sections)
        if (annex.path, headed) not in read:
            read[annex.path, headed] = _markers(annex, reader, headed=headed, template=template)
        out[index] = replace(annex, numbers=numbers[annex.path], markers=read[annex.path, headed])
        anchors |= {marker.identifier for marker in out[index].markers}
        sections.append(Section(level=1, title=attachments[index].title, identifier=f"{unused}-{index}",
                                condition=attachments[index].when))
        headed = headed or bool(annex.document.sections)
        firsts[index] = len(sections)
        shift = 2 - min((section.level for section in annex.document.sections), default=2)
        sections += [replace(section, level=section.level + shift, blocks=[]) for section in annex.document.sections]
    sections.append(Section(level=1, title="Anchors", identifier=f"{unused}-anchors",
                            blocks=[Block(kind="paragraph", text=f"x {{#{anchor}}}") for anchor in sorted(anchors - {""})]))
    index_of = validate(replace(document, preamble=[], sections=sections, path=None)).index
    identifiers = tuple(section.identifier for section in index_of.sections)
    for index, first in firsts.items():
        out[index] = replace(out[index], identifiers=identifiers[first:first + len(out[index].document.sections)])
    return out, identifiers[:len(document.sections)]


def _markers(annex: Annex, reader: AnnexReader, *, headed: bool, template: bool) -> tuple[PlacedMarker, ...]:
    """The markers of *annex*, in a *template* or not; *headed*, its opening is text of a section."""
    file = annex.document
    under = headed and bool(file.preamble)
    if under:
        file = parse(f"# Heading\n\n{reader.texts[annex.path]}")
    markers = validate(replace(file, path=None), fragment=True, fragment_kind="attachment", template=template
                       ).index.placed_markers
    return tuple(replace(marker, section=marker.section - 1 if marker.section else None) for marker in markers
                 ) if under else tuple(markers)


def _numbering(document: Document, annex: Document) -> Metadata:
    """What the numbers of *annex* depend on in the frontmatter of *document*: the questions its headings' conditions name,
    since alternatives share a number (§15.8). The rest would be gone through again for every file."""
    questions = document.metadata.questions
    named = {parsed.question for section in annex.sections if (parsed := parse_condition(section.condition or ""))}
    return Metadata(questions={name: question for name, question in questions.items() if name in named}
                    if isinstance(questions, dict) else None)
