# Conformance

`legaldown-render` 0.10.0 targets **Level 2 — Rendering** of the LegalDown specification **0.2**
(§17.3). Core parsing and validation come from `legaldown-validator` 0.6, which claims Level 1
— Core. Its own [CONFORMANCE.md](https://github.com/ForLegalAI/legaldown-validator/blob/main/CONFORMANCE.md)
lists the Core rules it covers.

It is checked against the specification's own examples and fixtures corpus (`tests/conformance/`):

- every document renders to HTML, to text and to DOCX
- every internal link resolves to an anchor that exists
- each invalid fixture renders its rule's failure marker

## Rendering requirements (§17.3)

| Requirement | Status |
|---|---|
| Section numbering generated at render time, configurable per job (§13.1) | ✅ `decimal`, `legal-outline`, `mixed`, `none`, and custom level formats; per job with `--set numbering.scheme=…` |
| Resolution of every §11.1 directive except `{{include:}}`, with every failure marker (§6.3, §7.3, §13.3–§13.5, §15.8) | ✅ |
| `{{include:}}` below Full (§17.5) | ✅ Renders `[NOT PROCESSED: include path]` with a Warning (`render-not-processed`); the path is checked as a file reference (§2.3) |
| Party and side display rules (§3.6) | ✅ |
| At least one output format (§13.6) | ✅ HTML (recommended) and plain text (optional) |
| DOCX output (§13.6, recommended) | ⚠️ Written by `-o x.docx` / `format="docx"` (0.5): numbers, cross-references, the table of contents and page numbers are Word features, not text. Checked against the ISO/IEC 29500 schemas and in LibreOffice in CI; **not yet checked in Word itself**, which is a manual step before the release. See "DOCX output", below. HTML is the format this renderer claims §13.6 with |
| A heading in a list item or a quote | ✅ Shown as a bold line: it is not a section (§4.1), so it has no number or anchor |
| Comment stripping (§8.6) | ✅ Inline comments, and comment blocks across any number of lines. As in CommonMark, a comment block left unclosed runs to the end of the document |
| Templates with answers (§15.8) | ✅ Assembled first with `legaldown-validator`'s Assembly capability (§15.7), then rendered: `answers=` / `--answers answers.yaml`. A template that needs other files is refused (see below) |
| Template view without answers (§15.8) | ✅ Conditions marked with style-defined labels; every `{{choose:}}` phrase shown as `[a / b]`; drafting notes styled; alternatives share a number |
| `{{attach:}}` resolves to the declared title without reading the file | ✅ Linked to the attachment, or to the file when placeholders are omitted |
| LegalDown attachments (§12.4, §13.8; Full, §17.4) | ✅ Beyond this level, with a reader (`resolve=` / `--attachments`): the content is rendered after the body, numbered on its own or continuing (`attachments.numbering`), and a reference across files names the attachment or the document (§13.3, `references.scoped`). See "Attachments", below |

## SHOULD and MAY features

| Feature | Status |
|---|---|
| List enumeration (§13.2) | ✅ Configurable per depth; can be disabled. Ordered lists are always renumbered. Nested lists keep their structure, so a nested item is referenced as "2.1(b)(i)" |
| Paragraph numbering and section-qualified items (§13.2) | ✅ Style settings; the `continental` style uses both. A preamble item has no section, so its label is "1", not ".1", as its designation is (`{section}` and the `.` after it are dropped) |
| Style templates in a separate file (§13.7) | ✅ YAML, layered and validated; see [docs/style-templates.md](docs/style-templates.md) |
| Table formatting and paragraph spacing and indentation in the style (§13.7, SHOULD) | ✅ Partly, `elements.*`: the font, size and colour of quotes, lists, table cells, parties, signatures and defined terms; a quote's line height, space and indent, a list's line height and item spacing; in HTML and DOCX (where they differ: docs/style-templates.md, "Elements"); `signatures.page_break_before`. Not set by a style: table borders, column widths and cell padding |
| Signature blocks (§2.2) | ✅ One per party, with `legal_name` and each representative |
| Labels following the document language (§13.7) | ✅ Built in for `en`, `cs`, `de`, `fr`, `pl`, and `sk`; any label can be set by a style |
| A conditional unit's condition is shown (§15.8, MUST) | ✅ Also for a custom style: `labels.condition` must contain `{condition}`, and each label of one shape of condition (`labels.condition_true`, `_false`, `_is`, `_is_not`) its question (and the choice ones the answer) or `{condition}`, or the style is refused. That a negated shape's words say "not" cannot be checked: a custom `condition_false` or `condition_is_not` that leaves it out misstates the condition, and is the style author's to get right (docs/style-templates.md, "Condition labels") |
| `ref-not-enumerated` Warning (§6.3, §16.3) | ✅ |
| `raw-html` Warning; raw HTML never emitted (§8.7) | ✅ Nothing is emitted: an HTML block is dropped whole, and an inline tag is dropped with its text kept. The Warning is the validator's, once per block or text that holds raw HTML other than comments (see "Text after a comment", below) |
| Automatic term recognition (§7.4, MAY) | ❌ Not supported |
| Links (§8.7) | ⚠️ Partial, a documented deviation for safety with untrusted documents: links with schemes outside the allow-list render as text with a `render-link-refused` Warning. A link is a hyperlink in HTML and shows `text <url>` in plain text when its URL is relative, a fragment, or has one of the schemes `http`, `https`, `mailto`, `tel`, `ftp`, `ftps`, `sftp`, `sip`, `sips`, `sms`, `urn`, `geo`, `news` (an allow-list, judged as a browser reads the URL). Any other scheme (`javascript:`, `file:`, `data:`, protocol handlers such as `ms-msdt:`, `vscode:`, `search-ms:`, and pseudo-schemes such as `C:\x` or `localhost:8080`), or an empty URL, is not a link: its text is shown alone, and the Warning `render-link-refused` is reported for a non-empty URL. A link with no text shows its URL as written; the text writer omits `<url>` for an autolink |
| Images and file-reference paths (§8.7, §2.3) | ✅ Every file reference (`{{include:}}`, `attachments[].file`, `amends.file`, `supersedes.file`, a `translations` value, an image) must be relative, and within the document root when one is configured (`--root DIR`, `document_root=`; see "File references", below). A path with a URI scheme (`data:` too), an absolute one (`/`, `\`, `//host`), a Windows drive path, or one with a control character is the Error `path-not-relative`; a path that leaves the root is the Error `path-outside-root`; `--strict` refuses both. Such an image shows its alt text and is never fetched or embedded; an `{{attach:}}` shows its text with no link; an include marker and an attachment's path stay as text, and no file but a declared LegalDown attachment, through the caller's reader, is ever read. A relative path (`../` included, as §2.3 defines no default root) renders `<img>` in HTML and its alt text in plain text. An empty image path shows the alt text with no diagnostic |
| Plain-text layout (§13.6, optional) | ✅ `attachments.separator` (§13.8): `none` prints no `---`; `rule` and `page-break` both print one before the attachments heading and between consecutive attachments, so the heading stays with the first (text has no pages). One quote stays one quote (blank lines keep the `>`), and the blocks of a list item are set apart by blank lines and indented under the item's label, whatever its condition label; an item that opens with a nested list, table, code block or quote has its label on a line of its own, so that block stays valid. A pipe in a table cell is backslash-escaped, and the separator row marks column alignment (`:---`, `:---:`, `---:`). A label a style blanks drops its `label: ` prefix in the title block, party details and signature blocks (a signature row with neither label nor value is omitted); HTML keeps an empty `<dt>` so its grid layout and the `<dl>` stay valid |
| Extended tables through raw HTML (§9.2, MAY) | ❌ Not supported; the HTML table is dropped with the Warning |
| Visual blank for a placeholder (§13.5 rule 6) | ✅ `placeholders.blank`; a blank that is empty, or only whitespace or invisible format characters (U+200B, U+FEFF), renders `[TBD: id]` |
| Question prompts next to blanks (§15.8, MAY) | ✅ `placeholders.show_prompt`, or the prompt as the blank itself (`placeholders.blank: "[{prompt}]"`). A blank's `note=` is never shown (§13.5 rule 4) |
| Final check (§15.9, SHOULD) | ✅ `--final` / `final=True`: the validator's `placeholder-unfilled` and `template-construct-present` Errors; with `--strict`, the document is refused |

## DOCX output (§13.6)

[ADR 0008](docs/decisions/0008-docx-word-native.md) decides the design: in the `.docx` every number, cross-reference,
table of contents entry and page number is a Word numbering definition or field, never literal text, and the values the
renderer computed are only the cached results of the fields. The document therefore reads right before any field is
updated, and stays right when a lawyer inserts a clause and updates fields.

**What is written**, in the order the HTML shows it:

- The title block (header rows and parties, borderless tables), a live table of contents (`TOC \o "1-N" \h \z \u` with cached
  entries equal to the HTML contents, each a link with a `PAGEREF` page number that Word fills in when it updates the
  field), the sections, the attachments (a heading, and each one's title with its content or as a placeholder, separated by a page break or a rule per
  `attachments.separator`), and the signature blocks (§3.6, borderless tables with signing lines, kept together on one page as
  far as one page allows).
- Headings, list items and numbered paragraphs take their numbers from Word numbering definitions: the heading styles are
  linked to a multilevel list; lists restart by structure where Word can; the continental `5.1` items and the numbered
  paragraphs ride the heading list's next level, with the lists nested in them on its reserved levels; a list nested past
  Word's nine levels goes on in further lists, up to 36 levels.
- Every `{{ref:}}` is the delimiters of its designation and `REF` fields on bookmarks, with the values the renderer computed as the cached results (`1.1.1`,
  `I.A.1.a(i)`, `1(b)(ii)`). `{{term:}}` and `{{attach:}}` are internal links; under the `none` scheme a reference is a
  field for the text of the heading.
- The template view (§15.8): condition labels, drafting notes and choices are shown as in the other formats. Alternatives that
  share a number are paragraphs with no number of their own whose number is a `REF` field of the first.
- Images are their alt text (no file is read, §2.3, §17.6). A link is a hyperlink for the same schemes as in HTML.
- A style setting that Word cannot express (a `%` length, a colour name Word does not know) is a style error when the
  format is `docx`, before anything is rendered.

**Differences from the other formats**, each reported with a `render-docx-*` diagnostic (the renderer's own rule ids, not the
specification's) at the line of the unit or the reference, once per finding and once for references that fail alike:

| Rule | Level | Meaning |
|---|---|---|
| `render-docx-reference` | Warning | A `{{ref:}}` that Word's fields cannot compose is written as its text: right when the file is opened, but it does not follow edits. The message names the class: a number with text or punctuation around its counter that the reference does not have, where Word's `\t` switch may not be relied on to leave it out (`docx.reference_text_switch`: `off`, `documented`, `guess`); or a number holding the counters of other units that the reference writes itself (`{section}.{n}` under a ref `{n}`). Also this rule: the counter of a heading level the document skips (the Core Error `heading-skip`) is text between the fields of the units that do hold theirs, and a reference that reads differently in Word for another reason |
| `render-docx-reference-cycle` | Warning | Under the `none` scheme, a heading's title refers back to the heading: the reference is written as text |
| `render-docx-section-label` | Warning | A label shows a number that Word's list cannot show there (the section's number on a list that is not the heading list, or the counters of the enclosing items on a list that cannot carry them): Word draws a shorter label, named in the message. References stay fields |
| `render-docx-letter-overflow` | Warning | Past 26 a letter counter reads `aa`, `bb`, `cc` in Word and `aa`, `ab`, `ac` in the renderer |
| `render-docx-roman-overflow` | Warning | Word writes Roman numerals of 4000 and over differently |
| `render-docx-list-depth` | Warning | A list is nested past 36 levels: the items past it are numbered in the format of the last level and restart by fixed values |
| `render-docx-shared-counter` | Warning | A unit shares a counter with others in Word (a sub-heading and the items of its section, a list that goes on from another) and is restarted at its number: right when opened, but a fixed value that does not follow edits made before it |
| `render-docx-number-mismatch` | Warning | Any other difference between Word's number and the renderer's: a catch-all that does not occur outside documents that skip a heading level |
| `render-docx-alternative` | Info | Alternatives that share a number show it as a field of the first: deleting the first in Word breaks the others and every reference to the shared identifier. Render with the condition values or answers for a final document. Once per document |
| `render-docx-static-restart` | Info | A list restarts by a fixed setting, not by structure: nested in a list of another kind, in an item on the heading list that it cannot ride, in an alternative, or the one that begins the next list past nine levels. A parent item added in Word does not restart it |
| `render-docx-libreoffice-count` | Info | Items are numbered as the renderer does in Word but one or more higher in LibreOffice, which counts a level that nothing in the list numbered before a deeper item as 1. Nothing in the file is wrong for Word. Once per document |
| `render-docx-reference-word-only` | Info | A reference relies on Word's `\t` switch, which LibreOffice ignores: there it shows the whole number. Once per document |

Two more differences are not reported, since they follow from the format: at `contents.depth: 1` the attachment titles are
first-level entries of the contents, where the HTML indents them one level more; and the contents show a later
alternative's shared number.

**How it is checked.** In CI, on every part of every document of the corpus (the specification's examples and valid
fixtures, the test documents and documents written to stress the numbering) under the `default`, `outline` and
`continental` styles:

- every part validates against the ISO/IEC 29500-4 transitional schemas, and rendering twice gives the same bytes;
- LibreOffice opens the document, updates its fields and indexes, and what it shows is what the plain-text writer prints
  (numbers, references, contents entries, attachments, signatures), except where a diagnostic above says Word draws a
  number differently (`tests/test_docx_acceptance.py`);
- after a heading, a list item, a nested item and a numbered paragraph are inserted and a clause is deleted in
  LibreOffice, as a lawyer does, and the fields are updated, the document reads as the plain-text writer prints the source
  with the same edits (the same module; the finer cases, with the cached results made wrong on purpose, are in
  `tests/test_docx_roundtrip.py`).

LibreOffice is the oracle available to CI, and it differs from Word in a few places: it ignores `\t`, `lvlRestart`,
`SEQ \s` and `w:updateFields`, and counts a level that nothing numbered before a deeper item as 1. What only Word shows
(the contents' page numbers, what `\t` does, the count of an unused level, numbering after an insertion, and every
other Word-only assumption of the plan) is a manual checklist before each release (`.github/PUBLISHING.md`).

## Known limitations

- **Assembly reads attachments only.** A template with include fragments or `translations` is refused
  when rendered with answers, as §17.6 requires below Full, and so is one with LegalDown attachment
  files unless there is a reader for them.
  A template with Errors is refused too, since §15.7.2 defines no output for one.
- **Line numbers (§16.9).** Every diagnostic names its line, the validator's and the renderer's
  own (`render-ref-ambiguous`, `ref-not-enumerated`, `render-not-processed`,
  `render-link-refused`, `path-not-relative`, `path-outside-root`, `render-term-limit`, `render-term-too-long`,
  `render-designation-cycle`, `render-designation-limit`, `render-title-cycle`, `render-title-limit`,
  `render-locale-fallback`, and the `render-docx-*` rules of the DOCX planner), and the CLI prints it as
  `file:line:`. The renderer's line is the
  **first line of the block it is in**, as `Document.line_of` gives it, whatever line the
  directive itself is on: a paragraph's, a table's header row, a quote's first `>`, a code
  block's opening fence, a heading's (a section title); for a list item, the line of **its marker**
  (nested items too), also for the blocks the item holds; a block inside a quote has the quote's
  line, since the validator addresses nothing deeper. A `{{ref:}}` or `{{term:}}` paragraph is
  lifted by the validator and written back, so the renderer cannot place the directive in it; the
  validator's own diagnostics for a directive can therefore name a later line of a paragraph than
  the renderer's do, until [validator#93](https://github.com/ForLegalAI/legaldown-validator/issues/93).
  Findings about frontmatter are at the line of their key: the `language` key for
  `render-locale-fallback` of the document's language, and the `title`, `subtitle`, `version`,
  `effective_date`, `sides[].label`, a field of a party (`legal_name`, `label`, `address`,
  `identification_number`, `date_of_birth`, a custom field, a representative's `name` or `title`:
  each at its own key, or where the source writes the value, as with a `<<` merge; the party's key
  where it writes none) or `attachments[].title` for a directive in that value
  (also where the body shows it, as `{{attach:}}` or `{{party:}}` do). A finding in a term's text
  is at the term's definition, whichever reference asks for it first; `render-term-limit` is at the
  definition being worked out when the limit was reached; `render-designation-cycle` is at the
  heading it closes on, and `render-designation-limit` at the first heading that reached a limit
  (or, for a reference longer than the cap, at the reference). The same finding (rule, level and
  message) is reported once, at the lowest line it is seen at: the same refused link, or the same
  non-relative image path, on two lines is one diagnostic, at the earlier of them, whichever the
  renderer reached first (it works out the body before the title block). The renderer's own
  diagnostics are listed in the order of their lines (none last), after the validator's. A document with no source to
  name a line of (built from a dict) reports no line. With `answers`, the lines are those of the
  assembled document (§15.8), not of the template file.
- **File references (§2.3).** The validator (since 0.5.0) reports `path-not-relative` for every
  file reference §2.3 lists, each occurrence at its own line (an image at the line it is written on,
  a reference-style image at its definition's). It is given no document root, so the renderer
  reports `path-outside-root` itself, and `path-not-relative` for a path the validator reads
  differently (an attachment's link is a URL to the renderer, read percent-decoded). It leaves its
  own report out when the validator names the same path, at any line.
  A path with both problems (`/../x`) is `path-not-relative`. The validator's reports are at the
  line the `{{include:}}` or image is written on, or of the frontmatter key (`attachments[].file`,
  `amends.file`, `supersedes.file`, `translations.<language>`); the renderer's own are at the line of
  the block holding the `{{include:}}` or image, or of the key, like the rest of its findings. For an
  image below the first line of its block the two rules can therefore name different lines.
  The checks are lexical, as §2.3 says: no path is resolved against the file system, no symbolic
  link is followed, and no file is read or its existence checked (that is Full, §17.4).
  The containment rule runs only where a root is set, as §2.3 says (it defines no default root,
  and a renderer for documents it does not control SHOULD set one): `--root DIR`, or
  `RenderOptions.document_root`. The root is the boundary, and the base of a path is the directory
  of the document relative to it, so `../shared/a.lgd` is within the root from `<root>/contracts/x.lgd`
  and outside it from `<root>/x.lgd`. `render_file` and the command line say where the document is
  (`RenderOptions.document_path`); text given to `render()`, or standard input, is at the root. A
  document outside the root, or on another Windows drive, is an `OptionsError` (exit 2).
  How a path is read: a backslash is a separator, so `..\..\x` leaves the root as `../../x` does
  (the renderer's reading; a leading `\` is not relative anyway); `..` followed by dots and
  spaces (`.. `, `...`) is `..`, and `.` followed by spaces is `.` (Windows reads them so);
  tabs and newlines inside a scheme, and spaces and control characters at either end, are ignored
  as a browser ignores them. A control character left inside a path (NUL, ESC, any other of Unicode
  category Cc), after the decoding below and what is ignored above, makes it `path-not-relative`;
  a newline at the end of a YAML block scalar is ignored. Percent-encoding is
  decoded once, only for what is used as a URL, an image's source and the link `{{attach:}}` would
  make to an attachment's file: there `%2e%2e/` is `../`. A path in the frontmatter or an
  `{{include:}}` is a file name, read as written, where `%2e%2e` is a directory with that name.
  An attachment's `file` is read as a URL only where it becomes a link (`attachments.render: omit`
  with `{{attach:}}`), so a percent-encoded traversal in it is reported only in that mode.
  A relative file name with a colon before any `/` reads as a URI scheme (§2.3), so it is
  `path-not-relative`: write `./report:v2.png`.
  `supersedes` as a plain string describes the superseded document (§3.2) and is not a path.
  Markdown links (`[text](/etc/passwd)`, §8.7) are not file references and stay governed by the
  link allow-list (`render-link-refused`): they are links the reader may follow, not files the
  renderer would read.
- **Documents from others (§2.3).** `RenderOptions.untrusted` / `--untrusted` is the switch for a
  service that renders what its users send: it requires a document root (`OptionsError`, exit 2,
  without one; §2.3 says such a renderer SHOULD set one) and loads the style untrusted
  (`load_style(trusted=False)`: a built-in name, a mapping or YAML text, never a file; `extends`
  only a built-in; plain CSS values only; no `html.extra_css`; `values.date` one of the four names;
  free text at most 200 characters; each field at most once in `placeholders.blank` and the condition labels; no YAML
  aliases; at most 64 KiB).
  Every style, trusted or not, is refused when a value written into the stylesheet contains `/*`,
  `*/`, `</`, a backslash, a control character or a line break, or when `html.extra_css` contains
  `</style`. Style values never come from the document, which is never emitted as HTML or CSS (§8.7).
- **Nesting limit.** The validator reads lists 64 levels deep and quotes 16; deeper, an item's or
  quote's content is its text. The renderer follows it, and refuses (`DocumentError`) a document
  in which the enclosing lists and quotes plus one text's inline formatting (emphasis, links) nest
  more than 100 levels, while building it and before resolving or writing it, so no document can
  exhaust the stack. The count is per text: a defined term's own text (`"A *b*" {{def: x}}`) is
  built separately, so the emphasis inside the term does not add to the emphasis around it. Each
  is checked against the limit with the enclosing lists and quotes, and their sum can exceed 100.
- **Comment-only items and quotes.** A list item whose blocks are all comments or raw HTML is
  left out (§8.6: the author removed it), and so is a list left with no items and a quote that
  holds only comments. Numbers and designations are those of the items that remain. An item with
  no content at all keeps its place (CommonMark), and so does an empty drafting note, whose label
  is the template construct (§15.6).
- **Text after a comment.** A comment that starts a line is a CommonMark HTML block, which ends at
  the line holding `-->`. Anything after the `-->` on that line belongs to the block and is dropped
  with it, with the validator's `raw-html` Warning: `<!-- c --> text` renders nothing (the lines
  after it are ordinary paragraphs again). A line holding only the comment is dropped with no
  Warning, and a comment inside a line of text (`before <!-- c --> after`) is dropped alone,
  keeping the text around it (§8.6).
- **Directives in a link or image destination.** A destination is not text: `[x](#{{ref: a}})`,
  `<https://e.com/{{ref: a}}>` and `![i](p/{{field: x}}.png)` are not resolved. The `href` or `src`
  holds the directive's source, percent-encoded (`#%7B%7Bref:%20a%7D%7D`). The validator still reads
  the directive, so a broken `{{ref:}}` there is reported (`ref-broken`), and the visible text of
  an autolink shows it resolved, unlike its target. Directives in link text and alt text are
  resolved.
- **Table cells.** A row with more cells than the header has loses the extra cells, as GFM
  specifies, with no diagnostic from the validator or the renderer; a shorter row is padded with
  empty cells.
- **Parties and `{{party:}}`.** The title block lists each party as an identification block, by
  `legal_name` (then `label`, then `name`), and the signature blocks use `legal_name` (§3.6). The
  text uses `label`, falling back to `legal_name` (§3.6): "the Seller" in a sentence, "Acme
  Corporation" in the title block.
- **`{{term:}}` text.** A `{{term:}}` shows the term as rendered at its first definition in the
  body, with its Markdown, `{{ref:}}`s and placeholders resolved as at the definition
  (`"A *b* c" {{def: abc}}` is "A b c", `"Fee per {{ref: h}}"` is "Fee per 1"), not the term's raw
  source; `label=` overrides it. A definition not in the body (a template's other alternative)
  falls back to the validator's term text.
  A term that refers to itself, directly or through other terms (`"A {{term: a}}" {{def: a}}`), is
  rendered without looping: the inner reference shows its `label=`, else the definition id. A term text
  worked out inside a cycle depends on which terms are open, so it is kept with the open terms it
  depends on and reused only where those are open; a text with no cycle is worked out once per term,
  also in a heading read before the targets are known (§13.3). Terms that name each other can still
  ask for more different texts than any cache holds, so the extra work is bounded: a term's first text
  is free, and past 200,000 inline nodes resolved inside later texts of the same term (nested ones
  included), 32 terms open inside one another, or 60 inline levels (emphasis, links, terms) added
  inside the outermost open term, a `{{term:}}` shows its `label=` or definition id and the Warning
  `render-term-limit` is reported, once. The nesting limit counts from where the outermost open term
  began, so the levels a block already has there (the builder allows 100 in a block) are not counted: a
  term in a single block, however deeply formatted, and the first term in it, are never cut by it,
  and a term inside it is cut only when its own text nests 60 or more levels further. While
  designations are worked out (below) the count is from the heading. Any number of terms that do not
  name each other resolve in full and never reach the limit. A term text is capped at 1,000 characters
  of plain text, checked as it is built (no real defined term comes near it; a chain of terms that each
  read the next twice would otherwise ask for a text of 2^n words): a longer one is shown by its
  definition id in `{{term:}}` (a `label=` still wins), and the Warning `render-term-too-long` names the
  id, once. The
  specification's `definition-circular` Warning (§16) is the validator's (since 0.5.0), reported
  once for each set of definitions that lead round to each other.
- **Ambiguous references.** Each list starts again at its first number, as contracts are usually
  drafted, so two lists in one section can both have an item "(a)", and a style can number a
  paragraph or an item like a subsection ("1.1"). A `{{ref:}}` to a section, paragraph, or list
  item whose designation another of them also reads as renders with a `render-ref-ambiguous`
  Warning. It is a hint: it is left out when the two can never appear together (alternatives,
  exclusive conditions), but the condition the reference itself stands under is not considered.
  Lists in quotes and drafting notes are not counted, and a second use of an identifier is left
  to the validator's `anchor-duplicate`.
- **Designations under the `none` scheme (§13.3).** A `{{ref:}}` shows the target's heading as
  rendered: the references and terms in the heading resolved, as plain text with white space
  collapsed (`# About {{ref: ov}}` is "About Overview"), then the item path or paragraph number for
  an item or paragraph ("Termination (a)"). A heading that refers back to itself, directly or
  through other headings or terms, reads as its text without references where the circle closes
  (`render-designation-cycle`). Headings read through more than 32 headings, nested more than 60
  inline levels while headings and terms are read through each other, or longer than 1,000
  characters once resolved are designated by their text as written, without the references in them
  (`render-designation-limit`), and a reference shows at most the first 1,000 characters of a
  designation (an item or paragraph keeps its own piece after it), which `render-designation-limit`
  also says. A ring of more than 32 headings is reported as a limit, not a cycle, and a heading with 59
  or more nested emphasis levels that holds a reference can reach the nesting limit after one hop. A
  heading read from the text of a term it uses is a cycle through that term. A heading in a cycle or
  past a cap, or one whose terms reach into one, may read differently from the designation
  references show; the Warning says so. A heading that shows a frontmatter value (`{{party:}}`,
  `{{attach:}}`) whose text holds a `{{ref:}}` is not designated through it. Alternative sections
  sharing an identifier (§15.4) keep their own heading text, and a reference to the identifier
  shows the first alternative's.
- **Labels under the `none` scheme.** A style label that shows `{section}` (such as the default
  paragraph label `{section}.{n}`) shows the section's designation there (its heading text, as
  above), while `{{ref:}}` to an item writes the §13.3 path after it ("Termination 1"), so the two
  can differ.
- **Malformed directives** (a §11.2 grammar violation) render their type's marker without a value,
  for example `[INVALID AMOUNT]`. The specification defines no marker for this case.
- **One parser.** The renderer builds from the validator's document model only
  ([ADR 0007](docs/decisions/0007-one-parser-validator-model.md)). Anchors, markers, and the
  template view therefore always agree with the validator's diagnostics. Link reference
  definitions (`[label]: url`) are in the model since validator 0.5.0
  ([#92](https://github.com/ForLegalAI/legaldown-validator/issues/92)): they render nothing, and
  the links and images that name their label take the first definition of it in the document, as
  in CommonMark. A list item that holds nothing but definitions (and comments) is left out, as a
  comment-only item is, rather than shown as a numbered clause with no text.

## Attachments

With a reader ([ADR 0009](docs/decisions/0009-attachments-through-a-reader.md)), a LegalDown attachment file (`.lgd`
within the document's own directory) is part of the document:

- Its opening and its sections stand under its title, in the order the attachments are declared. A file that is not
  LegalDown, or is outside the document's directory (`../x.lgd`), stays a titled placeholder.
- A file that does not exist is the Error `attachment-file-missing`. That one, a file that is no attachment file (it has
  frontmatter or a level 1 heading), the document itself, a name with a colon, a backslash or its extension in capitals,
  one that cannot be parsed or nests too deeply, and any that would take the attachments past 5,000,000 characters or 50,000 lines together (a
  file counts once for each attachment that declares it) show `[NOT PROCESSED: attachment path]` with an Error
  (`render-not-processed`), under `attachments.render: omit` too.
- Identifiers, terms and references are one set over all the files. A finding in an attachment names that file, by its
  path from the document, and its line there. Paths in it (images, links) are relative to it (§2.3) and are written in the
  output relative to the document.
- With answers, a condition on a list item, or on a paragraph with an anchor, that stands in an attachment before its
  first heading is not decided by the assembler of `legaldown-validator` 0.6.0. The render is refused
  (`render-not-processed`) when a condition is left; a heading above it makes it an ordinary one.
- The title of an attachment reads the same as its heading, in a link to it and before a reference into it. A reference
  in the title says which part it leads to, unless that is the document or the attachment itself: "Prices under Annex B,
  1". Titles that refer into each other's attachments are a circle (`render-title-cycle`).
- A reference to what stands in an attachment before its first heading, and has no number, reads as the attachment's title
  (`ref-not-enumerated`). With no heading anywhere above it, that text is the document's preamble (§4.4) to
  `legaldown-validator` 0.6.0, and an anchor there is text.
- The validator's `ldv-check-skipped` still counts `attachment-file-missing` among the checks not performed: it does not
  make that check, the renderer does.
- In Word, the headings are paragraphs of the styles `Attachment Heading 1` to `Attachment Heading 5`.
- In HTML they start at `<h4>`, under the title's `<h3>`; the fourth level and those below it are all `<h6>`.

## Beyond this level (Full, §17.4)

These are not processed, and each renders visibly rather than being dropped:

- includes (§12)
- amendment processing (§7.5)
- bilingual sets (§14)
- file existence checks, but for LegalDown attachments with a reader
