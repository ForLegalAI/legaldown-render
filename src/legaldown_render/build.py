"""Stage 3: build the render tree from the validator's document model
(docs/architecture.md, docs/decisions/0002 and 0007).

There is one parser: ``legaldown-validator``'s. Its ``Document`` gives the
sections, their blocks, and each block's text, and its ``ValidationResult``
index says where markers are placed and whether the document is a template
(``result.index.placed_markers``, ``result.index.is_template``). The builder
never decides a structural or LegalDown question itself.

Within one block's text it still needs inline Markdown — emphasis, links,
code spans — which markdown-it-py parses in inline mode only. Directives
are protected first by **sentinels**: every directive (and every
``"Term" {{def:}}`` span) is replaced by a private-use token,
``\\ue000<nonce>:<n>\\ue001``, so Markdown can never reinterpret directive
syntax, and put back as tree nodes afterwards. The nonce is random for every
build, so no text in a document — written out, as an entity, or
percent-encoded — can pass for a sentinel. Each sentinel is wrapped in
Unicode punctuation on both sides, as the ``{{`` and ``}}`` it replaces are
punctuation, so that Markdown's emphasis rules (CommonMark's left- and
right-flanking delimiter runs) see the same neighbours as in the source.

Lists and quotes are built as the validator's model holds them: list items
hold blocks, nested lists included, and a quote's content is the blocks the
validator reads in it (``legaldown.syntax.quote_blocks``,
ForLegalAI/legaldown-validator#71, #72).

Link reference definitions (``[label]: url "title"``) are the validator's
too (``link_definition`` blocks, ForLegalAI/legaldown-validator#92): they
render nothing, and the links and images that name their label take what
``legaldown.syntax.collect_link_definitions`` says the label means.
"""
from __future__ import annotations

import re
import secrets
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from functools import cache
from itertools import count
from typing import Any
from urllib.parse import unquote

from legaldown import Block as ModelBlock
from legaldown import Document, PlacedMarker, ValidationResult
from legaldown.syntax import (
    Directive,
    LinkDefinition,
    code_content,
    collect_link_definitions,
    drafting_note_blocks,
    find_definition_anchors,
    is_drafting_note,
    lex,
    list_items,
    quote_blocks,
    render_block,
)
from markdown_it import MarkdownIt
from markdown_it.common.utils import normalizeReference, unescapeAll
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

_OPEN, _CLOSE = "\ue000", "\ue001"
# Wraps every sentinel, before and after. A directive's braces are Unicode
# punctuation, and CommonMark decides whether an emphasis delimiter run opens
# or closes from the punctuation and whitespace next to it; a bare sentinel
# (private use, category Co) reads like a letter and would change that:
# ``_text_{{ref: a}}`` would not close its emphasis. U+2E31 is category Po —
# markdown-it-py's ``isPunctChar`` accepts only categories P* — and too rare
# in a document to matter, and the pairs the builder adds are the only ones
# the sentinel patterns consume.
_WRAP = "\u2e31"
_WRAPPERS = (_WRAP,)
_ENCODED_WRAP = "".join(f"%{byte:02X}" for byte in _WRAP.encode())
# Stand where inline HTML or a comment was dropped, until _merge_text joins
# the text around them. A dropped line break (<br>) still parts two words.
_DROPPED = Text("")
_DROPPED_BREAK = Text("")
_BREAK_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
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
class _DefinitionPayload:
    directive: Directive
    #: The term's text between its quotation marks, inner directives
    #: already replaced by sentinels.
    inner: str
    term: str
    #: The source span the sentinel replaced, for restoring the text where
    #: Markdown shows it literally (a code block, a link URL).
    source: str


@dataclass(frozen=True, slots=True)
class _Hidden:
    """Source that renders nothing — a {{def:}} and the spacing before it —
    kept so that literal restoration gives back the source exactly."""

    source: str


_Payload = DirectiveSource | _DefinitionPayload | _Hidden


@dataclass(frozen=True, slots=True)
class _DefinitionSpan:
    """Where a defined term and its {{def:}} lie in the body.

    ``leading`` and ``trailing`` are the emphasis markers written before the
    opening mark and after the closing one. When they wrap just the term,
    they go with it — the style decides how a defined term looks (§7.2);
    otherwise the trailing ones are *kept*, because they pair with text
    beyond the term.
    """

    opening: int  # offset of the opening quotation mark
    closing: int  # offset of the closing quotation mark
    leading: str  # emphasis markers just before the opening mark
    trailing: str  # emphasis markers between the closing mark and the spacing
    term: str

    @property
    def wraps(self) -> bool:
        """True when the markers open before the term and close right after
        it, as in ``**"Term"**``."""
        return bool(self.leading) and self.trailing == self.leading[::-1]

    @property
    def start(self) -> int:
        """Start of the term's sentinel."""
        return self.opening - len(self.leading) if self.wraps else self.opening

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
        self.md = MarkdownIt("commonmark", {"html": True})
        # markdown-it would leave ``[x](javascript:...)`` as literal text and
        # ``![x](file:///...)`` unparsed, so neither could be told apart from
        # prose. The builder keeps the node instead: the resolver reports an
        # image path that is not relative (§2.3) and replaces the image with
        # its alt text, and the writers show a refused link as its text
        # (`urls.LINK_SCHEMES`), which is the safety markdown-it was for.
        self.md.validateLink = lambda url: True
        # The document's link reference definitions, for ``[text][label]``,
        # ``[label]`` and their images wherever they are (#92).
        self.env: dict = {"references": _references(self.md, collect_link_definitions(document))}
        self.payloads: list[_Payload] = []
        # The markers the validator placed, by (section index or None for
        # the preamble, block index).
        self.placed: dict[tuple[int | None, int], list[PlacedMarker]] = {}
        for marker in markers:
            self.placed.setdefault((marker.section, marker.block), []).append(marker)
        # Each text is lexed once in a render.
        self.lex = cache(lex)
        self.depth = 0  # quotes and list items the builder is inside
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
        # How markdown-it percent-encodes a sentinel inside a URL.
        self.encoded_sentinel_re = re.compile(
            f"{_ENCODED_WRAP}%EE%80%80{nonce}:(\\d+)%EE%80%81{_ENCODED_WRAP}", re.IGNORECASE)
        self.nonce = nonce

    # -- sentinels ------------------------------------------------------------

    def _sentinel(self, payload: _Payload) -> str:
        self.payloads.append(payload)
        index = len(self.payloads) - 1
        return f"{_WRAP}{_OPEN}{self.nonce}:{index}{_CLOSE}{_WRAP}"

    def _protect(self, body: str) -> str:
        """*body* — one block's text — with every directive replaced by a
        sentinel, so that Markdown cannot reinterpret directive syntax. A defined term
        becomes one sentinel and its {{def:}} another that renders nothing
        (see _DefinitionSpan). One pass over the directives, in order."""
        lexed = self.lex(body)
        spans: dict[int, _DefinitionSpan] = {}
        for anchor in find_definition_anchors(body, language=self.language, lexed=lexed):
            if anchor.term is None or anchor.pair is None:
                continue  # a bare {{def:}}: an Error the validator reports; it renders nothing
            opening = body.index(anchor.pair[0], anchor.start)
            closing = body.rindex(anchor.pair[1], opening + 1, anchor.directive.start)
            # Between the closing mark and the directive the validator allows
            # only emphasis markers, then spacing (§7.2).
            trailing = body[closing + 1:anchor.directive.start].rstrip()
            spans[id(anchor.directive)] = _DefinitionSpan(
                opening, closing, body[anchor.start:opening], trailing, anchor.term)

        out: list[str] = []
        cursor = 0
        pending: list[Directive] = []  # directives inside the next defined term
        starts = sorted((span.start, span.end) for span in spans.values())
        next_span = 0
        for directive in lexed.directives:
            span = spans.get(id(directive))
            if span is None:
                while next_span < len(starts) and starts[next_span][1] <= directive.start:
                    next_span += 1
                if next_span < len(starts) and starts[next_span][0] <= directive.start:
                    pending.append(directive)  # inside a defined term: protected with it
                    continue
                out.append(body[cursor:directive.start])
                out.append(self._sentinel(DirectiveSource(directive)))
            else:
                inner = self._protect_inner(body, span.opening + 1, span.closing, pending)
                pending = []
                out.append(body[cursor:span.start])
                out.append(self._sentinel(_DefinitionPayload(directive, inner, span.term, body[span.start:span.end])))
                out.append(span.kept)
                out.append(self._sentinel(_Hidden(body[span.hidden:directive.end])))
            cursor = directive.end
        out.append(body[cursor:])
        return "".join(out)

    def _protect_inner(self, body: str, start: int, end: int, directives: list[Directive]) -> str:
        """The term text ``body[start:end]`` with *directives*, the ones
        inside it, replaced."""
        out: list[str] = []
        cursor = start
        for directive in directives:
            if start <= directive.start and directive.end <= end:
                out.append(body[cursor:directive.start])
                out.append(self._sentinel(DirectiveSource(directive)))
                cursor = directive.end
        out.append(body[cursor:end])
        return "".join(out).strip()

    def _restore(self, text: str) -> str:
        """*text* with sentinels turned back into their source text, for
        places Markdown shows literally: code, URLs, alt text."""
        def source(match: re.Match[str]) -> str:
            payload = self.payloads[int(match.group(1))]
            return payload.directive.source if isinstance(payload, DirectiveSource) else payload.source
        return self.sentinel_re.sub(source, text)

    def _restore_url(self, url: str) -> str:
        """A link or image URL with its sentinels restored. markdown-it has
        percent-encoded them, so they are decoded first and the URL is
        normalised again afterwards."""
        decoded = self.encoded_sentinel_re.sub(lambda match: unquote(match.group(0)), url)
        return self.md.normalizeLink(self._restore(decoded)) if decoded != url else url

    # -- inlines --------------------------------------------------------------

    def text(self, source: str) -> tuple[Inline, ...]:
        """Inline nodes for *source*, one block's text as the validator
        holds it: directives protected, then parsed as inline Markdown."""
        return _trim(self.inlines(self._protect(source)))

    def inlines(self, content: str) -> tuple[Inline, ...]:
        """Inline nodes for the inline Markdown *content* (sentinels included)."""
        tokens = self.md.parseInline(content, self.env)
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
                href = self._restore_url(str(node.attrs.get("href", "")))
                return [Link(href, self._inline_children(node), self._title(node))]
            case "image":
                src = self._restore_url(str(node.attrs.get("src", "")))
                return [Image(src, self._inline_children(node), self._title(node))]
            case "html_inline":
                if node.content.startswith("<!--"):
                    return [_DROPPED]
                return [_DROPPED_BREAK if _BREAK_TAG_RE.fullmatch(node.content) else _DROPPED]
            case _:
                return [Text(self._restore(node.content))] if node.content else []

    def _title(self, node: SyntaxTreeNode) -> tuple[Inline, ...]:
        """A link or image title: plain text in which directives resolve."""
        return _merge_text(self._split_sentinels(str(node.attrs.get("title", "") or "")))

    def _split_sentinels(self, text: str) -> list[Inline]:
        out: list[Inline] = []
        cursor = 0
        for match in self.sentinel_re.finditer(text):
            payload = self.payloads[int(match.group(1))]
            if match.start() > cursor:
                out.append(Text(text[cursor:match.start()]))
            if isinstance(payload, _DefinitionPayload):
                out.append(DefinitionSource(payload.directive, self.inlines(payload.inner), payload.term))
            elif isinstance(payload, _Hidden):
                pass
            else:
                out.append(payload)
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
        top_level = section is not None and markers
        for index, block in enumerate(blocks):
            if block.kind == "html":
                continue  # never emitted: a comment (§8.6) or raw HTML (§8.7)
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
            case "link_definition":
                return None  # renders nothing; its links take it (``_references``)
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

        An item whose blocks are all comments or raw HTML is the author
        removing it (§8.6), and is left out — after the whole list is
        traversed, so the numbers (and with them the markers) stay those of
        the validator's list. So is an item that holds nothing but link
        reference definitions (and comments): it renders nothing, and a
        numbered clause with no text would be a blank clause in a contract.
        An item with no blocks at all is an empty item (CommonMark) and keeps
        its place, so later items keep their numbers. A list left with no
        items is left out.

        A placed marker is in the item's text: its first block that is not a
        link reference definition, as the validator reads it (``item_text``)."""
        self._check_depth(1)
        self.depth += 1
        try:
            items: list[ListItem] = []
            for item in list_items(block):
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
                        elif child.kind == "html":
                            continue  # never emitted (§8.6, §8.7)
                        elif (built := self.block(child, [], top_level=False)) is not None:
                            blocks.append(built)
                finally:
                    self.line = outer
                # Only comments or link reference definitions: the item renders
                # nothing and is removed. Defensive: an item a marker belongs to
                # (an anchor or a condition) never vanishes.
                if item.blocks and all(child.kind in ("html", "link_definition") for child in item.blocks) \
                        and not identifier and not condition:
                    continue
                items.append(ListItem(blocks=tuple(blocks), anchor_id=identifier, condition=condition, line=item_line))
        finally:
            self.depth -= 1
        return List(ordered=block.kind == "ordered_list", items=tuple(items)) if items else None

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
        note is decided by the validator's own test (§15.6), and its content
        is the validator's reading without the ``[!DRAFTING]`` marker
        (``drafting_note_blocks``). A quote that holds nothing but comments
        is left out (None); an empty drafting note stays, since its label is
        the template construct the reader sees (§15.6)."""
        drafting = is_drafting_note(block)
        self._check_depth(1)
        # The quotes and list items the quote is in, before entering it.
        read = drafting_note_blocks if drafting else quote_blocks
        children = read(block, depth=self.depth)
        line, at = self.line, self.at
        self.depth += 1
        self.at = None  # what is in a quote has the quote's line
        try:
            blocks = self.blocks(children, None, markers=False)
        finally:
            self.depth -= 1
            self.at = at
        if drafting:
            return DraftingNote(blocks, line=line)
        return Quote(blocks, line=line) if blocks else None

    # -- document -------------------------------------------------------------

    def sections(self) -> tuple[Section, ...]:
        return tuple(
            Section(
                level=section.level,
                title=self.text(section.title),
                identifier=self.identifiers[index],
                condition=section.condition,
                blocks=self.blocks(section.blocks, index),
                line=None if self.layout is None else self._line(self.layout.sections[index].heading.start),
            )
            for index, section in enumerate(self.document.sections)
        )

    def preamble(self) -> tuple[Block, ...]:
        return self.blocks(self.document.preamble, None)


def _references(md: MarkdownIt, definitions: dict[str, LinkDefinition]) -> dict[str, dict[str, str]]:
    """The validator's link reference definitions (*definitions*, by label;
    the first in the document already won) as markdown-it's inline parser
    reads them from its ``env``: by markdown-it's form of the label, the URL
    unescaped and normalised and the title unescaped, as its own block rule
    would store them."""
    return {
        normalizeReference(label): {"href": md.normalizeLink(unescapeAll(definition.url)),
                                    "title": unescapeAll(definition.title)}
        for label, definition in definitions.items()
    }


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
    """*inlines* with adjacent text joined. Where HTML or a comment was
    dropped between two spaces, one of them goes: ``a <!-- x --> b`` reads
    "a b". A dropped ``<br>`` between two words leaves one space. Before a
    line break, the spaces before a dropped inline all go."""
    merged: list[Inline] = []
    dropped = parted = False
    for inline in inlines:
        if inline is _DROPPED or inline is _DROPPED_BREAK:
            dropped = True
            parted = parted or inline is _DROPPED_BREAK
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
        elif parted and before is not None and not isinstance(inline, SoftBreak | HardBreak):
            if isinstance(before, Text):
                if not before.text.endswith(" ") and not (isinstance(inline, Text) and inline.text.startswith(" ")):
                    merged[-1] = before = Text(before.text + " ")
            elif isinstance(inline, Text):
                if not inline.text.startswith(" "):
                    inline = Text(" " + inline.text)
            else:
                merged.append(Text(" "))
        dropped = parted = False
        if isinstance(inline, Text) and isinstance(before, Text):
            merged[-1] = Text(before.text + inline.text)
        else:
            merged.append(inline)
    return tuple(merged)


def build_tree(document: Document, result: ValidationResult, identifiers: Sequence[str] | None = None) -> RenderTree:
    """The render tree for *document*, its sections with *identifiers* where they are not those of *result* (an
    annex may change them, §5.5)."""
    metadata = document.metadata
    if identifiers is None:
        identifiers = [section.identifier for section in result.index.sections]
    builder = _Builder(document, result.index.placed_markers, identifiers, metadata.language)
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
    """Inline nodes for a frontmatter string: plain text in which only
    directives are recognised (placeholders, §3.10) — never Markdown."""
    out: list[Inline] = []
    cursor = 0
    for directive in lex(text).directives:
        if directive.start > cursor:
            out.append(Text(text[cursor:directive.start]))
        out.append(DirectiveSource(directive))
        cursor = directive.end
    if cursor < len(text):
        out.append(Text(text[cursor:]))
    return tuple(out)
