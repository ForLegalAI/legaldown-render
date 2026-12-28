# 0009. LegalDown attachments: read through the caller's function, resolved with the document

- Status: Accepted. Adds the first part of the Full level (§17.4) to a Rendering-level renderer
- Date: 2026-12-22

## Context

A contract's schedules are LegalDown files of their own (§12.4). Up to 0.9 each was a placeholder with
its title, so a contract could not be printed or sent as one document. Four questions had to be
answered:

- **Who reads the files.** The renderer has read nothing but the document since 0.1, which is what
  makes it safe to run on documents of others.
- **What is one document.** Identifiers are unique over the document and its attachments (§12.4), and
  an automatic one yields to any other, in any file (§5.5). The validator checks this over the files
  together, but its index lists the sections of the document alone.
- **Numbers.** The specification leaves it to the style whether an attachment's sections start again at 1
  or go on from the body (§13.8), and says that a reference across the boundary names the attachment
  (§13.3).
- **Word.** Its table of contents lists the styles `heading 1` to `heading N` by their number, so an
  attachment's headings in those styles would be listed among the articles.

## Decision

1. **The caller reads.** `RenderOptions.resolve` is a function from a path to a text, the validator's own
   `LoadFile`. The renderer opens no file; without the function its output is what it was. The CLI
   passes `legaldown.file_loader` for the document's directory, and only with `--attachments`.
2. **It is asked for declared LegalDown attachments only, each once.** The validator and the assembler
   would also ask for includes and the amended document. The renderer does not process those (§17.5), so
   a reference that is valid only with them must stay broken in the findings as in the output.
   What the validator takes for an attachment file decides: a file outside the document's
   directory (`../x.lgd`) is not one, and stays a placeholder.
3. **A file that was asked for is shown or says why not.** One that does not exist, is not an
   attachment file (frontmatter, a level 1 heading), cannot be parsed, nests too deeply, or would take
   their text past a limit (a file counts once for each declaration, and the validator is not given it
   either) shows `[NOT PROCESSED: attachment path]` with an Error, so that `strict` refuses it, also under
   `attachments.render: omit`, which is about files that are not LegalDown.
4. **Identifiers come from a combined document** of the headings of all the files, and each file's markers and
   numbers from that file validated alone, with the validator's public API and for nothing else (`annexes.py`).
   The combined document holds no text: one that was not parsed is written out to be validated, in time that
   grows with the square of a long paragraph. Findings come from the one
   validation of the document, which names each one's file and line. The rules for identifiers
   are not written a second time. A test compares the result with what the validator reports about the
   same files.
5. **Each file is a part with numbers of its own** in the one resolver. `attachments.numbering` says
   whether an attachment restarts (the default) or continues; attachments of which only one can be
   present go on from the same number, and may share identifiers and terms (§15.4): a reference
   means the one that can be there when it is, by the conditions both stand under, that of its own
   attachment first. In restart mode a reference into another part is written by
   `references.scoped` (`{scope}, {reference}`): "Schedule 1: Pricing, 2.1". So is a
   reference inside a defined term, by where the term is used, not where it is defined.
6. **In Word, an attachment's headings have styles of their own**, `Attachment Heading 1` to `5`, listed
   in the contents by their outline level under the attachment's title. Under `restart` each
   attachment has a list of headings of its own, so no count of the body's reaches it; under `continue`
   they are on the body's list and follow an article added there. (Where that list has counted past the
   number, as after an attachment that excludes this one, the attachment has its own, which starts at a
   fixed number.) What is numbered from a section's number, list items and paragraphs, rides the
   attachment's list as it does the body's.

## Consequences

- A contract and its schedules are one document in every format, with live references across them.
- A service gives the function the texts it holds (a database, a commit), and decides itself what a path
  may name. The renderer asks for nothing the document does not declare.
- The render tree gains `AttachmentPart.preamble` and `.sections`, and `CrossRef.before` and `.after`. A
  writer that ignores them shows the attachment's title without its content.
- The validator reads each file more than once. Were it to list the
  sections and markers of attachments in its index, `annexes.py` would shrink to the reader.
- The validator still reports `ldv-check-skipped` for attachments, whose message names the check for a
  missing file; the renderer makes that one (`attachment-file-missing`).
- Includes, amendments and bilingual sets stay as they are.
- 2026-12-28: specification 0.3 and validator 0.7.0 settle some of this. An attachment is always numbered from 1 (§13.8), so
  the setting `attachments.numbering` and the `continue` half of points 5 and 6 are gone, and a reference into another file
  reads "2.1 (Schedule 1: Pricing)" by default (§13.3). The validator's index now lists the sections of all
  the files, with identifiers and numbers, so the combined document of point 4 is the validator's own; `annexes.py` still asks for
  each file's markers. A file that is not read shows the same marker with the Warning `content-not-rendered` (§17.2); it is
  an Error beside that where the file is missing, repeated or past a limit. The levels of conformance are replaced by claims
  (§17.1): the renderer claims "Render, one file".
