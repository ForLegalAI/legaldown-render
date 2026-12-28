# Architecture

This page describes how the renderer is built. The decisions behind it are in
[decision records](decisions/). Read [Concepts](concepts.md) first for the vocabulary, and
[Styles and preferences](style-templates.md) for configuration.

---

## The pipeline

```
 source .lgd
      │  normalize_source(): strip BOM, unify line endings
      ▼
 ┌─────────────────────────┐
 │ 2. Assemble (answers)   │  only with an answers set: legaldown-validator's Template and Form
 └───────────┬─────────────┘  turn the template into its assembled document, which the rest renders
             ▼
 ┌─────────────────────────┐
 │ 1. Parse & validate     │  legaldown-validator: Document, ValidationResult (diagnostics;
 └───────────┬─────────────┘  its index: identifiers, markers, party/side/definition/attachment lookups)
             ▼
 ┌─────────────────────────┐
 │ 3. Build     build.py   │  source + validator → render tree (source inlines)
 └───────────┬─────────────┘
             ▼                style template (style/) ──┐
 ┌─────────────────────────┐                            │
 │ 4. Resolve   resolve/   │ ◄──────────────────────────┘  numbers, labels, anchors, display text,
 └───────────┬─────────────┘                               failure markers + the renderer's diagnostics
             ▼
 ┌─────────────────────────┐
 │ 5. Write     writers/   │  html │ text │ docx   (pdf later)
 └───────────┬─────────────┘
             ▼
 RenderResult(output, diagnostics, format, tree, style, binary)
```

Stage 2, **assembly** with an answers set (§T7), runs only when the job has answers, before
the document is parsed for rendering. A template rendered with answers is assembled first and the
assembled document rendered; without answers, it renders as its **template view** (§T8).
Assembly is the core package's (`legaldown.parse_template(source).form(answers).assemble()`),
exact to the byte as §T7.2 requires; the renderer only decides when to refuse:

- the template has Errors: §T7.2 defines assembly only for a template without them
- the answers do (`answer-invalid`, `answer-missing`)
- the template needs files the renderer does not read (include fragments, translations, and LegalDown
  attachment files without `RenderOptions.resolve`; §T8)

A refusal raises `RenderRefused` with the findings. Assembly Warnings, such as `answer-unknown`,
are reported with the rest. Blanks left unanswered stay, and render as blanks: the result is a
draft, which `--final` refuses.

`api.render()` runs the pipeline. Each stage returns frozen values. Only stage 4 reads the style's
semantic settings, and only stage 5 knows about file formats.

### 1. Parse and validate

`legaldown.parse` and `legaldown.validate` provide:

- the **metadata**: title, parties, attachments, questions, language
- the **section identifiers and numbers** exactly as the validator resolved them: explicit `{#id}`, or
  generated from the heading (§5.5), and the numbers of §13.1. These come from `result.index.sections`,
  so the renderer can never compute a different anchor or number than the one the validator checked
- **lookups** for definitions, parties, and attachments
- the **diagnostics** of the document, each with a stable rule id

A document that cannot be read at all, such as one whose frontmatter is not valid YAML,
raises `DocumentError`. Every other problem renders.

### 3. Build the render tree (`build.py`)

There is one parser: the validator's ([ADR 0007](decisions/0007-one-parser-validator-model.md)).
The builder walks the validator's `Document` and turns each block into render-tree blocks. It
never decides a structural or LegalDown question itself:

| Question | Answered by |
|---|---|
| Sections, headings, identifiers | `Document.sections`, `result.index.sections` |
| Blocks: paragraphs, lists and items, quotes, tables, code, rules | `Document` blocks. List items hold blocks (nested lists, code, quotes, tables), a quote's content is the validator's `quote_blocks()`, and a code block's is `code_content()` |
| Where a marker (`{#id when=…}`) is placed, and what it means | `result.index.placed_markers`: each marker's block, field, offset, identifier, and condition |
| Whether the document is a template | `result.index.is_template` |
| Whether a quote is a drafting note, and its content | The validator's `is_drafting_note()` and `drafting_note_blocks()` |
| Which list item a marker belongs to | `PlacedMarker.item`: the item's number among the list's items, in pre-order |
| Where a comment, raw HTML, a directive or a defined term is in a text (§11.4) | `legaldown.syntax.scan()` and `find_definition_anchors()` |
| A lifted definition, `{{ref:}}` or `{{term:}}` block's source | The validator's `render_block()` |
| The numbers an ordered list in a quote is written with (§8.4) | `legaldown.syntax.SourceFile` |
| The line of a heading, a top-level block or a list item (§16.9) | `Document.line_of()` |

These are all the validator's public API: the model and the result from `legaldown`, and, for
assembly, `parse_template` (`Template.form().assemble()`), `AssemblyError`, and the answers
reader `load_answers`, also from `legaldown`; the reading of source text from `legaldown.syntax`;
the language's constants and rules from `legaldown.grammar`; and what a reader of files is from `legaldown.files`.

Within one block's text, **markdown-it-py parses inline Markdown only**: emphasis, links, code
spans. What §11.4 reads before Markdown is protected first by **sentinels**. Every directive, every
`"Term" {{def:}}` span, every comment and every piece of raw HTML is replaced with a private-use token,
`\ue000<nonce>:<n>\x02\ue001`, so
Markdown cannot reinterpret it, such as an underscore in an identifier. The nonce is
random for each build, so no text in a document, whether written literally, as an entity, or
percent-encoded, can pass for a sentinel, and the control character keeps a directive out of a link's address, as the
space in its source does. A `{{def:}}` becomes a sentinel
that renders nothing, and so does a comment. Every sentinel is wrapped in a punctuation character (U+2E31, Unicode
category Po, which markdown-it's `isPunctChar` accepts) on both sides, as the `{{` and `}}` it
replaces are punctuation, so that CommonMark's emphasis flanking rules see the same neighbours as
in the source: `_text_{{ref: a}}` closes its emphasis.

A comment renders nothing (§8.6); where one stood between two spaces, one space stays. What the validator does not read as
a comment, such as one that text follows (`comment-malformed`), is text. Raw HTML is printed as it is written, as text (§8.7).
A list item whose blocks are all comments,
and a quote that holds only comments, are dropped (with a list left empty), after the whole list
is traversed so that the validator's item numbers stay aligned with the markers it placed. A heading
in a list item or a quote (`kind="heading"`) is not a section (§4) and shows as a bold line. A link reference definition is
an Error (`link-definition`, §8.7) and renders nothing; a text that names its label stays text.

The builder never works around the validator's model. Where the model loses or misreads
something, the output follows the model, and the gap is listed in `CONFORMANCE.md` and filed on
the validator. None is open. Guessing at lost structure was tried, and it traded each gap for new bugs.

### 4. Resolve (`resolve/`)

`Resolver.run()` works in three steps:

1. **Survey.** It lists the parts of the document (the body, then every attachment whose content is
   there), records where each definition is, and which identifiers a `{{ref:}}` leads to (a list that
   holds one is enumerated even where the style enumerates none, §13.2). Identifiers and definitions are one set over
   all the parts; where alternatives in different parts share a name, `Resolver._meant` picks the one that can be
   present together with the reference.
2. **Structure.** Section numbers are the validator's own (`result.index.sections`), so a
   rendered number always matches the validator's: **alternatives** share a number (§T8), and
   a skipped heading level counts as 1. The style only formats them, the n-th part of a number
   with the n-th level format. For paragraphs and list items, **alternatives** follow the
   validator's rule, applied the same way: an alternative directly follows its
   sibling among the units numbered together, has the same identifier and a valid condition, and its full presence (its
   own condition and every enclosing one) excludes that of every unit already holding the number (§T4, the
   validator's `exclusive()`). It then labels list items and top-level paragraphs, and allocates output anchors. Every
   anchor target is registered with its **designation**: "4.2", "4.2(b)(ii)", or "Termination (a)"
   under the `none` scheme, where the heading's text stands for the number.
3. **Inlines.** It replaces every source inline with a resolved one:

| Directive | Resolves to | Failure markers |
|---|---|---|
| `{{ref:}}` | `CrossRef(designation, anchor, target_unit, section_unit)` (§13.3), with the title of the file around it (`references.scoped`) when the target is in another one | `[BROKEN REF: id]`, also for a paragraph the style does not number (`ref-not-enumerated`); `[NOT PROCESSED: ref id]` |
| `{{term:}}` | `TermRef(label or the definition's rendered term text, def anchor)` (§7.3); the text is the definition's term resolved as at the definition, worked out on first use by `Resolver._term_text` | `[UNDEFINED: id]`, `[NOT PROCESSED: term id]` |
| `"Term" {{def:}}` | `DefinedTerm` between its quotation marks (`Text`, which the style may leave out), anchored at `def:<id>` (§7.2) | n/a |
| `{{date:}}` `{{money:}}` `{{duration:}}` | `Value`, formatted for the locale by Babel (ADR 0005): amounts and durations keep every written digit (a fraction beyond Python's 4300-digit limit takes its plural form from its first 30 digits), and a duration without a pattern in the locale falls back to another length, then the language alone, and is written as in the source where there is none, with `render-locale-fallback`. An amount in a currency that is not recognized is shown as written | `[INVALID DATE: …]`, `[INVALID AMOUNT: …]`, `[INVALID DURATION: …]` |
| `{{party:}}` | `Value(label or legal name)` (§3.6) | `[UNKNOWN PARTY: …]` |
| `{{text:}}` | `Value(the text)` | `[INVALID TEXT: …]` |
| `{{placeholder:}}` | `Blank`, with the question's prompt if the style asks for it | `[INVALID PLACEHOLDER: …]` |
| `{{attach:}}` | `Value(label or title)`, linked to the attachment (§6.4) | `[UNKNOWN ATTACHMENT: id]` |
| `{{choose:}}` | `Choice(all phrases)`, shown as `[a / b]` (§T8) | `[INVALID CHOICE: q]` |
| `{{include:}}` | Not processed (§17.2), with `content-not-rendered` | `[NOT PROCESSED: include path]` |
| unknown name, malformed directive | Never printed verbatim (§11.5) | `[UNKNOWN DIRECTIVE: name]`, `[INVALID DIRECTIVE: name]` |

A reference or a term that nothing declares is `[NOT PROCESSED: …]` instead of the marker of an Error where a file that is
not read may declare it (§17.2): the validator, which knows the same, does not report it then.

A `label` never hides a failure marker (§13.5). Frontmatter values are printed as they are written: Markdown and
directives in them are text (§3).

The resolver also builds the **title block** (the parties by side with their details, §3.6; the effective date and the
version only when the style asks for them, §3.7), the **attachments** (§13.8: a LegalDown file by its content, or a
marker where it is not read; any other as a slip sheet with its title and its file's name), and the **signature blocks**
(§2.2, one for each party that signs).

**Anchors.** Section, item, paragraph, and attachment anchors use their identifiers. Definition
anchors are `def:<id>`. Identifiers cannot contain `:`, so the two can never collide in HTML's
single id space (§5.6). When alternatives share an identifier, only the first keeps the anchor,
so ids stay unique; in an attachment that never appears together with the other holder of the name, the anchor is
`ld:<attachment>:<id>`. A definition's anchor is given out in one place, when its defined term is
resolved. Terms in titles or alt text get none. After everything is resolved, one pass drops the
link of any `{{term:}}` whose definition got no anchor, so term links always have a target.

Headings are numbered with their level clamped to 1–5, as the validator numbers them.

**The numbering structure in the tree.** The resolver is the only place the rules of §13 live, and
a writer that builds numbering of its own (DOCX does) must not work them out again. So the tree
carries the structure behind every number, in terms that name no output format:

| Where | Field | Holds |
|---|---|---|
| `RenderTree.version`, `RenderTree.effective_date` | `str` | The frontmatter's version and effective date as plain text, as the title block shows them when the style asks for it (a valid date formatted for the locale), **whether or not** it does: a running header or footer uses them (`{version}`, `{date}`). Empty when absent |
| `RenderTree.formats` | `NumberingFormats` | The formats the labels were made with, after the style is resolved: `scheme`; `headings`, one `LevelFormat` (counter, `label` and `ref` templates) per heading level (empty under `none`); `enumerated`, the formats lists take in turn (cycling); `qualified`, the format of first-level items numbered with their section's number, "5.1" (None when the style has none); `renumber`, the one format of ordered lists (None under `enumeration.ordered: enumerate`); `paragraphs` (None unless numbered); `reference`, `references.format` |
| `Section`, `ListItem`, `Paragraph` | `unit` | An id, unique in the document and equal on every render: `s<k>` for the k-th section, `u<k>` for the k-th item or top-level paragraph of a section in document order, the preamble first. Not the anchor. Every section, every item (in a quote too) and every top-level paragraph of a section has one, numbered or not, since an unnumbered one can still be the target of a reference; a paragraph inside an item, or in the preamble, is not a unit (None) |
| same | `number` | The unit's own counter value (the last part of "2.1" is 1; the item's position in its list; the paragraph's in its section). None when the unit is not numbered: any section under `none`, an item of a list that is not enumerated, a paragraph when the style does not number them |
| same | `parent_unit` | The unit its designation is built on. For a section, the nearest section above it with fewer number parts (a skipped heading level counts as 1 and is no unit: "1.2.1.1" under "1.2" has a gap of one level, which `level` shows); for a paragraph, its section; for an item of a list not nested in an item, the last numbered paragraph before the list in its section, else the section (always the section for a section-qualified item); for a nested item, the item. None before the first heading. To see where a list nests, follow `parent_unit`, never `depth` |
| same | `shares_number_with` | For a later alternative that shares its number (§T8, §T4), the unit of the **first**; None otherwise, and always None on an unnumbered unit. Every alternative has a unit of its own. Sections share by number, as the validator numbers them: the subsections of a later alternative section repeat the numbers of the earlier one's ("1.1" again), and each repeat shares the number of the first section that had it |
| `List` | `family` | `renumber` (ordered, counted 1., 2., … whatever the source says), `enumerated` (counted in the format of its level), `written` (an ordered list in a quote, whose labels are the source's and whose items have no `number`, §8.4) or `bullet` (no numbers; `enumerated` is False) |
| `List` | `depth`, `level`, `format`, `start` | The nesting depth; for an `enumerated` list its place in the sequence of formats (-1 for `qualified`), which also depends on the section (under `mixed` a list goes on where the heading of its section stops; a section with subsections has no section-qualified items, §13.2); the `LevelFormat` itself, so that nobody selects it again (None for `bullet` and `written`); and `start`, the number of the first item (`items[0].number`). Every list begins at 1, except that section-qualified items are numbered through the whole section, where a second list goes on from the first. A list has no id of its own: name it by `items[0].unit` |
| `Paragraph` | `format` | The format it is numbered in, None when it is not: in a section with subsections, whose numbers "5.1" would be, a section-qualified style numbers the paragraphs `(1)`, `(2)` (§13.2) |
| `CrossRef` | `target_unit`, `section_unit`, `before`, `after` | The unit the identifier is on, and the section that qualifies the designation (for a section target, itself). With alternatives sharing the identifier, `target_unit` is the first, as the anchor is. Under `none` both are set as usual and the section's `number` is None. `before` and `after` are what `references.scoped` puts around a reference into another file. A reference that does not resolve is a `FailureMarker`, and so is a `{{ref:}}` to an attachment id (§5.6); an attachment is reached with `{{attach:}}`, a `Value` whose `href` is `#` and the `AttachmentPart.anchor`. Both units are None for a copy that no longer links (`unlinked`, as in the table of contents) |

A designation is the parent's designation followed by the unit's `ref` template filled in
(`{n}` the unit's number in its counter style, `{section}` the designation of the section, which a
preamble item has none of; under `none` the heading text stands for the section's designation and a
space goes before the piece), and a label is the unit's `label` template filled in with the same and
`{path}`, the designation up to the unit. `tests/test_numbering_structure.py` writes every label,
designation and reference text again from these fields alone, for each built-in style and the
specification's corpus, so the structure is known to be enough.

**Designations under the `none` scheme (§13.3).** A section's designation is its heading as plain text with white space
collapsed, and an item's or paragraph's is its section's with its own piece after it ("Termination (a)"). A heading is plain
text (§4.1), so its designation is known when it is numbered, as under every other scheme. A reference shows at most the
first 1,000 characters of a heading, and of the title of another file, with `…` after them (`render-text-limit`).

**References that read alike.** Every numbered unit notes its designation (`Resolver._designate`), and a reference whose
designation another section, paragraph or item of the same part also has is the Warning `ref-ambiguous` (§13.3). One into
another file reads its title too, so it is compared with the parts that have the same title. Nothing is reported in a
template, or for what follows an include that is not read, whose numbers may be others.

### The DOCX planner (`resolve/docx_plan.py`)

The DOCX writer contains no numbering rules either (ADR 0003, [ADR 0008](decisions/0008-docx-word-native.md)).
Between the resolved tree and that writer sits a pure function, `plan_docx(tree, *, file=None, text_switch="documented", text_width=...) -> (DocxPlan,
diagnostics)`, which maps the numbering structure above to what Word needs: the abstractNums and nums, for every
section, list item and numbered paragraph the `(numId, ilvl)` its paragraph takes, the bookmark of every anchor, the
fields of every cross-reference, and the entries of the table of contents. It reads only `tree.formats` and the
units' `number`, `parent_unit` and `List.family`/`depth`/`format` (`numbering.formats_of(style)` builds `formats` for the
resolver and for the style check), and checks every placement against the number the resolver gave the unit by
simulating Word's counters (`resolve/docx_numbering.py`), so that what Word draws is what the resolver numbered, or a
diagnostic says why not. It is a planning step, not a stage of the pipeline: `render(format="docx")` calls it after
resolution, passes the plan to the writer, and adds its diagnostics (named with the document's file, each finding once,
ordered by line with the renderer's own) to the result's. The style check, `docx_style_errors(style)`, runs earlier still, in
`style/docx.py:docx_settings`, before rendering (ADR 0006).

**Word's list semantics**, stated once (the planner and its diagnostics rely on them):

- Counters belong to the abstractNum and are shared by every `w:num` of it. A num with a `startOverride` restarts
  the named level at the first use of that num, and the levels above keep their values: this is Word's own
  "Restart at 1". A level that nothing numbered before a deeper one is read by Word as 0 (the renderer counts a
  skipped heading level as 1, and so does LibreOffice).
- A paragraph restarts every deeper level. A paragraph with `numId 0` counts nothing and restarts nothing.
- A list nested in an item of the same kind goes on a deeper level of its parent's num, so it restarts by
  structure when a parent item is added. A list of another kind, and a list Word would continue
  where the resolver restarts (a second list in one item), have a num of their own: it restarts at 1 by a fixed setting
  (an item added above it in Word does not restart it).
- An ordered list in a quote is reproduced as written (§8.4): its numbers are text, in paragraphs with `numId 0`.
- A bullet counts nothing: one num serves every bullet list.
- Paragraph numbering that is not on the heading list has one num per section, and a section added in Word does not restart it by itself.
- Word has no way to give two paragraphs the same number on one level, except `numId 0` and a field: a paragraph with
  a counter always counts. A unit that must read the number of the one before it (an alternative, §T8) is a
  `numId 0` paragraph that starts with a `REF \n` field of that unit.
- `REF <bookmark> \n` returns the paragraph's level text with its counters, minus trailing periods.

**What is planned.** Heading numbering (one multilevel abstractNum linked to the heading styles, the label templates
turned into `lvlText`, the counters into `numFmt`), list families (enumerated, renumbered, bullets) with their nesting
and restarts, depth beyond Word's nine levels (further abstractNums of the family, up to 36 levels), and numbered paragraphs.
A level of a list shows only counters of its own list, which settles where the rest of the planner puts things:

- **Labels that need the section** (`{section}`, or the `{path}` of an item or paragraph in a section: the continental
  style's `5.1`, the default style's numbered paragraphs `1.1`). Only the heading list can show the counters of a
  section, so a unit whose label needs them goes on the heading abstractNum at the level after its section's
  (`%1.%2` after a level-1 section), where the level reads exactly as the label does (`candidate` equals the heading
  level). Only a section without subsections has such units (§13.2), so no sub-heading counts on the same level: the
  paragraphs and items of one with subsections have a format of their own.
  Such an item is no heading: it has no heading style, no outline level and no entry in the table of contents, and
  carries an indent of its own (`UnitPlan.ind`; a heading level's `w:ind` serves the heading). A list nested directly
  in an item that is on the heading list goes on the heading abstractNum's **reserved levels**, level `4 + d` for
  nesting depth `d` of 1 to 4, defined on first use with the label as the resolver writes it, every counter in it
  being a level of the heading list (`candidate`): a label that is only its own counter reads `%6)`, `%7)`; a `{path}`
  label reads `%1.%2(%6)` (the section's counter at heading level 0, the clause at level 1 where it is, the list's own
  at level 5), and the items between at their own reserved levels (`%1.%2(%6)(%7)`). The list is on the same num as its
  parent with no override: it restarts by structure under every new item and sibling lists go on counting, as in any
  other list, and the label and every reference to it are live. A level may be shared by units whose definitions are
  equal and is kept for the first that needs it otherwise (the level after the fifth heading level is kept for a level-5
  section's units when the document has one); a label that shows counters which are not the end of its own designation
  (`{section}.{n}` at depth 3 of the continental style, under a ref `.{n}`: the designation ends in `.1`, the number
  begins with the section's counter) does not take a reserved level, since no field could stand for it. What does not
  fit (an outline or mixed scheme, where the level after the section's reads otherwise; the `none` scheme, where the
  section's number is its text; a label whose reserved level another text has taken, depth past 4, items in a quote,
  ordered and bullet lists nested in such an item) keeps the family's own abstractNum, or the **detached** one when the
  enumerated level would have to show a counter of a unit that is not on it (below). A label that shows a section's
  number and has no place for it is written without it and reported (`render-docx-section-label`); the references
  still cover it.
- **Detached lists.** Where the enumerated level a nested list would take names a level that no unit of its chain holds
  (an enumerated item below an ordered item: its `{path}` label names the ordered item's counter, which is on another
  abstractNum; a path label whose reserved level is taken or past depth 4), Word
  would draw `0`, or the counter some other list counted last. The list goes on the **detached** abstractNum instead:
  the enumerated levels with each level's own counter alone (`{path}` shows its own `ref`), used for exactly that
  case, and for every list nested in one of its items (so those restart by structure). The label Word draws is shorter
  than the renderer's (`(A)` for `1(a)(1)(i)(A)`), `render-docx-section-label` names the units whose counters it
  leaves out and what Word draws, and a reference is still made of fields, each unit's own counter. A detached list
  restarts under a new parent at a fixed value, like any list nested in a list of another kind (`render-docx-static-restart`):
  a list made new in Word by copying an item of another goes on counting where the renderer would start again.
- **Lists nested past Word's nine levels.** Word has nine levels in a list. A list nested deeper goes on in the next
  abstractNum of its family (`enumerated+1` to `enumerated+3`, `renumber+1` to `renumber+3`, `bullet+1` to `bullet+3`: 36 levels in all), whose
  level `j` is the family's level of depth `9k + j` (format and label with its own counter alone, indent stepping a
  centimetre per level up to 60% of the page's text width, as for every nested list, `plan_docx(text_width=)`). Inside such an abstractNum the lists restart by structure; the list that
  begins one restarts at a fixed value (`restart-depth`, reported as information). Only a nesting past 36 levels
  uses the last level again (`clamped`, `render-docx-list-depth`).
- **Attachments** ([ADR 0009](decisions/0009-attachments-through-a-reader.md)). The headings in an attachment's content
  are on a heading abstractNum of the attachment's own, which begins at 1 (§13.8). They have the styles `AttachmentHeading1` to `5`,
  which are linked to no numbering, so every one is `explicit`.
- **Alternatives that share a number** (§T8). A unit that shares its number with the one before it and that Word
  would number differently (the live number would continue) is a `numId 0` paragraph with its own indent that starts
  with a `REF \n \h` field of the unit that holds the number now, then the label's text beyond what the field returns
  (the period) and a tab or space (`UnitPlan.alt`, `ind`); that unit gets a bookmark, a `{{ref:}}` to the shared
  identifier is a reference to the first alternative, and the table of contents shows the shared number for the later
  one. The units under a later alternative restart in a num of their own with a `startOverride` (the sections after a
  later alternative section until one of its level or above; a list nested in a later alternative item), because the
  alternative counts nothing and Word would go on counting from the holder's children. A later alternative whose live
  number is already right (the children of a later alternative section repeat the numbers of the first's) is numbered
  live. Designations below an alternative are made of the holder's counters. This is live for edits elsewhere but not
  for the first alternative: deleting it in Word breaks every later alternative and every reference to the shared
  identifier, and Enter at the start or end of a later alternative gives an unnumbered paragraph, so the render reports
  one information per document (`render-docx-alternative`) and a final document is made by rendering with the
  condition values.
- **Resynchronising.** A numbered unit that Word would number differently from the resolver for want of a place where it
  can count by structure (it goes on a counter that other units of the same abstractNum have used) is put on a num with
  a `startOverride` at its number, and the units after it go on counting on the original. This is a fixed value: a
  restarted sub-heading keeps it when clauses or headings are inserted before it, and the headings after it read
  higher if it is deleted; a restarted clause or paragraph does not follow what is inserted or deleted before it. Since a
  section's paragraphs, items and subsections have numbers of their own (§13.2), no document without Errors is known to
  need it: it is a safety net, reported as `render-docx-shared-counter`.

A list nested in an item that has an indent of its own (`UnitPlan.ind`) is indented one step in from it, on whatever
list it is. A label that shows a counter of a unit outside the unit's own chain (a list nested in another kind of
list) is written with the counters Word has there (the detached levels, above) and reported where it
differs from the renderer's. Nothing is left to be shown by Word differently without a diagnostic.

**Cross-references: the designation cover** (`resolve/docx_cover.py`, §13.3). The renderer's text of a
`{{ref:}}` is the designation of the target (`1.1.1`, `I.A.1.a(i)`, `1(b)(ii)`) inside `references.format`; the planner
writes the designation of every unit as a *token string* (a counter with the unit that holds it, literal text, or a
heading's text under the `none` scheme) in the same pass that numbers it, ported one to one from the resolver's `fill`
and `extend`. In Word every part of it that Word can compute must be a field, and nothing Word can compute may be
literal text, so the plan covers the designation by `REF <bookmark> \n \h` fields and the delimiters between them.
A field returns the full level text of the bookmarked paragraph with its counters, minus trailing periods (what the
simulator gives as `Step.word_ref`), and fits where its counters belong to the same units as the designation's: a
`{path}` label (`1.1.1`) is covered by one field on the target, a `{n}` label (`I.A.1`) by one field per level with
literal delimiters between (`I` `.` `A` `.` `1`), a nested item (`(b)(ii)`) by one field per level, an ordered
list in a section by `REF section` + `(` + `REF item` + `)`. Literal text may stand only for delimiters, never for a
counter. What is covered is the **whole text of the reference**, the designation inside the text of `references.format`
(with two `{designation}` the designation is there twice): a field may stand for the words of the format when the number
it returns holds the same words, so `Article {designation}` over a label `Article {n}` is one plain `REF` (`Article I`),
`§ {designation}` over `§ {n}` another, and no `\t` is needed. The cover with the fewest fields wins, then the fewest
using `\t`, then the fewest literal characters. `\t` (Word's switch that suppresses the words around a counter;
LibreOffice ignores it) is used where the number holds words the reference does not (`Article I` for a format `Art. `
gives `I`, `§ 3` gives `3`; Microsoft's own example is `Section 1.01`, which gives `1.01`), as far as the style's
`docx.reference_text_switch` says Word may be expected to do it: `documented` (the default) drops the words before the
first counter and after the last, keeps a delimiter between counters, and does not use the switch for a number with a
delimiter around its counters (`(a)`, `a)`, `1:`, `No. 1`) or words between counters, because what Word does with them is
not documented; `off` never uses it; `guess` also drops a period after the letters that lead a number (`No. 1`,
`Čl. 1`) and words between counters. What Word does is
on the manual Word checklist (`.github/PUBLISHING.md`). Each field's cached result is **Word's** value (the simulator's),
and `cached_lo` what LibreOffice shows. A unit that a field points at has a
bookmark (its anchor's, or a hidden one). The title of another file around a reference (`CrossRef.before`, `after`) is
text. Under the `none` scheme a heading is a field for the
bookmarked text (`REF bookmark \h`) and the item's pieces follow after a space; what the field returns is what the
heading's runs show (`_shown`), which can differ from the renderer's designation by white space, and then the
reference is reported. A `RefPlan` is made once per target, keyed by `CrossRef.target_unit`; `exact` says that the
cached results read as the renderer's text. **What stays text.** A reference is fixed text (`RefPlan.fixed`: it reads right when the file is opened and does not
follow edits, and `render-docx-reference` says so, one finding for the references that fail alike, naming the first and
how many more) only where Word cannot express it, and the finding says which of the classes it is, so that the style
can be changed if the lawyer wants the reference live: **delimiters** (the number Word draws has text or punctuation
around its counter that the reference does not have, such as a label `({n})` under a ref `{n}`, `{n}:` or `No. {n}`,
and `\t` is off or not documented to drop it; `docx.reference_text_switch: guess` takes a period after letters), and
**counters** (the number holds the counters of other units that the reference writes itself before it, such as a label
`{section}.{n}` under a ref `{n}`: a field returns the whole number or none of it; one finding for them all, since the
cure is the style's label). Besides, **the counter of a heading level the document skips** (`heading-skip`, §4.1: an
Error the renderer still numbers) is held by no unit and no field returns it, so that part of the reference, and only
that part, is literal text (`RefPlan.ghost`, `render-docx-reference` names it); the rest is fields. The cover treats a
`Ghost` counter, never a stale counter of another level, as literal, and the Word value assumed for the cached results
there is LibreOffice's reading of a skipped level (its start value); Word itself is expected to read it as one less
(the checklist). Nothing else that Word could compute is written as literal text; the built-in styles
have no fixed reference in a document without a skipped heading level, with lists nested up to 36 levels.

**Bookmarks** (`resolve/docx_bookmarks.py`). The planner names bookmarks and the writer gives them ids. Every anchor of
the tree has one, referenced or not: `ld_<anchor>` for a section, list item or paragraph, `lddef_<id>` for a
defined term, `ldatt_<id>` for an attachment, `_LdAttachments` for the attachments heading, with `-` and `:` written
as `_`. A name is used only if it is valid, at most 40 characters, nothing but dashes was changed, and it is unique
ignoring case (Word compares names so); otherwise, and for a unit a field needs that has no anchor, it is hidden:
`_Ld<k>`, counted in document order. The table of contents uses `_Toc<nine digits>` from 100000001. The writer wraps
the paragraph's title or first paragraph in `UnitPlan.bookmarks`, then `toc_bookmark`; a term reference and an
internal link point at `plan.anchors`. **A bookmark holds text only when a field returns that text** (`REF \h`, a
heading under the `none` scheme, or an attachment's title): every other bookmark is a point at the start of the paragraph
(`UnitPlan.collapsed`), because `REF \n` needs only the paragraph, and a field inside the bookmark it points at is
a self-reference that Word cannot show and LibreOffice expands without end. A heading and a title are plain text (§4.1, §3),
so neither can hold such a field.

**The table of contents.** `ContentsEntry.unit` (the section's unit; None for the attachments heading and an
attachment) keys each entry of `tree.contents` to its section. `plan.toc` lists the entries in order with
the number Word draws for the heading (`UnitPlan.label`, so a style's `Article I` is the number Word shows, not
a rendering of the renderer's), the separator the level has (`suff`: tab or space; none for an unnumbered entry), the
title, the condition label, the `_Toc` bookmark (also `UnitPlan.toc_bookmark`) and an empty cached page number. The
complex `TOC` field that uses them is written with the title block.

**Diagnostics** (all `render-docx-*`, with the line of the unit or of the reference, once per finding): `section-label`
(a label that shows the number of a unit Word cannot show in that list: the section's on a list that is not the heading
list's, or, for a list on the detached levels or past nine levels, the counters of the enclosing units, named, with what
Word draws), `list-depth` (a nesting past 36 levels), `letter-overflow` (Word repeats letters after 26, the renderer counts on: `aa`, `ab`), `roman-overflow`
(4000 and beyond), \1a unit that goes on a counter of its abstractNum that others have used, so that it is restarted at\nits number, a fixed value that will not follow edits before it: the safety net of \"Resynchronising\", above\2 (any
other difference: the first unit of a run that Word counts off by the same amount, with how many follow; it is the
catch-all of the planner and does not occur outside documents that skip a heading level), `reference` (a
cross-reference that is fixed text, because Word draws delimiters around a counter that the reference does not have
and `\t` is not allowed to drop them, or the number holds counters the reference writes itself; one that has the number
of a skipped heading level as text; or one that reads differently in Word for a reason that no diagnostic of a unit
already gives; references that fail alike are one finding), and, as information, `alternative` (alternatives share a number as fields of the first, which deleting in Word breaks), `static-restart` (a list that restarts at 1 by a
fixed setting: nested in a list of another kind, in an item whose number is on the heading list but which the list
cannot ride, in an alternative that shares a number, or the list that begins the next abstractNum past Word's nine
levels) `libreoffice-count` (items that Word numbers as the renderer does but LibreOffice reads higher, because a level of their list that nothing numbered before a deeper item is counted as 1 there and goes on from it; once per document) and `reference-word-only` (a cover relies on `\t`, which LibreOffice ignores, once per document). A
heading level that is skipped is the Error `heading-skip`; the plan only notes it on the unit.

### 5. Write (`writers/`)

> **A writer contains no LegalDown rules.** `tree.assert_resolved()` rejects a tree that still
> holds a source inline. The tree's node types and this check are public
> ([The render tree](render-tree.md)), so a host's own writer can work the same way.

| Writer | Notes |
|---|---|
| `TextWriter` | Plain text (§13.6). A soft line break inside a paragraph is a space, a hard break a new line, and lists are indented with their labels, one quote stays one quote, and tables keep escaped cells and alignment. It takes the style's `attachments.separator` (default `page-break`; `rule` and `page-break` both print `---` before the attachments heading and between attachments). It is the **test oracle** for resolution |
| `HtmlWriter` | A self-contained HTML5 page, or with `standalone=False` just the `<article>`. Semantic markup, with labels as real text rather than CSS counters, and a stylesheet generated from the style's presentation settings, including print rules. `stylesheet(style, standalone=False, scope=)` is the sheet for the `<article>` in a host page: every rule under `.ld-document` (or `:where(scope) .ld-document`), the page's rules (`body`, `:root`, `@page`) folded into the document's rule or left out. The rules are data (`_BASE_RULES`, `_PRINT_RULES`, `_CONTENTS_RULES`, selectors and declarations), so both sheets are written from one list and the embedded one never rewrites CSS text; every rule gains the same specificity, so the cascade is the standalone sheet's (`tests/test_embedded_stylesheet.py`), except for `html.extra_css`, appended unscoped, whose overrides must be written under `.ld-document` to apply there |
| `DocxWriter` | A `.docx` file, as bytes (`RenderResult.binary`; `output` is empty). OOXML written directly with `zipfile` and `xml.etree` ([ADR 0008](decisions/0008-docx-word-native.md)): the parts, the styles generated from the style template, settings, page setup, running headers and footers, properties, a deterministic ZIP, and one sanitiser for every text and attribute. **The body is laid out as a `DocxPlan` says** (`resolve/docx_plan.py`, the planner's data model): `numbering.xml` from its abstract numberings and nums; each section, list item and top-level paragraph gets `w:numPr`, `w:ind`, bookmarks and, for a later alternative that shares a number (§T8), `numId` 0 and its number as `REF` fields, as its `UnitPlan` says; a `{{ref:}}` is the literal text and `REF` fields (cached results as planned) of its `RefPlan`; a `{{term:}}` or an `{{attach:}}` is an internal hyperlink (or a `REF` for an attachment's title), a defined term a bookmark; every block (lists with their continuation blocks, quotes, drafting notes, code, tables with a repeated header row, rules) and inline (emphasis, strong, code, external links through relationships, breaks, images as alt text, blanks, choices, failure markers) has its Word form. The writer decides none of it (ADR 0003) and a field that points at a bookmark the document does not hold is a bug in the plan (`InternalError`). **Front and back matter** (`writers/docx/matter.py`, in the order the HTML shows them): the header rows and the parties as borderless tables; the contents label (style `ContentsHeading`: no outline level, so never an entry) and one complex `TOC \o "1-N" \h \z \u` field (N is `contents.depth`) whose cached result is `plan.toc` as `TOC1` to `TOC5` paragraphs (a hyperlink to the `_Toc` bookmark holding number, separator, title, condition label, a right tab with a dot leader at the text width and a `PAGEREF` field with an empty cached page), opened in the first entry and closed in a paragraph of its own; the attachments heading and each attachment's title are paragraphs of styles with an outline level (not a `\t` style list, whose separator depends on the locale), bookmarked by the plan's `ldatt_` name (so `{{attach:}}` resolves) and their `_Toc` name, with `attachments.separator` as a page break (the paragraph property `pageBreakBefore`, so no empty paragraph or blank page is left) or a rule above each attachment; the signature blocks as a borderless table, two parties to a row, rows that do not split and paragraphs that keep with the next, after an empty one-point paragraph with `pageBreakBefore` when `signatures.page_break_before` asks for a new page. Every bookmark is written through the same `Bookmarks` as the body, whose first, dry run tells the second which names exist. The numbering, bookmarks and cross-reference fields come from the plan `render` computes (the writer plans a tree itself when it is used directly and given none). The DOCX-only settings are converted and checked before rendering (`style/docx.py`) |
| PDF | Planned ([ADR 0004](decisions/0004-html-first.md)) |

## Package layout

```
src/legaldown_render/
├── __init__.py        public API, __version__, SPEC_VERSION, CAPABILITIES
├── api.py             render(), render_file(), RenderOptions, RenderResult
├── diagnostics.py     frontmatter key lines for diagnostics, and when a diagnostic repeats another
├── cli.py             the legaldown-render command
├── errors.py          RenderError, StyleError, OptionsError, DocumentError, RenderRefused, InternalError
├── tree.py            render tree nodes (source and resolved inlines, blocks, document)
├── annexes.py         the attachment files a caller's reader gives, in one namespace with the document (ADR 0009)
├── build.py           stage 3
├── resolve/
│   ├── resolver.py    stage 4
│   ├── numbering.py   counters, the §13.1 scheme presets, label templates, the formats a style gives
│   ├── docx_plan.py   the DOCX plan: Word numbering, bookmarks, cross-reference fields and contents for the resolved tree, and the style check DOCX runs before rendering
│   ├── docx_numbering.py  Word's counters, label templates as tokens, lvlText, the numbering simulator
│   ├── docx_cover.py  the cover of a designation by REF fields and delimiters
│   ├── docx_bookmarks.py  bookmark names
│   └── values.py      Babel formatting of dates, money, durations
├── style/
│   ├── model.py       the style dataclasses (every field has a default)
│   ├── loader.py      layering, extends, overrides, validation
│   ├── docx.py        the presentation settings in Word's units; the style errors only DOCX has
│   ├── labels.py      built-in labels per language (en, cs, de, fr, pl, sk)
│   └── builtin/       default.yaml, continental.yaml, outline.yaml
└── writers/
    ├── html.py, text.py
    └── docx/          the DOCX writer: ooxml.py (sanitiser, builders), package.py (parts, relationships, ZIP),
                       styles.py, settings.py, headers.py, properties.py, numbering.py (numbering.xml
                       from the plan), body.py (blocks, numbered paragraphs, tables), runs.py (inlines, fields,
                       hyperlinks), matter.py (title block, contents field, attachments, signature blocks)
```

## Dependencies

| Dependency | Why |
|---|---|
| `legaldown-validator>=0.7.0,<0.8` | The only LegalDown parser, the validation, and the assembler |
| `markdown-it-py` | Inline Markdown inside one block's text (ADR 0007) |
| `babel` | CLDR locale data (ADR 0005) |
| `pyyaml` | Style templates |

All of them are pure Python. The DOCX writer needs nothing more (it writes OOXML itself, ADR 0008); the PDF writer will bring its dependency in as an extra. `lxml` is a test dependency only (`dev` extra), for validating DOCX parts against the OOXML schemas.

The renderer uses only the validator's public API: `legaldown`, and the tooling modules
`legaldown.syntax`, `legaldown.grammar` and `legaldown.files` (roadmap item U3, done in validator 0.4.0). Before 1.0
a minor release of the validator may change that API, so the dependency is pinned to one minor
version, and the tests fail on any of its deprecation warnings, since the next minor release
removes what is deprecated. The validator raises every one of them as a
`legaldown.LegaldownDeprecationWarning`, the one category `filterwarnings` in `pyproject.toml`
turns into an error.

## Errors and diagnostics

- **Document problems** render as failure markers and are listed in `diagnostics`. `strict=True`
  raises `RenderRefused` instead, carrying the diagnostics.
- **Configuration problems** raise before rendering, with every problem named: an invalid style,
  setting, or locale raises `StyleError` (this includes a `{field}` that a text template does not
  accept or lacks, a `--set` value that is not valid YAML, and an `extends` cycle); an unknown output format, or a document that is not inside the configured document root, raises `OptionsError`. Both are
  `RenderError`s (and `ValueError`s, as they always were). Every renderer error pickles, so it
  survives `multiprocessing`.
- **Internal inconsistencies** raise `InternalError`, and the CLI exits with 70.

Diagnostics reuse `legaldown.Diagnostic`. The renderer adds the specification's rules only it can evaluate:
`ref-not-enumerated` (an Error: a reference to a paragraph the style does not number), `ref-ambiguous` and
`content-not-rendered` (Warnings), and `path-not-relative` and `path-outside-root` (Errors for a file reference that is
not relative, or that leaves the document root, §2.3; the validator reports `path-not-relative`, and the renderer only what
it does not name, see `CONFORMANCE.md`). Its own rules are prefixed `render-`:

| Rule | Level | Meaning |
|---|---|---|
| `render-locale-fallback` | Info or Warning | There is no locale for the document's language, so values are written as in the source; the configured one is of another language and not used; or a duration unit has no CLDR pattern in the locale |
| `render-parties-omitted`, `render-signatures-omitted` | Warning | The style leaves out the parties or the signature blocks of a document that has them |
| `render-term-limit` | Warning | Defined terms refer to each other too deeply or too often: past 32 nested terms, 200,000 inline nodes resolved inside repeat computations of a term text (only cycles cause them), or 60 inline levels nested inside an open term, a `{{term:}}` shows its id. One block's own nesting, up to the builder's 100 levels, never counts |
| `render-term-too-long` | Warning | A defined term's text, with its references resolved, is longer than 1,000 characters: `{{term:}}` then shows the definition id |
| `render-text-limit` | Warning | A heading (under `none`) or a file's title is longer than 1,000 characters, of which a reference shows the first |
| `render-attachment-limit` | Error | An attachment's file is past the limits on their text together, or nests too deeply, and is not rendered |
| `render-docx-*` | Warning or Info | What Word draws differently from the other formats: see "The DOCX planner" |

The validator's
diagnostics carry their line (§16.9), and so do the renderer's own, and the CLI prints it as
`file:line:`.

**Lines.** The builder asks `Document.line_of` for the line of every section heading, top-level
block and list item (an item's pre-order number, which the builder already tracks for markers) and
stores it as `line` on `Section`, `Paragraph`, `ListItem`, `Table`, `Quote`, `DraftingNote` and
`CodeBlock` (not part of equality, so trees compare as before). A block inside a quote has the
quote's line; one inside a list item, the item's. The resolver tracks the line of what it is
resolving (`Resolver.line`, set with `_at`) and every renderer diagnostic carries it, so the
granularity is the block's (or the item's, or the heading's): a `{{ref:}}` or `{{term:}}` paragraph
is lifted by the validator and written back, so the renderer cannot place a directive within a
block without the validator's internal `Locator`, which would be a second bridge to its internals
(ADR 0007); it waits for
[validator#93](https://github.com/ForLegalAI/legaldown-validator/issues/93). A finding about
frontmatter is at its key (`diagnostics.key_line`, which wraps the public `source_map.key` and
returns None without a source map; one helper for every frontmatter reference). A term's text is
worked out at the term's definition (`Resolver.definitions`, recorded by `_survey`) whichever
reference asks first. `Diagnostic.file` is `RenderOptions.filename`, which `render_file` and the CLI
set to the file name as the validator does (`Document.filename`, without the directory; `render` drops one given, `/` or `\`).

**Repeats.** `Resolver._warn` and `Resolver._reference` add a diagnostic through `diagnostics.record`,
which keeps one finding (rule, level, message) once, at the lowest line it was seen at: the
resolver works out the body before the title block, so a later sighting at a lower line moves the
reported one. `api.render` lists the renderer's diagnostics in the order of their lines (`diagnostics.by_line`,
none last) after the validator's, and leaves out those the validator's or the assembly's name already
(`diagnostics.repeats`). The renderer's `path-not-relative` and `path-outside-root` are left
out when the validator reported the same path at the same line, or at none (`diagnostics.covered_by`).

## Security

- Raw HTML in the source is printed as text, never as markup (§8.7).
- Every text node and attribute is escaped.
- DOCX: every text, attribute, field instruction, bookmark name, relationship and property value goes
  through one sanitiser (`writers/docx/ooxml._t`, applied inside the element builders, so a caller
  cannot forget it). It drops what XML cannot carry (C0 controls but TAB, LF and CR, DEL, C1,
  U+FFFE/U+FFFF, lone surrogates): `xml.etree` alone writes `\x01` raw and a lone surrogate as a
  character reference, and Word then reports the file as unreadable. TAB and line breaks in a text
  become `w:tab` and `w:br`, never kept in `w:t`. A hyperlink relationship's Target is percent-encoded
  to a valid URI, or the link stays text. The part contents are fuzzed for well-formedness in
  `tests/test_docx_escaping.py`. The untrusted mode and the style caps apply to DOCX unchanged.
- A link is a hyperlink (§8.7) only if its address begins with one of `urls.LINK_SCHEMES`: `http`, `https`, `mailto`,
  `tel`. It is the specification's list, and an allow-list, because a renderer reads documents it did not write
  (principle 6 in concepts.md): protocol handlers (`ms-msdt:`, `vscode:`, ...), `javascript:`, `file:`, `data:`, a
  relative address and `//host` are not links. The scheme is read as
  a browser reads the URL (tabs, newlines, controls, and case are ignored). One predicate,
  `urls.is_link_target`, serves every writer. A link that is not made renders as
  its text alone, and the validator reports it (`link-address-invalid`). The builder turns off markdown-it-py's own
  `validateLink` (which would leave such links as literal Markdown) and keeps them as nodes, so that the resolver can report
  §2.3 paths and the allow-list is the one gate for every link. A link with no text shows its URL as written (percent-encoding
  undone; the `href` stays encoded); the text writer leaves out ` <url>` when the URL, less a
  `mailto:` or `tel:` prefix, is the text.
- What the CLI prints on stderr never carries a raw control character from the document or the command
  line: every error line and every argparse error goes through `cli._safe` (`urls.printable` per line), so
  an input, answers, output or style name, a locale or a `--set` key echoed in one is escaped, and `cli._report`
  passes the file name and every diagnostic message (the renderer's and the validator's, which quote
  ids, paths and terms as written) through `urls.printable`, which writes every C0/C1 control, DEL,
  Unicode format character (bidi controls, zero-width), and U+2028/9 as `\xNN` or `\uNNNN`, so a
  crafted document cannot move the cursor, set a terminal title, or forge a line. The messages the
  API returns are not all escaped: only a path or URL quoted by the renderer's own rules
  (`path-not-relative`, `content-not-rendered`) is, at its source; a caller that shows other
  messages must do the same.
- Every file reference (§2.3) must be relative with no URI scheme, and within the document root
  when one is configured, so a remote resource is never fetched or embedded and no path leads
  outside the tree the document belongs to. The references are `{{include:}}` paths,
  `attachments[].file`, `amends.file`, `translations` values, and image paths. Resolution, not a
  writer, enforces it (`Resolver._reference`, one place for every kind, over
  `urls.file_reference_problem`): an image whose path has a scheme (`https:`, `file:`, `data:`, a
  Windows drive such as `C:\x`), starts with `/` or has a backslash, or leaves the root, is replaced by
  its alt text, or by `[NOT PROCESSED: image path]` where it has none; an include marker and an attachment's marker name
  the path as text, and a slip sheet only the name of the file. Each is reported as the Error
  `path-not-relative` or `path-outside-root`, which `--strict` refuses. The checks are lexical,
  as §2.3 says: no `resolve()`, no symbolic link followed, no file read or tested for existence.
  The root is `RenderOptions.document_root` (`--root DIR`); with none, `../` is allowed, §2.3
  defining no default root (a service rendering documents it does not control SHOULD set one). A
  path's base is the document's directory relative to the root (`api._document_base`: the lexical
  `relpath` of the directory of `document_path` to the root, `/`-separated; the document at the
  root when it has no path, as text given to `render()` and standard input are); a document
  outside the root, or on another Windows drive, is an `OptionsError`, since the boundary would
  mean nothing. A backslash anywhere makes a path `not-relative` (it works on one operating system only), `..` with trailing dots and spaces is `..` and `.` with trailing spaces is `.`, a control character (NUL included) makes the path `not-relative`, and percent-encoding is
  decoded once, only for what is used as a URL (an image's `src`): `%2e%2e` is `..` there, and a directory name in a frontmatter or include path. The
  writers' image check is a second line. Markdown links are not file references (§8.7): they stay
  governed by the allow-list above, since the renderer reads nothing at their targets.
- The only files read are the document, the style template, and the answers
  file the CLI reads with `--answers` (the Python API takes answers as a mapping). The content of
  LegalDown attachments comes from the caller's function (`RenderOptions.resolve`), which is asked only for
  the files the document declares within its own directory ([ADR 0009](decisions/0009-attachments-through-a-reader.md));
  the CLI passes one with `--attachments`. Includes are never opened.
- **A style template is trusted input, unless it is loaded untrusted.** By default a template, a
  `--set` value and an `extends` path are the operator's, and the loader still keeps a value from
  breaking out of the stylesheet:
  - A value placed into the stylesheet (fonts, sizes, colours, margins, `page.size`,
    `html.max_width`) is refused with a `StyleError` naming the setting when it contains `/*`, `*/`,
    `</`, a backslash, a control character or a line break (`style/model.py:css_problem`, called
    from `style/loader.py:_convert` for every field declared with `css_field`). It is rejected,
    never stripped: removing one token can form another (`/` + `/**/` + `*` is `/*`). Anything else
    is the operator's, so `calc()` and `var()` load. A value is not validated as CSS, though, so
    `12pt (` is emitted as written and leaves the rest of the stylesheet unparsable. Embedded in a
    host page, the sheet belongs in a `<style>` element of its own for that reason (README).
  - `html.extra_css` is raw CSS, appended as written (in the embedded sheet too, unscoped), but it may not contain `</style` in any case;
    `stylesheet()` also writes any `</` in it as `<\/` (the same inside a CSS string), for a `Style`
    built by hand.
  - `values.date` is a CLDR pattern handed to Babel, which raises on one it does not know, at every
    date in a document. The loader formats fixed dates with it (`_value_problems`), so a bad pattern is
    a `StyleError` naming the setting.
  - NUL and lone surrogates are refused in every value written into the stylesheet (`html.extra_css`
    too): no output encoding can write them.
  - `writers/html.py:_css` is the last line, for `writers.html.stylesheet()` given a `Style` built
    by hand, which the loader never saw: it strips `;{}<>\@`, control characters and line breaks,
    and removes comment delimiters until none is left. A lone `/` stays, since `calc(100% / 3)`
    needs it.
  - The `scope` of the embedded stylesheet (`stylesheet(style, standalone=False, scope=)`) is the host's
    own argument, placed into every selector. It is validated against an allowlist, not cleaned
    (`writers/html.py:check_scope`): type, class and id selectors joined by a space or ` > `, so it
    cannot hold a bracket, a quote, a comma or a brace that would change the rest of the sheet. Anything
    else is an `OptionsError`.
  - `extends` names any path the process can read, absolute or with `../`; only cycles are
    rejected. A style file is read with `yaml.safe_load`, as UTF-8.
- **Untrusted mode** (`load_style(..., trusted=False)`, `RenderOptions.untrusted`, `--untrusted`)
  is for a service that renders what its users send. The style is a built-in name, a `Style`, a
  mapping, or YAML text (a string with a line break), never a file path: nothing is read from disk
  but the package's own styles. `extends` may name only a built-in style. Each setting that reaches
  the stylesheet must match a strict grammar declared next to the field (`style/model.py:CSS_KINDS`:
  length, line-height, colour, font-weight, font-family, page size, margin, max-width), enforced in
  `_convert` for a mapping and, through `style_to_dict`, for a `Style` object and for settings
  objects given as overrides. The grammars allow no function, no variable and no `!important`, so
  `calc(1em + 2px)` and `var(--x)` are refused. `html.extra_css` must be empty. `placeholders.blank` and the
  condition labels (`labels.condition` and the four of one shape) use each field at most once
  (`style/loader.py:_repeated_document_text`), so a short template cannot multiply a long prompt or choice label.
  YAML text is at most
  64 KiB (UTF-8 bytes), may not use aliases (the "billion laughs" shape), and a number in it is at most
  32 characters (`_StyleLoader` reads `!!int`, `!!float`, `!!bool` and timestamps through guarded
  constructors, so a text PyYAML cannot convert is a `StyleError`, not its `ValueError`). Every
  free-text setting is at most 200 characters (a label or format is repeated wherever the output shows
  it, so an unbounded one multiplies the document's size) and `values.date` is one of the four names.
  A message lists 20 problems at most and "and N more"; an exception the loader did not foresee is
  reported as "the style could not be read", never with its own message. Every style, trusted or
  not, may nest 32 levels at most, in YAML text (refused by the scanner, `style/loader.py:_StyleLoader`,
  before anything is built, as PyYAML's cost is quadratic in the depth) and in a mapping. A message
  names the setting and the problem, and never quotes the style, a key, a template field or a path (a
  YAML error gives the line and column only), so it can be shown to the user who sent it.
  `--untrusted --print-style` loads the style this way and needs no root. `RenderOptions.untrusted`
  also requires a `document_root` (§2.3: a renderer for documents it does not control SHOULD set one): without it `render` raises an
  `OptionsError`, and the command exits 2. The option and the flag are one switch for both checks.
  Defaults are unchanged: trusted, no root required. A service should still choose the style
  itself. Document source has no power over the stylesheet either way: it is never emitted as HTML
  or CSS (§8.7).

## Testing

Each module is named for its topic. Shared helpers (the minimal document header, the `text` and
`html` renderers, and running the command as a program) are in `tests/conftest.py`; those for the DOCX tests
(reading a package, validating it, running LibreOffice) are in `tests/docx_support.py` and `tests/lo/`; the text of a LibreOffice document is read from its model (`tests/lo/uno_text.py`: a line a paragraph, the list label before a numbered one, a table's cells in order), not from its text export, whose table layout differs between versions.

Markers: `conformance` (the specification's documents), `ooxml_schema` (DOCX parts against the schemas), `libreoffice`
(DOCX opened in LibreOffice; skipped without `soffice` and `python3-uno`, a failure when `LEGALDOWN_REQUIRE_DOCX_TOOLS`
is set, as in the CI job that installs them) and `acceptance`: the DOCX acceptance corpus, whose run takes about a
minute of LibreOffice time and is left out of a plain `pytest` (it runs with `-m`, with `LEGALDOWN_ACCEPTANCE=1`, or when
its file is named). `pytest -n auto` (pytest-xdist, in the `dev` extra) runs the whole suite in a third of the serial time.

| Suite | What it checks |
|---|---|
| `tests/test_golden.py` | The test documents under each built-in style, compared byte for byte with `tests/golden/`. Regenerate with `pytest --update-golden` and review the diff |
| `tests/test_render.py` | Numbering schemes, designations, fallbacks, every failure marker, template view, labels by language, HTML safety, unique anchors, determinism, strict mode, locales; the renderer's reading of the validator's structure (lists, quotes, comments, markers) |
| `tests/test_values.py` | Money, dates and durations in a locale: exact digits, plural of the value shown, currency display, CLDR fallback to English |
| `tests/test_numbering.py` | Counter formats, label templates and the preamble's `{section}` |
| `tests/test_numbering_structure.py` | The numbering structure in the tree (`formats`, unit ids, numbers, parents, alternatives, list families, cross-reference units): headings in each scheme and with skipped levels, nested lists, section-qualified items, numbered paragraphs, alternatives, the `none` scheme and its second pass; and that every label, designation and reference can be written again from the structure alone, over the tests' and the specification's documents |
| `tests/test_docx_plan.py` | The DOCX plan: abstractNums per style and scheme, heading levels, top-level, nested, sibling, cross-family, quoted lists, lists past Word's nine levels (the next abstractNums, the cap at 36 levels), numbered paragraphs, labels that need the section and where they go (the heading list's levels, the reserved levels of lists nested in them with the path in their text, the detached levels and their reports, the fallback), alternatives that share a number (of sections, items and paragraphs, in twos and threes, with children), resynchronised units, letter and Roman overflow, diagnostics (lines, file, order, repeats, the catch-all that groups runs of units counted off), style errors (also through `docx_settings`), determinism; and, unit by unit, that Word's simulated count and label are the resolver's unless the unit's own counter reads differently in Word or the plan notes why, over the tests' and the specification's documents under each style and list setting, and over random documents and alternatives (each variant plans its own sample, and every unit is referred to by some document). Also the cross-references: the worked table of covers for each style (default, outline, mixed, continental, `none`, `Article {n}`, `§ {n}`, `Čl. {n}`, `Section {path}`: a field standing for the words of `references.format`), the cover algorithm on its own (the literal counter of a skipped heading level, what `\t` is taken to do under each `docx.reference_text_switch`), references to other sections and to unnumbered units, `references.format`, every reason a reference stays fixed text (delimiters, counters of other units, a skipped heading level) and what the message tells the style, bookmark names (prefixes, length, collisions, hidden names, determinism), the table of contents, the components of the headings' graph of title references (and that a chain of thousands of headings is planned in linear time), the render's diagnostics, and the property that every cached reference reads as the renderer's text or a diagnostic says why not, over the same documents and random documents with an anchor on every unit; and that over every variant a reference is fixed text only in a document that skips a heading level, and, over label forms the built-in styles do not have, only for the two reasons the style can change |
| `tests/test_docx_simulator.py` | Word's counters, label templates as tokens (equal to filling the template as text), `lvlText`, and the simulator: restarts, start overrides, shared counters, skipped levels, `peek`/`current` |
| `tests/test_build.py` | Building the tree: comment-only items and quotes, emphasis next to a directive, spacing where an inline comment was dropped |
| `tests/test_terms.py` | What `{{term:}}` shows, references inside terms, terms that name themselves or each other, the cap on a term text |
| `tests/test_none_designations.py` | Designations under the `none` scheme: items and paragraphs under a heading, references that read alike, long headings, invariants on random documents |
| `tests/test_terms_budget.py` | Reuse of worked-out term texts, the work budget and depth limit for terms that name each other. Bounds the work by counting resolved directives, never by timing |
| `tests/test_diagnostic_lines.py` | The line and file of every renderer diagnostic: in each kind of block (paragraph, list item, nested item, table, quote, heading, preamble) and at frontmatter keys, the repeats left out, the tree nodes' lines, and `file:line:` on the command line |
| `tests/test_links.py` | Which images are shown and which links are links: non-relative image paths, the link scheme allow-list, empty URLs and empty link text, and how a refusal is reported |
| `tests/test_file_references.py` | File references (§2.3): the lexical check (relative, `../`, scheme, drive, backslash, encoding), each kind of reference with and without a root and from a subdirectory, what is shown instead, the options and `--root`, strict, and the lines |
| `tests/test_annexes.py` | LegalDown attachment content: what is asked for and refused, findings by file, identifiers against the validator's, numbering that starts again in each, references across files, paths, assembly, the contents, and Word's numbering against the renderer's (simulator, schemas, LibreOffice) |
| `tests/test_text_writer.py` | The plain-text layout: attachment separators, tables, quotes, list items and indent, blanked labels |
| `tests/test_html.py` | The HTML writer's print stylesheet for attachments |
| `tests/test_elements.py` | `elements.*` and `signatures.page_break_before`: the HTML rules (only for what is set, scoped in the embedded sheet), the Word styles and which paragraphs take them (a list in a quote keeps the quote's style, the header rows keep theirs), the quote indent inside a quote, `em`/`rem`, DOCX-only errors, untrusted grammars, the schemas, and LibreOffice's page count |
| `tests/test_template_view_wording.py` | Blanks labelled by `{id}`, `{name}`, `{prompt}`, and the labels of each shape of condition: defaults unchanged, precedence over `labels.condition`, `extends`, other languages, one-pass filling, validation, untrusted styles, HTML and DOCX |
| `tests/test_embedded_stylesheet.py` | The embedded stylesheet (`standalone=False`): every rule under the root, no page rules, the standalone cascade, `scope` and its allowlist, `extra_css`, heading keys of a `Style` built by hand, and golden CSS of every built-in style in both modes (`tests/golden/stylesheet.*.css`) |
| `tests/test_labels.py` | The built-in labels of parties, per language |
| `tests/test_style.py` | Built-in styles, `extends`, dotted overrides, problem reporting, dumping a style, typing of command-line values |
| `tests/test_style_validation.py` | Template field validation, `extends` cycles, self-contained dumps, `version` and `extends` not overridable, YAML errors in `--set`, the empty-blank fallback |
| `tests/test_cli.py` | The command's options, exit codes and diagnostics |
| `tests/test_cli_io.py` | Encodings of the streams, input that is not UTF-8, unwritable output, LF line endings, the extension rule of `-o` |
| `tests/test_errors.py` | The exception hierarchy and pickling of errors |
| `tests/test_escaping.py` | Control characters from a document or the command line never reach a diagnostic or standard error unescaped |
| `tests/test_docx_style.py` | `page.header`, `page.footer` and `docx.*` (`update_fields_on_open`, `reference_text_switch`): validation, and how CSS lengths, colours and fonts become Word's units, with the StyleErrors only DOCX has |
| `tests/test_docx_package.py` | The OOXML package: parts, relationships, content types, settings order, styles, page setup, headers and footers, properties, the body of a planned document, determinism, the sanitiser and builders, the API and command line |
| `tests/test_docx_body.py` | The DOCX body from hand-made plans: numbering definitions, `w:numPr`/`w:ind`/alternatives, bookmarks and `REF` fields with cached results, hyperlinks, every inline and block, escaping, schema validity (marker `ooxml_schema`) and a LibreOffice round trip of headings, nested lists and references whose cached values are wrong on purpose (marker `libreoffice`) |
| `tests/test_docx_escaping.py` | Well-formedness of every part for any text, with a seeded fuzz and the characters XML cannot carry |
| `tests/test_docx_special.py` | What the planner's hard cases become in the file: the heading list's levels that hold items, the reserved levels of lists nested in them, the detached and the next-nine-levels abstractNums, and later alternatives as `numId 0`, `w:ind` and `REF` fields; and that documents with them validate against the schemas (marker `ooxml_schema`) |
| `tests/test_docx_validation.py` | Every part of every generated document against the ISO/IEC 29500-4 schemas (marker `ooxml_schema`; needs lxml and `python tests/schemas/fetch.py`) |
| `tests/test_docx_roundtrip.py` | LibreOffice as the oracle of the numbering and the cross-references, in one LibreOffice session: every document of the corpus (the tests', the specification's, stress documents with cycles and unanchored ancestors) under the default, outline, continental, mixed and `none` schemes, with every cached field result made wrong (`XXX`), every numbered paragraph marked and a line per reference added; the number LibreOffice draws, every reference it computes and every body paragraph's text equal what the file cached and the renderer wrote, modulo the gaps the plan reports (`\t` ignored, letters past 26, labels the heading list cannot show); alternatives are checked against the renderer (their `numId 0` number is the holder's, as fields), and so are the continental items on the heading list and the lists on its reserved levels; the table of contents is built by LibreOffice from a `TOC` field the test adds and must list the headings with the numbers the plan gives and none of the items; and edit-then-update (`tests/lo/uno_edit.py`, which inserts and deletes paragraphs, and can put an inserted paragraph on another item's list as pasting a copy does): path labels on the reserved levels, in a detached list (and the documented continuation of a list copied under a new parent) and past nine levels, a heading inserted before a document that skips a level, items, headings, a clause and a nested item inserted before the targets as a lawyer does, fields updated, every reference and the numbers equal the renderer's for the edited source (the new nested item under the continental style reads `a)`), and, for a sub-heading restarted by a fixed value, the plan's warning and what an edit before it keeps right (marker `libreoffice`) |
| `tests/test_docx_acceptance.py` | The measurable claims of ADR 0008 over the whole corpus (the tests' documents, the specification's examples and valid fixtures, the stress documents) under the default, outline and continental styles, with the contents on. **Equivalence:** LibreOffice's text, with fields and indexes updated, equals the plain-text writer's, line by line, modulo the differences the formats have by nature (one documented function: borders for rules and signing lines, table cells, quote and link markup, where a condition label stands, `label: value` rows, the contents' page numbers, which are checked to be positive, never decreasing and within the page count) and modulo the gaps the plan reports; the documents that differ are exactly the stress documents that ask for what Word draws differently. **Live after edits:** in one LibreOffice session, a heading, an item, a nested item, a numbered paragraph (continental) are inserted and a clause deleted in up to ten documents under each style, and the result equals the plain-text writer's for the source with the same edits (a difference is allowed only where the render reports a fixed number). **Validity and determinism:** every part validates and two renders are the same bytes. Negative controls show the comparison fails on a wrong number, a missing line, pages out of order |
| `tests/test_docx_matter.py` | The front and back matter: the XML of the title block, the `TOC` field and its cached entries, the attachments and the signature blocks; documents with every part (hostile text too) against the schemas; LibreOffice listing exactly the contents' entries after an update, resolving `{{attach:}}`, paging the attachments as configured, taking a heading inserted in the editor into the contents, and reading in the text writer's order |
| `tests/test_docx_lo_text.py` | The reader of a LibreOffice document's text (`tests/lo/uno_text.py`) over stand-ins: one line a paragraph, the list label before a numbered paragraph, a table's cells by row then column, soft breaks as lines |
| `tests/test_docx_libreoffice.py` | The documents opened in LibreOffice through UNO (`tests/lo/uno_export.py`), fields updated: the words in order, header, footer, and the page count and the page numbers compared with each other and with page breaks, not with the page count of a font (marker `libreoffice`; skipped without `soffice` and `python3-uno`) |
| `tests/test_docx_wordcheck.py`, `tests/word_check.py` | The generator of the document for the manual Word checks of what the planner assumes (`python tests/word_check.py OUT.docx`; `.github/PUBLISHING.md` items 8 and 9): one row for each label form the plan relies on (`\t` on `Article %1`, `§ %1`, `Section %1.%2`, `Čl. %1`, `No. %1`, `(%1)`, `%1)`, `%1:`), the heading list's reserved level `%1.%2(%6)` with levels 3 to 5 unused, and a skipped heading level, each with the planner's assumption beside it taken from the planner's own code; that the package is valid (marker `ooxml_schema`) and LibreOffice computes the plain fields as the planner caches them (marker `libreoffice`); and that the Python snippet in the checklist still runs and makes every file the checklist names, including the document of the level nothing numbered |
| `tests/conformance/` | Every example and fixture in the specification repository renders, every internal link has a target, and each invalid fixture renders its rule's failure marker. Needs `$LEGALDOWN_SPEC_DIR` or a sibling `../LegalDown` checkout |
