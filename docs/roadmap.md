# Roadmap

> Milestones are in order but have no dates. Each one ends with a release to PyPI and an updated
> [`CONFORMANCE.md`](../CONFORMANCE.md).

## Upstream prerequisites

These changes belong in `legaldown-validator` (the core package) or in the specification, not
here.

| # | Where | Change | Status |
|---|---|---|---|
| U1 | validator | **Keep nested list structure** in the model ([#14](https://github.com/ForLegalAI/legaldown-validator/issues/14)) | Done in [validator#61](https://github.com/ForLegalAI/legaldown-validator/pull/61); the renderer nests lists from it (v0.2) |
| U2 | validator | **Source positions** (line numbers) on sections, blocks, and diagnostics ([#27](https://github.com/ForLegalAI/legaldown-validator/issues/27)) | Done for the validator's diagnostics in 0.3.0 ([validator#85](https://github.com/ForLegalAI/legaldown-validator/pull/85)); the CLI prints them. 0.4.0 makes a block's, a list item's and a heading's line public (`Document.line_of`, `Document.layout()`) and the line of a frontmatter key (`Document.source_map`). The renderer uses them: every diagnostic it reports names its file and line (v0.4, §16.9). Still open: the line of a directive within a block, so the renderer reports the first line of the block ([#93](https://github.com/ForLegalAI/legaldown-validator/issues/93)) |
| U3 | validator | **Public API** ([#26](https://github.com/ForLegalAI/legaldown-validator/issues/26)) for what the renderer imports from submodules, and the validator's own **placed markers** and **template decision** | Done. Mostly in 0.3.0 ([validator#90](https://github.com/ForLegalAI/legaldown-validator/pull/90)): `placed_markers` and `is_template` on the result. The rest in 0.4.0: quote and drafting-note content, code content, and the answers-file reader ([#93](https://github.com/ForLegalAI/legaldown-validator/issues/93), [#88](https://github.com/ForLegalAI/legaldown-validator/issues/88)). The reader is on `legaldown`, the rest in the tooling modules `legaldown.syntax` and `legaldown.grammar`. The renderer adopted it and dropped `validator_bridge.py`. The dependency stays pinned to one minor version, since before 1.0 a minor release may change the API |
| U1b | validator | **Parser gaps** the renderer inherits. Fixed in validator 0.3.0: list markers (#21), tables (#22, #44), comments and HTML blocks (#23, #59), the signature-block cutoff (#24), empty comments (#28), indented code (#9, #41), empty list items (#46), content after a nested list (#64), nested marker changes (#65), headings in quotes and items (#78), raw-html (#40), hard breaks (#25). The last, link reference definitions ([#92](https://github.com/ForLegalAI/legaldown-validator/issues/92)), in 0.5.0 (U6) | Done; adopted in v0.2 (validator 0.3.0) and on validator 0.5.0 |
| U4a | validator | **Specification 0.2** (templates, §15) | Done in 0.2.0 |
| U4b | validator | Template **assembly** with an answers set (§15.7, [#30](https://github.com/ForLegalAI/legaldown-validator/issues/30)) | Done in [validator#55](https://github.com/ForLegalAI/legaldown-validator/pull/55); the renderer uses it (v0.2) |
| U5 | specification | A **rendering fixtures corpus**: source + style settings → expected plain-text output | Not started. The plain-text writer is designed to be its oracle |
| U6 | validator | **Link reference definitions** (`[label]: url`) in the document model ([#92](https://github.com/ForLegalAI/legaldown-validator/issues/92)) | Done in validator 0.5.0 (`link_definition` blocks, `legaldown.syntax.collect_link_definitions`). The renderer adopted it: a definition renders nothing, and `[text][label]` and its images resolve as in CommonMark |
| U7 | validator | **`path-not-relative` and `path-outside-root`** (§2.3, §16.2) | Done in validator 0.5.0 ([#104](https://github.com/ForLegalAI/legaldown-validator/issues/104)): each occurrence at its own line. The renderer gives the validator no root, so it still reports `path-outside-root` itself, and `path-not-relative` only for a path the validator does not name (it reads an attachment's link as a URL) |
| U8 | validator | **`definition-circular`** (§16) | Done in validator 0.5.0 ([#105](https://github.com/ForLegalAI/legaldown-validator/issues/105)), and reported through the renderer. The renderer still renders terms that refer to themselves without looping, and keeps `render-term-limit` and `render-designation-cycle` for what they bound |
| U9 | validator | **Table rows wider than the header** lose their extra cells inside the validator, with no diagnostic | Open. Listed in `CONFORMANCE.md` |
| U10 | validator | **Sections and placed markers of attachment files** in the index, with their files (§5.5, §12.4) | Open. The renderer works them out from a combined document (`annexes.py`, [ADR 0009](decisions/0009-attachments-through-a-reader.md)) |

## Milestones

### v0.1 — HTML and text, specification 0.2

- The full pipeline: parse and validate, build, resolve, write
- All four numbering schemes; list enumeration; paragraph numbering; item and paragraph anchors
  with designations ("2.1(b)")
- Every directive, with every failure marker
- Template view: conditions, `{{choose:}}`, drafting notes, alternatives sharing a number
- Title block, attachment placeholders, signature blocks
- A table of contents (`contents` style setting) and the final check (`--final`, §15.9)
- Style templates: layering, `extends`, `--set`, validation, and three built-in styles; labels in
  English, Czech, German, French, Polish, and Slovak
- `text` and `html` writers; the `legaldown-render` CLI
- Golden tests, and a conformance run over the specification's examples and fixtures

### v0.2 — Templates with answers

- Rendering with an answers set, through the core package's assembly (U4b)
- `--answers answers.yaml` on the CLI
- Nested lists, with designations such as "2.1(b)(i)" (U1)
- The validator's CommonMark block model: headings in items and quotes, hard line breaks, and
  diagnostics with line numbers
- Built on `legaldown-validator` 0.3.0; the first release on PyPI

### v0.3 — Validator 0.4.0 (released)

- Built on `legaldown-validator` 0.4.0 and only its public API (`legaldown`, `legaldown.syntax`,
  `legaldown.grammar`); `validator_bridge.py` is removed (U3)
- A deprecated validator API fails the tests, so a release never calls what the next minor
  version removes
- Rendered output is unchanged, except that a comment-only quote past the validator's nesting
  depth no longer renders an empty paragraph

### v0.4 — Hardening (released)

Rendering what other people send, and reporting problems where they are. No new output format.
[`CONFORMANCE.md`](../CONFORMANCE.md) has the exact behaviour of each item.

- **Values.** Durations never print a CLDR unit id; long amounts are not rounded; every written
  fraction digit is kept (`"1.500"` EUR is "€1.500"); a fraction beyond Python's 4300-digit limit
  still renders
- **CLI and API.** Documents are read as UTF-8; output is UTF-8 with LF line endings; problems
  with the document, style or options end as a message and an exit code, not a traceback.
  `OptionsError` for unusable options; it and `StyleError` are `RenderError`s
- **Links (§8.7).** A scheme allow-list: any other link renders as its text with the Warning
  `render-link-refused`
- **File references (§2.3).** Every one is checked, not only images: `path-not-relative`, and
  `path-outside-root` where a document root is set (`RenderOptions.document_root` and
  `document_path`, CLI `--root`). The checks are lexical; no file is read
- **Untrusted mode.** `RenderOptions.untrusted` / `--untrusted` requires a document root and loads
  the style untrusted (built-in names, plain CSS values only, size limits). Whatever the mode, a
  style value that could break out of the stylesheet is refused
- **Diagnostics with a place (§16.9).** Every renderer diagnostic names its file and line (the
  block's, a list item's marker, a heading's, or a frontmatter key's), and the CLI prints
  `file:line:` (U2)
- **`none` scheme (§13.3).** A reference's designation is the target's rendered heading
- **Defined terms.** Terms that refer to themselves render without looping; a work budget, a depth
  limit and a text cap (`render-term-limit`, `render-term-too-long`) bound the rest, and so do
  designations (`render-designation-cycle`, `render-designation-limit`)
- **Plain-text writer.** Faithful to the document's structure (quotes, list items with several
  blocks, tables, attachment separators), as it is meant to be the oracle of the fixtures corpus
  (U5)
- **Style templates.** `{field}` names in text settings are validated (`labels.condition` must
  contain `{condition}`), `extends` cycles are detected, and `--print-style` dumps are
  self-contained
- **Project.** CI also runs on Windows, and publishing to PyPI waits for CI

### v0.5 — DOCX (released; the manual Word checks are still to come)

A document lawyers can edit: in the .docx every number, cross-reference, the table of contents and
the page numbers are live Word features (numbering definitions and fields), and the renderer's
values appear only as the cached results of fields. Decided in
[ADR 0008](decisions/0008-docx-word-native.md), which also settles the question 0004 left open.

- **The writer.** A `docx` writer in the base package, written with the standard library only (no `[docx]`
  extra): the OOXML parts, styles generated from the style template, settings (compatibility mode 15,
  `w:updateFields`), page setup, running headers and footers with `PAGE`/`NUMPAGES` fields, document
  properties, and deterministic bytes. The body is every block and inline: headings, paragraphs, lists, quotes,
  drafting notes, code, tables with a repeated header row, rules, links, defined terms, blanks and choices
  (images as their alt text), then the front and back matter: the title block, a live `TOC` field with cached
  entries and `PAGEREF` page numbers, the attachments and the signature blocks
- **The planner** (`resolve/docx_plan.py`): the render tree carries the numbering structure of every unit, and a pure
  planning step maps it to Word numbering (the heading list, list families, paragraphs, qualified `5.1` labels on the
  heading list's levels, alternatives that share a number as `numId 0` paragraphs with a `REF` field, restarts by
  structure or by a fixed value), to bookmarks, and to the fields of every `{{ref:}}` (the designation cover), with the
  cached results taken from a model of Word's counters. Where Word draws differently from the renderer, the render
  reports a `render-docx-*` diagnostic (listed in [`CONFORMANCE.md`](../CONFORMANCE.md))
- **Style settings.** `page.header` and `page.footer` (the HTML writer ignores them for now),
  `docx.update_fields_on_open` and `docx.reference_text_switch`; settings Word cannot express are a `StyleError`
  for DOCX only
- **Verification.** Every part validated against the ISO/IEC 29500 schemas (fetched in CI, not stored), well-formedness
  fuzzing, determinism, and LibreOffice as the oracle through UNO (a `docx` CI job): the numbers and references
  unit by unit with the cached results made wrong on purpose, whole documents against the plain-text writer's
  output under three styles, and edit-then-update (a heading, an item, a numbered paragraph inserted, a clause
  deleted, as a lawyer does). The manual Word checklist in `.github/PUBLISHING.md` covers what only Word shows
- **Behaviour changes this brings.**
  - `-o -` writes to standard output for every format (it used to create a file named `-`).
  - `.docx` is a writable extension; a DOCX with no `-o` goes to standard output when that is not a terminal, and is
    never written to a terminal. `--fragment` with DOCX is a usage error.
  - `render(..., format="docx")` returns the file as `RenderResult.binary` (bytes); `RenderResult.output` stays
    `str` and is empty for it. `FORMATS` gains `docx`.
  - `RenderTree` gains fields for the numbering structure (`formats`, and on sections, list items and
    paragraphs `unit`, `number`, `parent_unit`, `shares_number_with`; `List.family`, `List.depth`, `List.format` and `List.start`; `CrossRef.target_unit`,
    `section_unit`) and `version` and `effective_date` (plain text, filled whether or not the title block shows
    them). HTML and plain-text output are byte-identical to 0.4 (the goldens are unchanged).
  - New `render-docx-*` diagnostics for DOCX renders only.
- **Next.** Running the manual Word checklist, which finds what only Word shows; its findings are recorded in the
  release notes. Whether the writer then claims §13.6 for DOCX is decided in `CONFORMANCE.md`

### v0.6 — Validator 0.5.0 (released)

- Built on `legaldown-validator` 0.5.0 (`>=0.5.0,<0.6`), which removes the APIs deprecated in 0.4.0; the renderer
  used none of them
- **Link reference definitions** (U6): `[label]: url` renders nothing, and `[text][label]`, `[label]` and their
  images take the definition, and a list item holding nothing but definitions is left out, as a comment-only one
  is. A document with one no longer stops with an `InternalError`
- **File references** (U7): `path-not-relative` is the validator's, one finding for each occurrence at its own line
  (in 0.5 the renderer reported a path once, at the first line of its block). The renderer's own message with "Its
  alt text is shown instead." now appears only where the validator names nothing
- **`definition-circular`** (U8) and the validator's other new checks (the combined document, frontmatter keys
  written twice, `definition-used-before-declaration`) appear among the diagnostics

### v0.7 — A public render tree (released)

For hosts that read the tree or embed the HTML ([#13](https://github.com/ForLegalAI/legaldown-render/issues/13)).
Only additions: no existing name, field or output changes.

- **A public render tree** ([#13](https://github.com/ForLegalAI/legaldown-render/issues/13)): the node types of
  `RenderResult.tree` are public in `legaldown_render.tree` (`__all__`), and `RenderTree` in `legaldown_render`, with
  `ResolvedInline` (the inlines a resolved tree holds), `assert_resolved`, `is_resolved` and the traversal helpers
  `iter_inlines`, `iter_tree_inlines`, `plain_text`, `has_visible_content` and `tree_anchors`. A host can write its own format from
  what the resolver computed. [The render tree](render-tree.md) says what a minor release may change; a few shapes
  are provisional. `legaldown_render.writers.stylesheet` is documented as the CSS for `standalone=False` output.
  Rendered output is unchanged
- **HTML id prefix** (#13): `RenderOptions.html_id_prefix` and `--id-prefix` put a prefix before every `id` and
  every `#` link to one of them in the HTML output (authored `#…` links that name an anchor of the document included),
  for output embedded in a host page. An unusable prefix is an `OptionsError` (exit 2); `--id-prefix` with another
  format is a usage error. Without it, the output is unchanged

### v0.8 — Validator 0.6.0 (released)

- Built on `legaldown-validator` 0.6.0 (`>=0.6.0,<0.7`), which deprecates and removes no API; the renderer needed no
  change. PyYAML 6.0.4 or later, which validator 0.6.0 requires
- The validator's sharper checks appear among the diagnostics as they are: a fragment's own findings for a target
  that is no identifier and for a question used in ways no one declaration allows
  ([validator#147](https://github.com/ForLegalAI/legaldown-validator/issues/147),
  [#148](https://github.com/ForLegalAI/legaldown-validator/issues/148)), and clearer frontmatter findings for keys
  written twice, merged or aliased ([#133](https://github.com/ForLegalAI/legaldown-validator/issues/133)). Rendered
  output is unchanged

### v0.9 — Hosts and styles ✅

For hosts that embed the HTML, for template views that read well, and for styles that set more than the body text.
Only additions: unset, every new setting leaves the output as it was, apart from the print width fix and three
Word styles the DOCX now names.

- **An embedded stylesheet** ([#18](https://github.com/ForLegalAI/legaldown-render/issues/18)):
  `stylesheet(style, standalone=False)` is the CSS for `standalone=False` output in a host page. Every rule is under
  `.ld-document`, the variables, typography and background are set on it, and there is no `body`, `:root`, `html` or
  `@page` rule; the rules override each other as in the standalone sheet (`html.extra_css` stays unscoped: its overrides
  apply there when written under `.ld-document`). `scope=` places the document under one more
  selector (`:where(scope) .ld-document`); an unusable scope is an `OptionsError`. `stylesheet(style)` and rendered
  output are unchanged
- **Template view wording** ([#15](https://github.com/ForLegalAI/legaldown-render/issues/15)): `placeholders.blank`
  takes `{id}`, `{name}` and `{prompt}`, so `"[{name}]"` labels each blank (`[Purchase price]`); a blank's `note=` stays
  out of the output (§13.5 rule 4). `labels.condition_true`, `_false`, `_is` and `_is_not` label each shape of condition
  with `{question}` and the choice's `{answer}` ("Only if: forum = State courts"). Nothing changes unless a style sets
  them, except that a blank which held `{id}`, `{name}` or `{prompt}` as text now fills them
- **Typography of single elements** ([#14](https://github.com/ForLegalAI/legaldown-render/issues/14)): `elements.quote`,
  `list`, `table`, `parties`, `signatures` and `defined_term` set font, size and colour (quotes also line height, space
  and indent; lists line height and the space after each item), in HTML and DOCX; `signatures.page_break_before` starts
  the signature blocks on a new page. Unset, nothing changes, except that the DOCX now names `List Paragraph`,
  `Table Text` and `Party Details` for list items, table cells and the parties' details
- **Print width**: a printed HTML page no longer keeps the screen's width limit (`html.max_width`); the print rule that
  lifts it came before the screen rule it overrides

### v0.10 — LegalDown attachments (released)

- The content of LegalDown attachment files after the body, read through `RenderOptions.resolve` or `--attachments`
  ([ADR 0009](decisions/0009-attachments-through-a-reader.md)): one set of identifiers, terms and references with the
  document, in HTML, plain text and DOCX
- `attachments.numbering` (`restart`, `continue`) and `references.scoped` (§13.3, §13.8)
- Templates assembled with their attachments

### v0.11 — Validator 0.7.0, specification 0.3 (this release)

Built on `legaldown-validator` 0.7.0 (`>=0.7.0,<0.8`), which implements LegalDown 0.3. That version changes the format, so
**documents written for 0.2 must be rewritten** (the validator names what is old, `old-syntax`), and rendered output changes.

- **What a document is.** Parties are one list with a `side` each, values are `{{date:}}`, `{{money: 500 EUR}}`,
  `{{duration: 30 days}}` and `{{text:}}`, headings and frontmatter values are plain text, raw HTML is printed as text, links go to
  `http`, `https`, `mailto` and `tel` addresses only
- **Numbers.** Every list starts at 1 and bullet lists have five levels of letters and numbers. In a section with
  subsections, section-qualified items and paragraphs take formats of their own, so no two units of a section read alike;
  `ref-ambiguous` reports the rest. A list in a quote keeps the numbers it is written with. An attachment's sections always
  start at 1, and a reference into another file reads "2.1 (Schedule 1: Pricing)"
- **What is not read is said the same way everywhere**: `[NOT PROCESSED: …]` and the Warning `content-not-rendered`, for an
  include, a LegalDown attachment, a reference or term that an unread file may declare, and an image without alt text in a format that
  shows none. A reference to a paragraph without a number is an Error with `[BROKEN REF: id]`
- **Definitions** keep their quotation marks (`definitions.quotation_marks: false` leaves them out)
- **Styles.** Removed: `attachments.numbering`, `labels.attachment_file`. New defaults: `references.scoped` is
  `{reference} ({scope})`, `title_block.effective_date` is false, `enumeration.levels` has five formats. A `locale` of another
  language than the document's is not used. A style that leaves out the parties or signatures is reported
- **Rules.** New: `render-parties-omitted`, `render-signatures-omitted`, `render-text-limit`. Gone, for the specification's own
  or because plain headings and titles cannot cause them: `render-not-processed`, `render-ref-ambiguous`,
  `render-link-refused`, `render-designation-*`, `render-title-*`, `render-docx-reference-cycle`. `render-attachment-limit` is
  an Error also for a file that nests too deeply
- **The render tree.** Removed: `AttachmentPart.start`. New: `List.level`, `List.quoted`, the family `written`, `Paragraph.format`,
  `NumberingFormats.qualified`, `image_text()`; the quotation marks of a definition are `Text` beside its `DefinedTerm`. `AttachmentPart.file` is the name of a slip
  sheet's file; an item after a numbered paragraph has that paragraph as its `parent_unit`
- **The package.** `CAPABILITIES` (`{"render": "one file"}`, §17.1) takes the place of `CONFORMANCE_LEVEL`, as in the
  validator
- **Final check.** `final=True` refuses a document with any Error, as `strict` does (§16.12)

**0.11.1** needs `legaldown-validator` 0.7.1 (`>=0.7.1,<0.8`), whose fixes take the place of three workarounds here. A template with
a path such as `./plan:v2.png` can be rendered with answers, and a LegalDown attachment with such a path (`./a:b.lgd`) is read:
the reader is asked for it with its `./`.

### v0.12 — PDF

- Choose the engine ([ADR 0004](decisions/0004-html-first.md)). The leading option is WeasyPrint
  on the HTML writer; its print stylesheet already exists
- Running headers and footers, and page numbers, from the style's `page` settings (`page.header` and
  `page.footer` exist since the DOCX writer; the HTML writer's print stylesheet does not read them yet)

### Later — more than one file

Includes, amendments, and bilingual rendering. These need further files, which would come from the same
reader as attachments (v0.10).

## Not planned

- **Editing or round-tripping from output.** The source is the only document of record.
- **A JavaScript port.** A browser-side renderer for live preview may come later, as a separate
  package tested against the same fixtures.
