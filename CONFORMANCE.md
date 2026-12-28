# Conformance

`legaldown-render` 0.11.0 claims **Render, one file** of the LegalDown specification **0.3** (§17.1). Rendering includes
validation of the same file, which is that of `legaldown-validator` 0.7: its own
[CONFORMANCE.md](https://github.com/ForLegalAI/legaldown-validator/blob/main/CONFORMANCE.md) lists the rules it covers.
Beyond the claim, the renderer reads LegalDown attachments when it is given a reader (see "Attachments", below), and
assembles a template with answers through the validator's assembler.

It is checked against the specification's own examples and fixtures corpus (`tests/conformance/`):

- every document renders to HTML, to text and to DOCX
- every internal link resolves to an anchor that exists
- each invalid fixture for an Error of §13.5 renders that Error's failure marker
- each template of the assembly fixtures, rendered with its answers, is its expected document rendered

## What rendering requires

| Requirement | Status |
|---|---|
| Section numbering generated at render time, configurable per job (§13.1) | ✅ `decimal`, `legal-outline`, `mixed`, `none`, and custom level formats; per job with `--set numbering.scheme=…` |
| Every directive, with every failure marker (§11, §13.4, §13.5) | ✅ |
| References (§13.3) | ✅ The designation of a section, an item, or a paragraph; one into another file names it: "2 (Schedule A: Fees)". A paragraph the style does not number has no designation: `[BROKEN REF: id]` and the Error `ref-not-enumerated`. Two targets that read alike are the Warning `ref-ambiguous` |
| Files that are not read, and other content that is not processed (§17.2) | ✅ A marker in its place and the Warning `content-not-rendered`: `[NOT PROCESSED: include path]`, and an attachment's title with `[NOT PROCESSED: attachment path]` below it. A reference or term that such a file may declare is `[NOT PROCESSED: ref id]` or `[NOT PROCESSED: term id]`. So is a term that a LegalDown document in `amends.file`, which is never read, may declare (§7.5); its `label` does not replace the marker |
| Parties (§3.6, §7.3) | ✅ The title block lists them by side with their details; `{{party:}}` prints the legal name or its `label`. A style that leaves the parties or the signature blocks out is told so (`render-parties-omitted`, `render-signatures-omitted`) |
| Values in the document's language (§10) | ✅ Never converted or rounded. A configured locale chooses a format within the language; one of another language is not used (`render-locale-fallback`) |
| At least one output format (§13.6) | ✅ HTML (recommended) and plain text (optional) |
| DOCX output (§13.6, recommended) | ⚠️ Written by `-o x.docx` / `format="docx"` (0.5): numbers, cross-references, the table of contents and page numbers are Word features, not text. Checked against the ISO/IEC 29500 schemas and in LibreOffice in CI; **not yet checked in Word itself**, which is a manual step before the release. See "DOCX output", below. HTML is the format this renderer claims §13.6 with |
| Text of the document is escaped (§13.6) | ✅ In every format; raw HTML is printed as text (§8.7), and nothing in a document becomes markup or CSS |
| Headings and lists in a quote or a list item (§4, §13.2) | ✅ A heading there is a bold line: it opens no section, so it has no number or anchor. A list in a quote or a drafting note keeps the numbers it is written with |
| Attachments (§13.8) | ✅ In declared order after the body, each with its title. A LegalDown file is shown by its content or by the marker above; any other is its title and its file's name |
| Template view without answers (§T8) | ✅ Conditions marked with style-defined labels; every `{{choose:}}` phrase shown as `[a / b]`; drafting notes styled; alternatives share a number |
| Templates with answers (§T7, §T8) | ✅ Assembled first by `legaldown-validator`, then rendered: `answers=` / `--answers answers.yaml`. A template with Errors, or with files that are not read, is refused |
| Final check (§16.12) | ✅ `--final` / `final=True`: a document with any Error is refused, and a blank, a template construct or a file that is not read is an Error |

## SHOULD and MAY features

| Feature | Status |
|---|---|
| List enumeration (§13.2) | ✅ Configurable per depth; a bullet list's can be disabled, but a list a reference leads to is enumerated all the same. Ordered lists are numbered 1., 2., 3. Every list starts at its first number. A nested item is referenced as "2.1(b)(i)" |
| Paragraph numbering and section-qualified items (§13.2) | ✅ Style settings, for paragraphs or for items; the `continental` style uses them. What is before the first heading has no section: its paragraphs are not numbered, and its items are "(a)" |
| Style templates in a separate file (§13.7) | ✅ YAML, layered and validated; see [docs/style-templates.md](docs/style-templates.md) |
| Table formatting and paragraph spacing and indentation in the style (§13.7) | ✅ Partly, `elements.*`: the font, size and colour of quotes, lists, table cells, parties, signatures and defined terms; a quote's line height, space and indent, a list's line height and item spacing; in HTML and DOCX (where they differ: docs/style-templates.md, "Elements"); `signatures.page_break_before`. Not set by a style: table borders, column widths and cell padding |
| Signature blocks (§2.2) | ✅ One per party that signs (`signs: false` has none), with `legal_name` and each representative |
| Labels following the document language (§13.7) | ✅ Built in for `en`, `cs`, `de`, `fr`, `pl`, and `sk`; any label can be set by a style |
| A conditional unit's condition is shown (§T8) | ✅ Also for a custom style: `labels.condition` must contain `{condition}`, and each label of one shape of condition (`labels.condition_true`, `_false`, `_is`, `_is_not`) its question (and the choice ones the answer) or `{condition}`, or the style is refused. That a negated shape's words say "not" cannot be checked: a custom `condition_false` or `condition_is_not` that leaves it out misstates the condition, and is the style author's to get right (docs/style-templates.md, "Condition labels") |
| Automatic term recognition (MAY) | ❌ Not supported |
| Links (§8.7) | ✅ A link to an `http`, `https`, `mailto` or `tel` address is a hyperlink in HTML and DOCX, and `text <url>` in plain text. Any other address prints the text alone; the Warning `link-address-invalid` is the validator's. A link with no text shows its address; the text writer omits `<url>` for an autolink |
| Images (§8.7) | ✅ `<img>` in HTML with the path as written, percent-encoded; no image file is read. Plain text and DOCX show the alt text, or `[NOT PROCESSED: image path]` with `content-not-rendered` where there is none. An image whose path breaks a rule of §2.3 is shown so in HTML too |
| Plain-text layout (§13.6, optional) | ✅ `attachments.separator` (§13.8): `none` prints no `---`; `rule` and `page-break` both print one before the attachments heading and between consecutive attachments, so the heading stays with the first (text has no pages). One quote stays one quote (blank lines keep the `>`), and the blocks of a list item are set apart by blank lines and indented under the item's label, whatever its condition label; an item that opens with a nested list, table, code block or quote has its label on a line of its own, so that block stays valid. A pipe in a table cell is backslash-escaped, and the separator row marks column alignment (`:---`, `:---:`, `---:`). A label a style blanks drops its `label: ` prefix in the title block, party details and signature blocks (a signature row with neither label nor value is omitted); HTML keeps an empty `<dt>` so its grid layout and the `<dl>` stay valid |
| Visual blank for a placeholder (§13.5) | ✅ `placeholders.blank`; a blank that is empty, or only whitespace or invisible format characters (U+200B, U+FEFF), renders `[TBD: id]` |
| Question prompts next to blanks (§T8, MAY) | ✅ `placeholders.show_prompt`, or the prompt as the blank itself (`placeholders.blank: "[{prompt}]"`) |

## DOCX output (§13.6)

[ADR 0008](docs/decisions/0008-docx-word-native.md) decides the design: in the `.docx` every number, cross-reference,
table of contents entry and page number is a Word numbering definition or field, never literal text, and the values the
renderer computed are only the cached results of the fields. The document therefore reads right before any field is
updated, and stays right when a lawyer inserts a clause and updates fields.

**What is written**, in the order the HTML shows it:

- The title block (header rows and parties, borderless tables), a live table of contents (`TOC \o "1-N" \h \z \u` with cached
  entries equal to the HTML contents, each a link with a `PAGEREF` page number that Word fills in when it updates the
  field), the sections, the attachments (a heading, and each one's title with its content or the name of its file, separated by a page break or a rule per
  `attachments.separator`), and the signature blocks (§2.2, borderless tables with signing lines, kept together on one page as
  far as one page allows).
- Headings, list items and numbered paragraphs take their numbers from Word numbering definitions: the heading styles are
  linked to a multilevel list; lists restart by structure where Word can; the continental `5.1` items and the numbered
  paragraphs ride the heading list's next level, with the lists nested in them on its reserved levels; a list nested past
  Word's nine levels goes on in further lists, up to 36 levels.
- Every `{{ref:}}` is the delimiters of its designation and `REF` fields on bookmarks, with the values the renderer computed as the cached results (`1.1.1`,
  `I.A.1.a(i)`, `1(b)(ii)`). `{{term:}}` and `{{attach:}}` are internal links; under the `none` scheme a reference is a
  field for the text of the heading.
- The template view (§T8): condition labels, drafting notes and choices are shown as in the other formats. Alternatives that
  share a number are paragraphs with no number of their own whose number is a `REF` field of the first.
- Images are their alt text (no file is read, §2.3, §8.7). A link is a hyperlink for the same schemes as in HTML.
- A style setting that Word cannot express (a `%` length, a colour name Word does not know) is a style error when the
  format is `docx`, before anything is rendered.

**Differences from the other formats**, each reported with a `render-docx-*` diagnostic (the renderer's own rule ids, not the
specification's) at the line of the unit or the reference, once per finding and once for references that fail alike:

| Rule | Level | Meaning |
|---|---|---|
| `render-docx-reference` | Warning | A `{{ref:}}` that Word's fields cannot compose is written as its text: right when the file is opened, but it does not follow edits. The message names the class: a number with text or punctuation around its counter that the reference does not have, where Word's `\t` switch may not be relied on to leave it out (`docx.reference_text_switch`: `off`, `documented`, `guess`); or a number holding the counters of other units that the reference writes itself (`{section}.{n}` under a ref `{n}`). Also this rule: the counter of a heading level the document skips (the Error `heading-skip`) is text between the fields of the units that do hold theirs, and a reference that reads differently in Word for another reason |
| `render-docx-section-label` | Warning | A label shows a number that Word's list cannot show there (the section's number on a list that is not the heading list, or the counters of the enclosing items on a list that cannot carry them): Word draws a shorter label, named in the message. References stay fields |
| `render-docx-letter-overflow` | Warning | Past 26 a letter counter reads `aa`, `bb`, `cc` in Word and `aa`, `ab`, `ac` in the renderer |
| `render-docx-roman-overflow` | Warning | Word writes Roman numerals of 4000 and over differently |
| `render-docx-list-depth` | Warning | A list is nested past 36 levels: the items past it are numbered in the format of the last level and restart by fixed values |
| `render-docx-shared-counter` | Warning | A unit shares a counter with another list in Word and is restarted at its number: right when opened, but a fixed value that does not follow edits made before it. Not known to happen in a document without Errors, since a section numbers its paragraphs, items and subsections apart (§13.2) |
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

- **Files.** The claim is for one file: includes (§12), earlier documents of an amendment (§7.5), and translations (§14) are
  not read, and no file is looked for but LegalDown attachments with a reader. What was not checked for that reason is
  the validator's `check-not-performed`.
- **A template with files.** One with includes or `translations` is refused when rendered with answers (§17.1), and so is one
  with LegalDown attachment files unless there is a reader for them.
- **Line numbers (§16.9).** Every diagnostic names its file and its line, and the CLI prints it as `file:line:`. A finding of
  the renderer's own is at the **first line of the block it is in**, whatever line the directive is on: a paragraph's, a
  table's header row, a quote's first `>`, a code block's opening fence, a heading's; for a list item, the line of **its
  marker** (nested items too), also for the blocks the item holds. The validator's name the line of the directive. Findings
  about frontmatter are at the line of their key. A finding in a term's text is at the term's definition, whichever
  reference asks for it first. The same finding (rule, level and message) is reported once, at the lowest line it is seen
  at. The renderer's own are listed in the order of their lines, after the validator's. With `answers`, the lines are those
  of the assembled document (§T8), not of the template file.
- **File references (§2.3).** The validator reports `path-not-relative`. It is given no document root, so the renderer reports
  `path-outside-root` itself, and `path-not-relative` for a path the validator reads differently. It leaves its own report out when the validator names the same path, at any
  line. The checks are lexical: no path is resolved against the file system, and no symbolic link is followed.
  The containment rule runs only where a root is set, as §2.3 says (it defines no default root): `--root DIR`, or
  `RenderOptions.document_root`. The root is the boundary, and the base of a path is the directory
  of the document relative to it, so `../shared/a.lgd` is within the root from `<root>/contracts/x.lgd`
  and outside it from `<root>/x.lgd`. `render_file` and the command line say where the document is
  (`RenderOptions.document_path`); text given to `render()`, or standard input, is at the root. A
  document outside the root, or on another Windows drive, is an `OptionsError` (exit 2).
  How a path is read: a backslash makes it not relative; `..` followed by dots and
  spaces (`.. `, `...`) is `..`, and `.` followed by spaces is `.` (Windows reads them so);
  tabs and newlines inside a scheme, and spaces and control characters at either end, are ignored
  as a browser ignores them. A control character left inside a path (NUL, ESC, any other of Unicode
  category Cc) makes it `path-not-relative`. A path is a file name, read as written: `%20` is not a space, and `%2e%2e` is a
  directory with that name (but a reader is not asked for an attachment whose path leaves the directory once decoded). In
  HTML, an image's is percent-encoded, so that it still names the same file (§13.6): `a%20b#1.png` is `a%2520b%231.png`.
  A relative file name with a colon before any `/` reads as a URI scheme (§2.3), so it is
  `path-not-relative`: write `./report:v2.png`. (A template with such a path cannot be rendered with `answers`:
  legaldown 0.7.0 takes the file to be missing and refuses to assemble it.)
- **Documents from others (§2.3).** `RenderOptions.untrusted` / `--untrusted` is the switch for a
  service that renders what its users send: it requires a document root (`OptionsError`, exit 2,
  without one; §2.3 says such a renderer SHOULD set one) and loads the style untrusted
  (`load_style(trusted=False)`: a built-in name, a mapping or YAML text, never a file; `extends`
  only a built-in; plain CSS values only; no `html.extra_css`; `values.date` one of the four names;
  free text at most 200 characters; each field at most once in `placeholders.blank`, `references.scoped` and the condition
  labels; no YAML aliases; at most 64 KiB).
  Every style, trusted or not, is refused when a value written into the stylesheet contains `/*`,
  `*/`, `</`, a backslash, a control character or a line break, or when `html.extra_css` contains
  `</style`. Style values never come from the document, which is never emitted as HTML or CSS (§8.7).
- **Nesting limit.** The validator reads lists 64 levels deep and quotes 16; deeper, an item's or
  quote's content is its text. The renderer follows it, and refuses (`DocumentError`) a document
  in which the enclosing lists and quotes plus one text's inline formatting (emphasis, links) nest
  more than 100 levels, while building it and before resolving or writing it, so no document can
  exhaust the stack. The count is per text: a defined term's own text is
  built separately, so the emphasis inside the term does not add to the emphasis around it. Each
  is checked against the limit with the enclosing lists and quotes, and their sum can exceed 100.
- **Comment-only items and quotes.** A list item whose blocks are all comments is
  left out (§8.6: the author removed it), and so is a list left with no items and a quote that
  holds only comments. Numbers and designations are those of the items that remain. An item with
  no content at all keeps its place (CommonMark), and so does an empty drafting note, whose label
  is the template construct (§T6).
- **Table cells.** The extra cells of a row with more cells than the header are not printed (the Error
  `table-excess-cells`); a shorter row is padded with empty cells.
- **`{{term:}}` text.** A `{{term:}}` shows the term as rendered at its definition, with its `{{ref:}}`s and placeholders
  resolved (`"Fee per {{ref: h}}"` is "Fee per 1"), and without its quotation marks; `label=` overrides it.
  A term that refers to itself, directly or through other terms (`"A {{term: a}}" {{def: a}}`), is
  rendered without looping: the inner reference shows its `label=`, else the definition id. Terms that name each other can
  ask for more different texts than any cache holds, so the work is bounded: a term's first text
  is free, and past 200,000 inline nodes resolved inside later texts of the same term (nested ones
  included), 32 terms open inside one another, or 60 inline levels (emphasis, links, terms) added
  inside the outermost open term, a `{{term:}}` shows its `label=` or definition id and the Warning
  `render-term-limit` is reported, once. A term text is capped at 1,000 characters
  of plain text (no real defined term comes near it; a chain of terms that each
  read the next twice would otherwise ask for a text of 2^n words): a longer one is shown by its
  definition id in `{{term:}}` (a `label=` still wins), and the Warning `render-term-too-long` names the
  id, once.
- **Long headings and titles.** A reference shows at most the first 1,000 characters of a heading (under the `none` scheme)
  or of the title of another file, with `…` after them and the Warning `render-text-limit`.
- **One parser.** The renderer builds from the validator's document model only
  ([ADR 0007](docs/decisions/0007-one-parser-validator-model.md)), and takes the numbers, the identifiers and the
  directives from it. Anchors, markers, and the template view therefore always agree with the validator's diagnostics.

## Attachments

With a reader ([ADR 0009](docs/decisions/0009-attachments-through-a-reader.md)), a LegalDown attachment file (`.lgd` or
`.legaldown`, within the document's own directory) is part of the document:

- Its opening and its sections stand under its title, in the order the attachments are declared, and its sections are
  numbered from the first number (§13.8). A file that breaks a rule for attachment files (it has frontmatter, a level 1
  heading) is shown with the validator's Errors.
- A file is used once (§12.2): the second attachment that declares it, or one whose file is included too, shows the marker for
  a file that is not read, and so does one outside the document's directory (`../x.lgd`), one with a path that is not
  relative, and one that does not exist (the Error `attachment-file-missing`).
- A file that would take the attachments past 5,000,000 characters or 50,000 lines together is not read, and one that nests
  more than 100 levels deep (above) is not rendered: the marker, and the Error `render-attachment-limit`.
- Identifiers, terms and references are one set over all the files. A finding in an attachment names that file, by its
  path from the document, and its line there. The paths of its images are relative to it (§2.3) and are written in the
  output relative to the document.
- A reference between the main body and an attachment shows the title of the part it leads into (§13.3), or the `id` of an
  attachment without a title. In a document without a `title`, which is the Error `title-missing`, one into the main body
  shows the number alone, and `ref-ambiguous` then compares only places in the same part, as §13.3 says.
- In Word, the headings are paragraphs of the styles `Attachment Heading 1` to `Attachment Heading 5`.
- In HTML they start at `<h4>`, under the title's `<h3>`; the fourth level and those below it are all `<h6>`.
