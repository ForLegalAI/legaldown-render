"""The LegalDown attachment files of a document: which of them are read, and what the renderer needs of each
(§12.4, §13.8, docs/decisions/0009).

The renderer opens no file. A caller gives ``RenderOptions.resolve``, a function from the path an attachment declares to
its text; an attachment that is not read shows its title and a marker (§17.2).

The document and its attachment files are one to the validator (the *combined document*, §12.2): its index holds the
sections of all of them, with their identifiers (§5.5) and their numbers, which begin again in every attachment (§13.8).
What it does not hold is where the anchors and conditions in the text of an attachment file are: those are asked of the
file alone, with the questions of the document (:func:`_markers`).
"""
from __future__ import annotations

import posixpath
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, replace

import yaml
from legaldown import Diagnostic, Document, LoadFile, PlacedMarker, ValidationResult, parse, validate
from legaldown.files import loader_identity
from legaldown.grammar import is_legaldown
from legaldown.syntax import scan

from .build import normalize_source, placed_markers
from .diagnostics import key_line
from .urls import file_reference_problem, printable

#: The most annex text read in one render, in characters: a short document can name long files. Far beyond any real
#: contract.
MAX_ANNEX_TEXT = 5_000_000

#: The same in lines.
MAX_ANNEX_LINES = 50_000


#: A LegalDown document of which a file is not read (see ``AnnexReader.amended``).
_UNREAD = "---\ntitle: T\n---\n\n{{include: unread}}\n"

_FILE_RULES = frozenset({"amends-file-missing", "attachment-file-missing", "image-file-missing"})
_MISSING_RE = re.compile(r"'(.*)' does not exist\Z", re.DOTALL)


class AnnexReader:
    """The reader the validator and the assembler are given: *resolve*, asked for the LegalDown files *document* declares
    as attachments and for no other, once each; without a *resolve*, no file is looked for.

    They would also ask for its includes, the document it amends, its translations and its images, none of which the
    renderer processes: a reference into an included file would then be valid to the validator and broken in the
    output. Those are answered as files nobody looked for (:meth:`find`), so that the validator says itself, once, what
    it did not check (``check-not-performed``, §17.2).

    So is a file that would take the text of the annexes past :data:`MAX_ANNEX_TEXT` or :data:`MAX_ANNEX_LINES`, and,
    without asking for it, a path that leaves the document's directory or is not relative as the renderer reads paths,
    which is more strictly than the validator does: ``.. `` is ``..`` on Windows."""

    def __init__(self, resolve: LoadFile | None, document: Document, *, assembling: bool = False) -> None:
        self._resolve = resolve
        self.document = document
        self._declared = Counter(annex_path(a.file) for a in document.metadata.attachments if is_legaldown(a.file))
        self._size = self._lines = 0
        #: The paths of the files past the limits.
        self.excess: set[str] = set()
        #: The text of each file that was asked for, None for one that is not there.
        self.texts: dict[str, str | None] = {}
        #: The files of which the validator was told that they are not there.
        self.missing: set[str] = set()
        #: Where *assembling*, the LegalDown document that *document* amends, "" for none. The check of the assembled document
        #: in legaldown 0.7.0 takes one that is not looked for to be missing, an Error. So the assembler is given one that
        #: declares nothing and itself has a file that is not read, for which the terms stay unchecked just the same.
        self.amended = ""
        amends = document.metadata.amends
        if assembling and amends is not None and is_legaldown(amends.file):
            path = annex_path(amends.file)
            if path not in {*self._declared, *_included(document), *map(annex_path, document.metadata.translations.values())}:
                self.amended = path

    def __call__(self, path: str) -> str | None:
        if path and path == self.amended:
            return _UNREAD
        if not self._may_ask(path):
            return None
        if path not in self.texts:
            text = self._resolve(path) if self._resolve else None
            if text is not None and not isinstance(text, str):
                raise TypeError(f"resolve must return the text of the file or None, not {type(text).__name__}")
            self.texts[path] = None if text is None else self._within(path, text)
        return self.texts[path]

    def read(self) -> None:
        """Ask for every file now, in the order the attachments are declared."""
        for path in self._declared:
            self(path)

    def find(self, path: str) -> str:
        """What the validator is told of the file at *path*: ``there``, ``missing``, or ``outside`` for one that is not
        looked for."""
        if path and path == self.amended:
            return "there"
        if not self._may_ask(path):
            return "outside"
        if self(path) is not None:
            return "there"
        if path in self.excess:
            return "outside"
        self.missing.add(path)
        return "missing"

    def identify(self, path: str) -> str | None:
        """Which file is read for *path*, when the caller's reader can say (``file_loader``'s can): the validator and the
        assembler refuse one file declared by two paths, as a symbolic link makes it."""
        return loader_identity(self._resolve, path) if self._resolve is not None and self._may_ask(path) else None

    def _may_ask(self, path: str) -> bool:
        # Percent-encoded too: a reader that makes a URL of the path decodes it.
        return self._resolve is not None and path in self._declared and all(
            file_reference_problem(path, base=".", url=url) is None for url in (False, True))

    def _within(self, path: str, text: str) -> str | None:
        """The *text* of the file at *path*, normalized as the document is, so that the lines the validator names are the
        renderer's; None past the limits."""
        size = self._size + len(text)
        if size <= MAX_ANNEX_TEXT:
            text = normalize_source(text)
            lines = self._lines + text.count("\n") + 1
            if lines <= MAX_ANNEX_LINES:
                self._size, self._lines = size, lines
                return text
        self.excess.add(path)
        return None


def without_unasked(result: ValidationResult, reader: AnnexReader) -> ValidationResult:
    """*result* without the Errors that a file does not exist which *reader* was not asked for: legaldown 0.7.0 takes
    ``./plan:v2.png``, whose normalized form begins as a URI does, to be missing. The one finding that names the files not
    looked for (``check-not-performed``, §17.2) names it instead."""
    found: list[Diagnostic] = []
    names: list[tuple[str, Diagnostic]] = []
    for d in result.diagnostics:
        quoted = _MISSING_RE.search(d.message) if d.rule in _FILE_RULES else None
        if quoted is None or d.rule != "image-file-missing" and annex_path(quoted.group(1)) in reader.missing:
            found.append(d)
        elif not is_legaldown(quoted.group(1)):  # (such a file is named already, as one that is not read)
            names.append((quoted.group(1), d))
    if len(found) == len(result.diagnostics):
        return result
    if names:
        listed = ", ".join(dict.fromkeys(name for name, _ in names))
        at = next((i for i, d in enumerate(found) if d.rule == "check-not-performed"), None)
        if at is None:
            first = names[0][1]
            found.insert(0, replace(first, rule="check-not-performed", level="info", message=f"not looked for: {listed}"))
        else:
            separator = ", " if "not looked for: " in found[at].message else "; not looked for: "
            found[at] = replace(found[at], message=found[at].message + separator + listed)
    return replace(result, diagnostics=found)


def annex_path(file: str) -> str:
    """*file*, as an attachment declares it, as a reader is asked for it: relative to the document, normalized."""
    return posixpath.normpath(file) if file else ""


def excess(attachment_id: str, path: str) -> str:
    """What is said of the file at *path*, which is past :data:`MAX_ANNEX_TEXT` or :data:`MAX_ANNEX_LINES`."""
    return (f"the file '{printable(path)}' of the attachment '{printable(attachment_id)}' is not read: with it the "
            f"attachments would hold more than {MAX_ANNEX_TEXT} characters or {MAX_ANNEX_LINES} lines together")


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
    """The LegalDown attachments of a document, by the index of the attachment."""

    drawn: dict[int, Annex] = field(default_factory=dict)
    #: Those whose file is not in the output, with its path as declared: each shows a marker (§17.2).
    unread: dict[int, str] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def paths(self) -> list[str]:
        return [annex.path for _, annex in sorted(self.drawn.items())]


def read_annexes(document: Document, result: ValidationResult, reader: AnnexReader) -> Annexes:
    """The annexes of *document*, which *result* is the validation of with *reader*. A file is
    drawn where the validator read it as an attachment, once (``fragment-repeated``, §12.2)."""
    drawn: dict[int, Annex] = {}
    unread: dict[int, str] = {}
    diagnostics: list[Diagnostic] = []
    repeated = [d for d in result.diagnostics if d.rule == "fragment-repeated"]
    declared = Counter((key_line(document, "attachments", index, "file"), attachment.file)
                       for index, attachment in enumerate(document.metadata.attachments))
    included = {reader.identify(path) or path for path in _included(document)}
    used: set[str] = set()
    for index, attachment in enumerate(document.metadata.attachments):
        if not is_legaldown(attachment.file):
            continue
        path = annex_path(attachment.file)
        line = key_line(document, "attachments", index, "file")
        text = reader(path)
        identity = reader.identify(path) or path
        # (A finding names the line and the file, so of two attachments on one line it may mean the second.)
        reported = any(d.line == line and f"'{attachment.file}'" in d.message for d in repeated)
        again = identity in used or reported and (identity in included or declared[line, attachment.file] == 1)
        used.add(identity)
        if text is None or again:
            unread[index] = attachment.file
            if path in reader.excess:
                diagnostics.append(Diagnostic(rule="render-attachment-limit", level="error", line=line,
                                              message=excess(attachment.id, path), file=document.filename))
            continue
        annex = parse(text, filename=path, on_frontmatter_error="keep")
        sections = [section for section in result.index.sections if section.file == path]
        drawn[index] = Annex(path, annex, tuple(section.identifier for section in sections),
                             tuple(section.number for section in sections),
                             _markers(annex, text, document, result.index.is_template))
    return Annexes(drawn, unread, diagnostics)


def _included(document: Document) -> Iterator[str]:
    """The paths that the ``{{include:}}`` directives of *document* name, as a reader is asked for them."""
    for blocks in (document.preamble, *(section.blocks for section in document.sections)):
        for block in blocks:
            if block.kind == "paragraph" and "{{include:" in block.text:
                yield from (annex_path(directive.positional) for directive in scan(block.text).directives
                            if directive.name == "include" and directive.positional)


def _markers(annex: Document, text: str, document: Document, template: bool) -> tuple[PlacedMarker, ...]:
    """The markers that apply in the body of *annex*, whose text is *text*. A condition applies where it names a question,
    which *document* declares (§T3): in a *template* the file is read under its questions."""
    file = annex
    questions = document.metadata.questions
    if template and isinstance(questions, dict):
        front = yaml.safe_dump({"questions": questions}, allow_unicode=True, default_flow_style=False, width=10**9)
        asked = parse(f"---\n{front}---\n{text}", on_frontmatter_error="keep")
        # (Not where the file has a frontmatter of its own, an Error: its body would be another one.)
        if asked.preamble == annex.preamble and asked.sections == annex.sections:
            file = asked
    return placed_markers(file, validate(file, fragment=True, fragment_kind="attachment", template=template), anchors=True)
