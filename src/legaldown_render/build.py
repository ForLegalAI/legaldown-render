"""Stage 3: build the render tree from the validator's document model
(docs/architecture.md, docs/decisions/0002 and 0007).

There is one parser: ``legaldown-validator``'s. Its ``Document`` gives the
sections, their blocks, and each block's text, and its ``ValidationResult``
index says where markers are placed and whether the document is a template
(``result.index.placed_markers``, ``result.index.is_template``). The builder
never decides a structural or LegalDown question itself.

Within one block's text it still needs inline Markdown — emphasis, links,
code spans — which markdown-it-py parses in inline mode only. What §11.4 reads
before Markdown does is protected first by **sentinels**: every directive,
every ``"Term" {{def:}}`` span, every comment and every piece of raw HTML the
validator finds in the text (``legaldown.syntax.scan``) is replaced by a
private-use token, ``\\ue000<nonce>:<n>\\x02\\ue001``, so Markdown can never
reinterpret it, and put back as tree nodes afterwards. The control character in the token keeps a
directive out of a link's address, as the space in its source does (§11.4). The nonce is random for every
build, so no text in a document — written out, as an entity, or
percent-encoded — can pass for a sentinel. Each sentinel is wrapped in
Unicode punctuation on both sides, as the ``{{`` and ``}}`` it replaces are
punctuation, so that Markdown's emphasis rules (CommonMark's left- and
right-flanking delimiter runs) see the same neighbours as in the source.

Lists and quotes are built as the validator's model holds them: list items
hold blocks, nested lists included, and a quote's content is the blocks the
validator reads in it (``legaldown.syntax.quote_blocks``,
ForLegalAI/legaldown-validator#71, #72). An ordered list in a quote is
reproduced as written (§8.4): the numbers and delimiters of its items are
read from the quote's source as the validator reads it
(``legaldown.syntax.SourceFile``).

Link reference definitions (``[label]: url "title"``) are an Error (§8.7) and
render nothing, as in CommonMark; a link is written inline, so text that
names a label stays the text it is.
"""
from __future__ import annotations

import re
import secrets
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import count
from typing import Any

from legaldown import Block as ModelBlock
from legaldown import Document, PlacedMarker, SectionIndexEntry, ValidationResult
from legaldown.syntax import (
    Directive,
    SourceFile,
    code_content,
    drafting_note_blocks,
    find_definition_anchors,
    is_drafting_note,
    iter_directives,
    list_items,
    quote_blocks,
    read_markers,
    render_block,
    scan,
    strip_comments,
)
from legaldown.syntax import Inline as ScannedText
from markdown_it import MarkdownIt
from markdown_it.common.normalize_url import normalizeLink
from markdown_it.tree import SyntaxTreeNode

from .diagnostics import FileLine
from .errors import DocumentError, InternalError
from .tree import (
    Block,
    Code,
    CodeBlock,
    DefinitionSource,
    DirectiveSource,
    DraftingNote,
    Emphasis,
    FailureMarker,
    HardBreak,
    Image,
    Inline,
    Link,
    List,
    ListItem,
    Paragraph,
    Quote,
    RenderTree,
    Rule,
    Section,
    SoftBreak,
    Strong,
    Table,
    Text,
)

_OPEN, _CLOSE = "\ue000", "\x02\ue001"
# Wraps every sentinel, before and after. A directive's braces are Unicode
# punctuation, and CommonMark decides whether an emphasis delimiter run opens
# or closes from the punctuation and whitespace next to it; a bare sentinel
# (private use, category Co) reads like a letter and would change that:
# ``_text_{{ref: a}}`` would not close its emphasis. U+2E31 is category Po —
# markdown-it-py's ``isPunctChar`` accepts only categories P* — and too rare
# in a document to matter, and the pairs the builder adds are the only ones
# the sentinel patterns consume.
_WRAP = "\u2e31"
# Stands where a comment was dropped, until _merge_text joins the text around it.
_DROPPED = Text("")
_BLANK_ENDS_RE = re.compile(r"\A(?:[ \t]*\n)+|(?:\n[ \t]*)+\Z|\A[ \t]+\Z")
#: What a text of the frontmatter may hold (§3.10): a blank, and a ``{{choose:}}``, which is an Error there (§T5).
_FRONTMATTER_RE = re.compile(r"\{\{(?:placeholder|choose):")
#: How deep lists, quotes, and inline formatting (emphasis, links) may nest,
#: together. Far beyond any real document, and far enough below Python's
#: recursion limit that building, resolving, and writing the tree never
#: reach it. The builder refuses a deeper document as it reaches the limit,
#: before resolving or writing it. (The validator itself caps lists at 64
#: levels and quotes at 16, counting enclosing list items and quotes.)
MAX_NESTING = 100


def normalize_source(source: str) -> str:
    """*source* with a byte-order mark removed and line endings unified."""
    return source.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


@dataclass(frozen=True, slots=True)
class _Protected:
    """What a sentinel stands for: its source, for the places Markdown shows
    literally, and the inline nodes it is put back as."""

    source: str
    inlines: tuple[Inline, ...]


#: A piece of a text the validator's scan reads before Markdown: where it is and what it is put back as.
_Piece = tuple[int, int, tuple[Inline, ...]]


@dataclass(frozen=True, slots=True)
class _DefinitionSpan:
    """Where a defined term and its {{def:}} lie in the body.

    ``leading`` and ``trailing`` are the emphasis markers written before the
    opening mark and after the closing one (``def-emphasis``, §7.2). When they
    wrap just the term, they go with it — the style decides how a defined term
    looks; otherwise the trailing ones are *kept*, because they pair with text
    beyond the term.
    """

    directive: Directive
    term: str
    opening: int  # offset of the opening quotation mark
    closing: int  # offset of the closing quotation mark
    leading: str  # emphasis markers just before the opening mark
    trailing: str  # emphasis markers between the closing mark and the spacing

    @property
    def wraps(self) -> bool:
        """True when the markers open before the term and close right after
        it, as in ``**"Term"**``."""
        return bool(self.leading)

    @property
    def start(self) -> int:
        """Start of the term's sentinel."""
        return self.opening - len(self.leading)

    @property
    def end(self) -> int:
        """End of the term's sentinel."""
        return self.hidden if self.wraps else self.closing + 1

    @property
    def kept(self) -> str:
        return "" if self.wraps else self.trailing

    @property
    def hidden(self) -> int:
        """Start of the spacing and {{def:}}, which render nothing."""
        return self.closing + 1 + len(self.trailing)


class _Builder:
    def __init__(self, document: Document, markers: Iterable[PlacedMarker], identifiers: Sequence[str],
                 language: str, file: str = "") -> None:
        self.document = document
        self.identifiers = identifiers
        self.language = language or "en"
        # The file every line is of, when it is not the document's own (``FileLine``).
        self.file = file
        # Inline parsing only: block structure is the validator's.
        # Raw HTML is protected before it, so the parser need not know any.
        self.md = MarkdownIt("commonmark", {"html": False})
        # markdown-it would leave ``[x](javascript:...)`` as literal text and
        # ``![x](file:///...)`` unparsed, so neither could be told apart from
        # prose. The builder keeps the node instead: the resolver replaces an
        # image whose path is not relative (§2.3) with its alt text, and the
        # writers show a link that §8.7 does not allow as its text
        # (`urls.LINK_SCHEMES`), which is the safety markdown-it was for.
        self.md.validateLink = lambda url: True
        # An address is percent-encoded, but an image's is the name of a file, read as written (§2.3): markdown-it's
        # encoding would make ``a%20b.png`` and ``<a b.png>`` one. It is left to `_inline`.
        self.md.normalizeLink = lambda url: url
        self.protected: list[_Protected] = []
        # The markers the validator placed, by (section index or None for
        # the preamble, block index).
        self.placed: dict[tuple[int | None, int], list[PlacedMarker]] = {}
        for marker in markers:
            self.placed.setdefault((marker.section, marker.block), []).append(marker)
        self.depth = 0  # quotes and list items the builder is inside
        self.quotes = 0  # how many of them are quotes
        # The numbers written for the items of the ordered lists of the quote
        # being built, by list, in the order of its lists (§8.4).
        self.written: Iterator[list[str]] = iter(())
        # Where the builder is, for the lines of the nodes it builds (§16.9):
        # the top-level block (section index or None for the preamble, block
        # index) when it is at one that a list's items can be addressed in
        # (``Document.line_of``), and the line of the innermost unit it is in.
        # A block in a quote, or past the first in an item, is not addressable;
        # it takes the line of the quote or the item.
        self.at: tuple[int | None, int] | None = None
        self.line: int | None = None
        # The lines of the parts of the document, read once: ``Document.line_of``
        # checks the whole document against its source on every call. None
        # without a source, or when the document no longer fits it.
        self.layout = document.layout()
        # The lines of the items of the top-level list being built, in the
        # pre-order the validator numbers them (see list()); None for a list
        # whose items are not addressable.
        self.item_lines: list[int] | None = None
        nonce = secrets.token_hex(8)
        # A sentinel with its wrappers; only a complete one matches, so a
        # wrapper character in the source is never taken.
        self.sentinel_re = re.compile(f"{_WRAP}{_OPEN}{nonce}:(\\d+){_CLOSE}{_WRAP}")
        self.nonce = nonce

    # -- sentinels ------------------------------------------------------------

    def _sentinel(self, source: str, inlines: tuple[Inline, ...]) -> str:
        self.protected.append(_Protected(source, inlines))
        return f"{_WRAP}{_OPEN}{self.nonce}:{len(self.protected) - 1}{_CLOSE}{_WRAP}"

    def _protect(self, body: str, *, heading: bool = False) -> str:
        """*body* — one block's text — with every directive, comment and piece
        of raw HTML replaced by a sentinel, so that Markdown cannot reinterpret
        it. A defined term becomes one sentinel and its {{def:}} another that
        renders nothing (see _DefinitionSpan). In a *heading*, which holds plain
        text only, a directive has the effect of a malformed one (§11.4)."""
        found = scan(body)
        pieces: list[_Piece] = []
        for kind, start, end in found.literals:
            if kind == "comment":
                pieces.append((start, end, (_DROPPED,)))
            elif kind == "html":  # printed exactly as written (§8.7)
                pieces.append((start, end, _lines(body[start:end], SoftBreak())))
        pieces += _no_links(body, found)
        if heading:
            pieces += [(d.start, d.end, (FailureMarker(f"[INVALID DIRECTIVE: {d.name}]"),)) for d in found.directives]
            return self._replaced(body, 0, len(body), sorted(pieces, key=_start))
        spans = {span.directive.start: span for span in _definition_spans(body, found)}
        for directive in found.directives:
            if directive.start in spans:
                continue
            if directive.name == "def" and not directive.malformed:
                # Without a quoted term (an Error, def-no-quoted-span): it declares and shows nothing.
                pieces.append((len(body[:directive.start].rstrip(" \t")), directive.end, ()))
            else:
                pieces.append((directive.start, directive.end, (DirectiveSource(directive),)))
        pieces.sort(key=_start)
        for span in spans.values():
            first, last = span.opening + 1, span.closing
            inner = body[first:last]
            lead = len(inner) - len(inner.lstrip())
            tail = len(inner.rstrip())
            at = bisect_left(pieces, first, key=_start)
            until = bisect_left(pieces, last, lo=at, key=_start)
            children = self.inlines(self._replaced(body, first + lead, first + tail, pieces[at:until]))
            pieces[at:until] = [
                (span.start, span.end, (DefinitionSource(
                    span.directive, children, span.term, opening=body[span.opening:first + lead],
                    closing=body[first + tail:last + 1]),)),
                (span.hidden, span.directive.end, ())]
        return self._replaced(body, 0, len(body), pieces)

    def _replaced(self, body: str, start: int, end: int, pieces: Iterable[_Piece]) -> str:
        """``body[start:end]`` with each of *pieces*, in order, replaced by a sentinel."""
        out: list[str] = []
        cursor = start
        for first, last, inlines in pieces:
            out.append(body[cursor:first])
            out.append(self._sentinel(body[first:last], inlines))
            cursor = last
        out.append(body[cursor:end])
        return "".join(out)

    def _restore(self, text: str) -> str:
        """*text* with sentinels turned back into their source text, for
        places Markdown shows literally, such as code."""
        return self.sentinel_re.sub(lambda match: self.protected[int(match.group(1))].source, text)

    # -- inlines --------------------------------------------------------------

    def text(self, source: str, *, heading: bool = False) -> tuple[Inline, ...]:
        """Inline nodes for *source*, one block's text as the validator
        holds it: directives protected, then parsed as inline Markdown."""
        return _trim(self.inlines(self._protect(source, heading=heading)))

    def inlines(self, content: str) -> tuple[Inline, ...]:
        """Inline nodes for the inline Markdown *content* (sentinels included)."""
        tokens = self.md.parseInline(content, {})
        if not tokens or not tokens[0].children:
            return ()
        self._check_depth(max(token.level for token in tokens[0].children))
        root = SyntaxTreeNode(tokens[0].children, create_root=True)
        return self._inline_children(root)

    def _inline_children(self, node: SyntaxTreeNode) -> tuple[Inline, ...]:
        out: list[Inline] = []
        for child in node.children:
            out.extend(self._inline(child))
        return _merge_text(out)

    def _inline(self, node: SyntaxTreeNode) -> list[Inline]:
        match node.type:
            case "text":
                return self._split_sentinels(node.content)
            case "softbreak":
                return [SoftBreak()]
            case "hardbreak":
                return [HardBreak()]
            case "em":
                return [Emphasis(self._inline_children(node))]
            case "strong":
                return [Strong(self._inline_children(node))]
            case "code_inline":
                return [Code(self._restore(node.content))]
            case "link":
                href = normalizeLink(str(node.attrs.get("href", "")))
                return [Link(href, self._inline_children(node), self._title(node))]
            case "image":
                src = str(node.attrs.get("src", ""))
                return [Image(src, self._inline_children(node), self._title(node))]
            case _:
                return [Text(self._restore(node.content))] if node.content else []

    def _title(self, node: SyntaxTreeNode) -> tuple[Inline, ...]:
        """A link or image title: plain text in which directives resolve."""
        return _merge_text(self._split_sentinels(str(node.attrs.get("title", "") or "")))

    def _split_sentinels(self, text: str) -> list[Inline]:
        out: list[Inline] = []
        cursor = 0
        for match in self.sentinel_re.finditer(text):
            if match.start() > cursor:
                out.append(Text(text[cursor:match.start()]))
            out.extend(self.protected[int(match.group(1))].inlines)
            cursor = match.end()
        if cursor < len(text):
            out.append(Text(text[cursor:]))
        return out

    # -- blocks ---------------------------------------------------------------

    def blocks(self, blocks: list[ModelBlock], section: int | None, *, markers: bool = True) -> tuple[Block, ...]:
        """Render-tree blocks for the validator's *blocks* of section index
        *section* (None for the preamble). With *markers* False — text the
        validator reads inside a quote or an item — no marker is placed."""
        out: list[Block] = []
        # (What an attachment holds before its first heading counts as a section, §13.8.)
        top_level = (section is not None or bool(self.file)) and markers
        for index, block in enumerate(blocks):
            placed = self.placed.get((section, index), []) if markers else []
            if markers:
                self.at = (section, index)
                self.line = self._block_line(section, index)
            built = self.block(block, placed, top_level=top_level)
            if built is not None:
                out.append(built)
        return tuple(out)

    def block(self, block: ModelBlock, placed: list[PlacedMarker], *, top_level: bool) -> Block | None:
        match block.kind:
            case "paragraph" | "definition" | "ref" | "term":
                block, identifier, condition = _strip_markers(block, placed)
                inlines = self.text(_paragraph_source(block))
                if not inlines and not identifier:
                    return None  # only a comment
                return Paragraph(inlines, anchor_id=identifier, condition=condition, top_level=top_level, line=self.line)
            case "unordered_list" | "ordered_list":
                return self.list(block, placed)
            case "quote":
                return self.quote(block)
            case "code":
                code = code_content(block)
                return CodeBlock(code.text, code.info, line=self.line)
            case "table":
                width = len(block.headers)
                # Every row as wide as the header: short rows padded, extra
                # cells dropped, as a table renders in CommonMark (GFM).
                rows = [(list(row) + [""] * width)[:width] for row in block.rows]
                return Table(
                    header=tuple(self.text(cell) for cell in block.headers),
                    rows=tuple(tuple(self.text(cell) for cell in row) for row in rows),
                    align=tuple(block.align),
                    line=self.line,
                )
            case "rule":
                return Rule()
            case "html":
                # Printed as it is written, as one piece of text, without its comments (§8.6, §8.7).
                shown = _BLANK_ENDS_RE.sub("", strip_comments(block.text))
                return Paragraph(_lines(shown, HardBreak()), line=self.line) if shown else None
            case "link_definition":
                return None  # an Error (§8.7), which renders nothing in CommonMark
            case "heading":
                # A heading in a list item or a quote: not a section (§4.1),
                # so it has no number and no anchor. It shows as a bold line.
                inlines = self.text(block.text)
                return Paragraph((Strong(inlines),), line=self.line) if inlines else None
        raise InternalError(f"unexpected block kind '{block.kind}' in the validator's model")

    def list(self, block: ModelBlock, placed: list[PlacedMarker]) -> List | None:
        """A list, nested as the validator's model holds it: items that hold
        blocks. A placed marker names the item it marks by its pre-order
        number among all the list's items, as the validator numbers them.
        None for a list whose every item is only a comment."""
        markers = {marker.item: marker for marker in placed}
        outer = self.item_lines
        self.item_lines = self._item_lines(*self.at) if self.at else None
        try:
            return self._list(block, markers, count())
        finally:
            self.item_lines = outer

    # -- lines (§16.9) --------------------------------------------------------

    def _line(self, line: int) -> int:
        return FileLine(line, self.file) if self.file else line

    def _block_line(self, section: int | None, index: int) -> int | None:
        """The first line of top-level block *index* of the preamble (*section*
        None) or of a section: what ``Document.line_of`` gives."""
        if self.layout is None:
            return None
        spans = self.layout.preamble if section is None else self.layout.sections[section].blocks
        return self._line(spans[index].start)

    def _item_lines(self, section: int | None, index: int) -> list[int] | None:
        """The marker lines of the items of top-level list *index*, nested items
        included, in pre-order as ``Document.line_of`` numbers them."""
        if self.layout is None:
            return None
        spans = self.layout.preamble if section is None else self.layout.sections[section].blocks

        def walk(items: Iterable[Any]) -> Iterator[int]:
            for item in items:
                yield self._line(item.start)
                for inner in item.blocks:
                    yield from walk(inner.items)

        return list(walk(spans[index].items))

    def _list(self, block: ModelBlock, markers: dict[int | None, PlacedMarker], numbers: Iterator[int]) -> List | None:
        """*block*'s items, numbered from *numbers* in pre-order, to find the
        items *markers* belong to.

        An item that holds nothing but comments is the author removing it
        (§8.6), and is left out — after the whole list is traversed, so the
        numbers (and with them the markers) stay those of the validator's list. So
        is an item that holds nothing but link reference definitions: it renders nothing, and a
        numbered clause with no text would be a blank clause in a contract.
        An item with no blocks at all is an empty item (CommonMark) and keeps
        its place, so later items keep their numbers. A list left with no
        items is left out.

        A placed marker is in the item's text: its first block that is not a
        link reference definition, as the validator reads it (``item_text``)."""
        self._check_depth(1)
        self.depth += 1
        written = next(self.written, []) if self.quotes and block.kind == "ordered_list" else []
        try:
            items: list[ListItem] = []
            for position, item in enumerate(list_items(block)):
                number = next(numbers)
                marker = markers.get(number)
                children = list(item.blocks)
                identifier = condition = ""
                if marker is not None:
                    identifier, condition = marker.identifier, marker.condition
                    first = next((i for i, child in enumerate(children) if child.kind != "link_definition"), 0)
                    children[first] = replace(children[first], text=_cut_marker(children[first].text, marker))
                blocks: list[Block] = []
                outer = self.line
                # The item's marker line; in a quote an item is not addressable.
                item_line = self.item_lines[number] if self.item_lines is not None else outer
                self.line = item_line
                try:
                    for child in children:
                        if child.kind in ("ordered_list", "unordered_list"):
                            nested = self._list(child, markers, numbers)
                            if nested is not None:
                                blocks.append(nested)
                        elif (built := self.block(child, [], top_level=False)) is not None:
                            blocks.append(built)
                finally:
                    self.line = outer
                # Only comments or link reference definitions: the item renders
                # nothing and is removed. Defensive: an item a marker belongs to
                # (an anchor or a condition) never vanishes.
                if item.blocks and not blocks and all(child.kind in ("html", "link_definition") for child in item.blocks) \
                        and not identifier and not condition:
                    continue
                items.append(ListItem(
                    blocks=tuple(blocks), anchor_id=identifier, condition=condition, line=item_line,
                    label=written[position] if position < len(written) else None))
        finally:
            self.depth -= 1
        return List(ordered=block.kind == "ordered_list", items=tuple(items), quoted=self.quotes > 0) if items else None

    def _check_depth(self, more: int) -> None:
        """Refuse a document that nests lists, quotes, and inline formatting
        deeper than MAX_NESTING, *more* levels below where the builder is."""
        if self.depth + more > MAX_NESTING:
            raise DocumentError(f"The document nests lists, quotes, and inline formatting more than "
                                f"{MAX_NESTING} levels deep, which is not rendered.")

    def quote(self, block: ModelBlock) -> Block | None:
        """A block quote, its content the blocks the validator reads in it
        (``quote_blocks``). Past the validator's quote depth, it reads the
        quote's text as one paragraph, and so does the builder. A drafting
        note is decided by the validator's own test (§T6), and its content
        is the validator's reading without the ``[!DRAFTING]`` marker
        (``drafting_note_blocks``). A quote that holds nothing but comments
        is left out (None); an empty drafting note stays, since its label is
        the template construct the reader sees (§T6)."""
        drafting = is_drafting_note(block)
        self._check_depth(1)
        # The quotes and list items the quote is in, before entering it.
        read = drafting_note_blocks if drafting else quote_blocks
        children = read(block, depth=self.depth, quotes=self.quotes)
        line, at, written = self.line, self.at, self.written
        self.depth += 1
        self.quotes += 1
        self.at = None  # what is in a quote has the quote's line
        self.written = _written_numbers(block.text)
        try:
            blocks = self.blocks(children, None, markers=False)
        finally:
            self.depth -= 1
            self.quotes -= 1
            self.at, self.written = at, written
        if drafting:
            return DraftingNote(blocks, line=line)
        return Quote(blocks, line=line) if blocks else None

    # -- document -------------------------------------------------------------

    def sections(self) -> tuple[Section, ...]:
        return tuple(
            Section(
                level=section.level,
                title=self.text(section.title, heading=True),
                identifier=self.identifiers[index],
                condition=section.condition,
                blocks=self.blocks(section.blocks, index),
                line=None if self.layout is None else self._line(self.layout.sections[index].heading.start),
            )
            for index, section in enumerate(self.document.sections)
        )

    def preamble(self) -> tuple[Block, ...]:
        return self.blocks(self.document.preamble, None)


def _start(piece: _Piece) -> int:
    return piece[0]


def _no_links(body: str, found: ScannedText) -> Iterator[_Piece]:
    """The ``(`` of each ``](`` in *body* that makes no link or image, as text. Whether one does is read before anything is
    replaced by a sentinel (§11.4), which may hide what keeps it from being one: ``[a](<b <i> c>)`` is text."""
    links = {link.text[1] for link in found.links}
    covered = sorted([(start, end) for _, start, end in found.literals] + [(d.start, d.end) for d in found.directives])
    starts = [start for start, _ in covered]
    at = body.find("](")
    while at >= 0:
        before = bisect_right(starts, at + 1) - 1
        if at not in links and (before < 0 or covered[before][1] <= at + 1):
            yield at + 1, at + 2, (Text("("),)
        at = body.find("](", at + 2)


def _lines(text: str, line_break: Inline) -> tuple[Inline, ...]:
    """*text* as it is written, with *line_break* between its lines."""
    out: list[Inline] = []
    for number, line in enumerate(text.split("\n")):
        if number:
            out.append(line_break)
        if line:
            out.append(Text(line))
    return tuple(out)


def _definition_spans(body: str, found: ScannedText) -> Iterator[_DefinitionSpan]:
    """The terms *body* defines (``find_definition_anchors``), with the emphasis markers around their quotation marks."""
    if "{{def:" not in body:
        return
    for anchor in find_definition_anchors(body, found=found):
        if anchor.term is None:
            continue
        opening, closing = anchor.start, anchor.span[1]
        # Between the closing mark and the directive the validator allows only emphasis markers and spacing (§7.2).
        trailing = body[closing + 1:anchor.directive.start].rstrip()
        leading = trailing[::-1]
        yield _DefinitionSpan(anchor.directive, anchor.term, opening, closing,
                              leading if leading and body.endswith(leading, 0, opening) else "", trailing)


def _written_numbers(quote: str) -> Iterator[list[str]]:
    """The number and delimiter written for each item of each ordered list in the block quote whose content is *quote*,
    by list, in the order they stand in it; not those of the quotes in it, whose content is read when they are."""
    # The empty line keeps a quote that begins with a rule from being read as frontmatter.
    file = SourceFile("\n" + quote)
    for node in file.nodes():
        if node.kind == "ordered_list" and not node.quotes:
            yield [f"{item.number}{file.source[item.offset + len(item.number)]}" if item.number else ""
                   for item in node.items]


def _strip_markers(block: ModelBlock, placed: list[PlacedMarker]) -> tuple[ModelBlock, str, str]:
    """*block* without its placed marker, and the marker's identifier and
    condition. The validator says which field holds the marker."""
    identifier = condition = ""
    for marker in placed:
        block = replace(block, **{marker.field: _cut_marker(getattr(block, marker.field), marker)})
        identifier, condition = marker.identifier, marker.condition
    return block, identifier, condition


def _cut_marker(fragment: str, marker: PlacedMarker) -> str:
    """*fragment* without *marker*, which ends it; a comment after the
    marker stays (it renders nothing)."""
    end = marker.offset + len(marker.source)
    if fragment[marker.offset:end] != marker.source:
        raise InternalError(f"the validator placed '{marker.source}' where the renderer cannot find it")
    # Only the spacing around the marker goes: text before it keeps its own
    # leading space (a lifted {{ref:}}'s suffix begins with one).
    before, after = fragment[:marker.offset].rstrip(), fragment[end:].strip()
    return f"{before} {after}" if after else before


def _paragraph_source(block: ModelBlock) -> str:
    """A paragraph block's text as source. A definition, {{ref:}}, or
    {{term:}} the parser lifted into fields is written back by the
    validator's own serializer."""
    return block.text if block.kind == "paragraph" else render_block(block)


def _trim(inlines: tuple[Inline, ...]) -> tuple[Inline, ...]:
    """*inlines* without spacing at either end (left where a comment or a
    marker was removed)."""
    out = list(inlines)
    if out and isinstance(out[-1], Text):
        out[-1] = Text(out[-1].text.rstrip())
    if out and isinstance(out[0], Text):
        out[0] = Text(out[0].text.lstrip())
    return tuple(inline for inline in out if not (isinstance(inline, Text) and not inline.text))


def _merge_text(inlines: list[Inline]) -> tuple[Inline, ...]:
    """*inlines* with adjacent text joined. Where a comment was dropped
    between two spaces, one of them goes: ``a <!-- x --> b`` reads "a b".
    Before a line break, the spaces before a dropped comment all go."""
    merged: list[Inline] = []
    dropped = False
    for inline in inlines:
        if inline is _DROPPED:
            dropped = True
            continue
        before = merged[-1] if merged else None
        if dropped and isinstance(inline, SoftBreak | HardBreak) and isinstance(before, Text):
            # The comment ended its line: the space before it goes, or the
            # line would end in one (and "a <!-- x -->\nb" read "a  b").
            stripped = before.text.rstrip(" ")
            merged.pop()
            if stripped:
                merged.append(Text(stripped))
            before = merged[-1] if merged else None
        elif dropped and isinstance(inline, Text) and isinstance(before, Text) and before.text.endswith(" "):
            inline = Text(inline.text.lstrip(" "))
        dropped = False
        if isinstance(inline, Text) and isinstance(before, Text):
            merged[-1] = Text(before.text + inline.text)
        else:
            merged.append(inline)
    return tuple(merged)


def placed_markers(document: Document, result: ValidationResult, *, anchors: bool = False) -> tuple[PlacedMarker, ...]:
    """The markers of *document* that *result* places, and those it leaves out: legaldown 0.7.0 places none that directly
    follows a definition which begins its paragraph (``"Fee" {{def: fee}} {#fee-rule}``), though it applies: what the model
    holds apart of the paragraph's text is only the marker, and one with no text before it is literal. *anchors*: the text
    before the first heading takes them, as that of an attachment does (§13.8)."""
    placed = list(result.index.placed_markers)
    known = {(marker.section, marker.block) for marker in placed}
    parts = [(None, document.preamble), *((n, section.blocks) for n, section in enumerate(document.sections))]
    # (One whose text holds a marker as the validator reads it was read, and does not apply.)
    left = [(number, index, block.text) for number, blocks in parts for index, block in enumerate(blocks)
            if block.kind == "definition" and "{" in block.text and (number, index) not in known
            and read_markers(scan(block.text)).marker is None]
    layout = document.layout() if left else None
    if layout is None:
        return tuple(placed)
    refused = [d.line for d in result.diagnostics
               if d.rule == "condition-invalid" and d.line is not None and d.file in ("", document.filename)]
    for number, index, text in left:
        found = read_markers(scan("x" + text))
        marker, start, end = found.marker, found.span[0] - 1, found.span[1] - 1
        if marker is None or (marker.identifier and number is None and not anchors):
            continue
        span = (layout.preamble if number is None else layout.sections[number].blocks)[index]
        identifier = marker.identifier if marker.well_formed else ""
        condition = "" if any(span.start <= line < span.end for line in refused) else marker.condition
        if identifier or condition:
            placed.append(PlacedMarker(section=number, block=index, fragment=0, offset=start, source=text[start:end],
                                       identifier=identifier, condition=condition))
    return tuple(placed)


def body_sections(result: ValidationResult) -> list[SectionIndexEntry]:
    """The document's own sections in *result*, whose index holds those of the files it read too: of an attachment after
    them, and of one that is included as well among them."""
    return [section for section in result.index.sections if not section.file]


def build_tree(document: Document, result: ValidationResult, identifiers: Sequence[str] | None = None) -> RenderTree:
    """The render tree for *document*, its sections with *identifiers* where they are not those of *result* (an
    annex may change them, §5.5)."""
    metadata = document.metadata
    if identifiers is None:
        identifiers = [section.identifier for section in body_sections(result)]
    builder = _Builder(document, placed_markers(document, result), identifiers, metadata.language)
    sections = builder.sections()
    return RenderTree(
        title=plain_inlines(metadata.title),
        subtitle=plain_inlines(metadata.subtitle),
        language=builder.language,
        preamble=builder.preamble(),
        sections=sections,
        is_template=result.index.is_template,
    )


def build_annex(document: Document, markers: Iterable[PlacedMarker], identifiers: Sequence[str], *, language: str,
                file: str) -> tuple[tuple[Block, ...], tuple[Section, ...]]:
    """The preamble and the sections of an attachment file, *document*, whose path is *file*: built as a document's own
    are, with the file's own link definitions and lines, in the *language* of the document it belongs to (§12.4)."""
    builder = _Builder(document, markers, identifiers, language, file)
    return builder.preamble(), builder.sections()


def plain_inlines(text: str) -> tuple[Inline, ...]:
    """Inline nodes for a frontmatter string: plain text in which only a
    ``{{placeholder:}}`` is recognised (§3.10), and a ``{{choose:}}``, which is an
    Error there (§T5) — never Markdown, and no other directive."""
    out: list[Inline] = []
    cursor = 0
    while (opener := _FRONTMATTER_RE.search(text, cursor)) is not None:
        # Read from its opener on: nothing before it, such as a backtick, hides it in a text that is not Markdown.
        end = text.find("\n", opener.start())
        directive = next(iter_directives(text[opener.start():None if end < 0 else end]))
        if opener.start() > cursor:
            out.append(Text(text[cursor:opener.start()]))
        out.append(DirectiveSource(directive))
        cursor = opener.start() + directive.end
    if cursor < len(text):
        out.append(Text(text[cursor:]))
    return tuple(out)
