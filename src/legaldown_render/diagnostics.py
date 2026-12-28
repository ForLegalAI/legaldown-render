"""Where the renderer's own diagnostics point, and when one repeats another
(§16.9: a diagnostic names its file and the line of what it reports).

The validator's diagnostics carry a line, and the renderer's own do too, as
far as the validator makes lines public: the first line of the block (or the
list item, or the heading) the finding is in, ``Document.line_of``; and, for a
finding about a frontmatter value, the line of its key (:func:`key_line`).
Directives inside a block have no public line of their own (a ``{{ref:}}`` or
``{{term:}}`` paragraph is lifted by the validator and written back, so even
its text has moved), so a block's several findings share its line.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from legaldown import Diagnostic, Document


class FileLine(int):
    """A line of a file other than the document's: a LegalDown attachment file (§12.4), whose units have their lines in
    it. It is an ``int`` wherever a line is used, and says which *file* it is of, so that a finding at it names both
    (§16.9)."""

    file: str

    def __new__(cls, line: int, file: str) -> FileLine:
        self = super().__new__(cls, line)
        self.file = file
        return self

    def __getnewargs__(self) -> tuple[int, str]:  # for copy and pickle
        return int(self), self.file


def located(line: int | None, file: str) -> dict[str, Any]:
    """The ``line`` and ``file`` of a finding at *line*, which is of the document's *file* unless it says otherwise."""
    return {"line": int(line), "file": line.file} if isinstance(line, FileLine) else {"line": line, "file": file}


class KeyLines:
    """The lines of a document's frontmatter keys: ``KeyLines(document)(*path)``
    is the line in the document's file of the key at *path*
    (``("attachments", 0, "file")``; of an item of a list, where it begins),
    or of the nearest one above it that is written; None when the document has
    no source to name a line of (it was built from a dict, or changed since it
    was parsed) or has no frontmatter.

    Whether the document still fits its source map is worked out once, when
    this is made (``SourceMap.fits`` reads the whole document), so a renderer
    keeps one for the document it renders and asks it for every reference."""

    def __init__(self, document: Document) -> None:
        source_map = document.source_map
        self._frontmatter = (source_map.frontmatter if source_map is not None and source_map.fits(document) else None)

    def __call__(self, *path: Any) -> int | None:
        if self._frontmatter is None:
            return None
        value, line = self._frontmatter.root, 1
        for step in path:
            if isinstance(step, int):
                if not step < len(value.items):
                    break
                value = value.items[step]
                line = value.line
            else:
                entry = value.entries.get(step)
                if entry is None:
                    break
                value, line = entry.value, entry.key.line
        return line


def key_line(document: Document, *path: Any) -> int | None:
    """``KeyLines(document)(*path)``, for a single lookup."""
    return KeyLines(document)(*path)


def repeats(found: Diagnostic, known: Iterable[Diagnostic]) -> bool:
    """True if *known* holds *found*'s finding already: the same rule, level
    and message, wherever it was."""
    return any(_same(d, found) for d in known)


def record(found: Diagnostic, known: list[Diagnostic]) -> None:
    """Add *found* to *known*, unless it holds the same finding already (the
    same rule, level and message): the finding is reported once, at the lowest
    line it was seen at (two includes of the same file are one
    ``content-not-rendered``, at the earlier line, whichever was found first)."""
    for index, d in enumerate(known):
        if _same(d, found):
            if found.line is not None and (d.line is None or found.line < d.line):
                known[index] = replace(d, line=found.line)
            return
    known.append(found)


def by_line(found: Iterable[Diagnostic], annexes: Iterable[str] = ()) -> list[Diagnostic]:
    """*found* in the order of their lines, those with none last, and those at
    one line as they were: the document's own first, then those of each file of
    *annexes*, in that order."""
    order = {path: index for index, path in enumerate(annexes, start=1)}
    return sorted(found, key=lambda d: (order.get(d.file, 0), d.line is None, d.line or 0))


def _same(a: Diagnostic, b: Diagnostic) -> bool:
    return a.rule == b.rule and a.level == b.level and a.message == b.message and a.file == b.file


def covered_by(found: Diagnostic, path: str, validator: Iterable[Diagnostic]) -> bool:
    """True if the validator already reported *found*, a ``path-not-relative``
    or ``path-outside-root`` about *path*: its diagnostic of the rule quotes the
    path (``'<path>'``, as written or as it reads once percent-decoded), at any
    line. Since 0.5.0 the validator judges every file reference of §2.3, each
    occurrence at its own line (an image at the image's, which may be below the
    first line of its block where the renderer reports; a reference-style image
    at its definition's), so a path it names anywhere it named everywhere. A
    path it did not name is still the renderer's to report: one it reads
    differently (an attachment's link is a URL to the renderer, percent-decoded),
    and every ``path-outside-root`` while the validator is given no root."""
    quoted = f"'{path}'"
    return any(d.rule == found.rule and quoted in d.message for d in validator)
