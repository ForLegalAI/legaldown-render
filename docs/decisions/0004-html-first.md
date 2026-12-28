# 0004. Output formats: text and HTML, then DOCX, then PDF

- Status: Accepted. The DOCX decisions (python-docx, the numbering question) are superseded by
  [0008](0008-docx-word-native.md); the PDF engine is still open
- Date: 2026-09-23

## Context

§13.6 recommends PDF, DOCX, and HTML, and makes plain text optional. Rendering level requires at
least one of the three recommended formats (§17.3). The formats differ a lot in effort and in
the dependencies they bring.

## Decision

- **v0.1: `text` and `html`.** HTML has no native dependencies, supports links, and is easy to
  inspect. Plain text costs almost nothing and is the test oracle for resolution.
- **v0.3: `docx`** with python-docx, behind the `[docx]` extra (superseded by
  [0008](0008-docx-word-native.md): OOXML written directly, in the base package).
- **v0.4: `pdf`**, behind the `[pdf]` extra.

## Open questions

**DOCX numbering.** Lawyers who receive a DOCX will edit it. Static text numbers become wrong as
soon as they insert a clause. Word-native multilevel numbering, with `REF` fields for
cross-references, keeps working after edits but is much harder to produce and test. This must be
decided before v0.3 work starts.

**PDF engine.**

| Option | For | Against |
|---|---|---|
| WeasyPrint (HTML + paged-media CSS) | Reuses the HTML writer. CSS supports running headers, page counters, and `target-counter()` for "see page N" | Needs Pango/Cairo system libraries |
| Typst | Excellent typography and a single binary | A third writer with its own layout model |
| LibreOffice (DOCX → PDF) | Matches the DOCX output exactly | Heavy, slow, and hard to install in CI and serverless environments |

The leading option is WeasyPrint. It will be decided with a spike when v0.4 starts.

## Consequences

- The first release has a small dependency footprint and fast tests.
- The HTML writer's markup should be designed with print CSS in mind from the start, so the PDF
  path can reuse it.
- 2026-10-03: v0.3 became the release built on legaldown-validator 0.4.0, so `docx` moves to
  v0.4 and `pdf` to v0.5 (see the [roadmap](../roadmap.md)). The open questions' "v0.3" (DOCX
  numbering) and "v0.4" (PDF spike) now read v0.4 and v0.5.
- 2026-10-28: v0.4 became a hardening release (see the [roadmap](../roadmap.md)), so `docx`
  moves to v0.5 and `pdf` to v0.6. The open questions now read v0.5 (DOCX numbering) and v0.6
  (PDF spike).
- 2026-10-28: [0008](0008-docx-word-native.md) decides the DOCX questions. Numbering is Word-native
  (numbering definitions and `REF`/`TOC`/`PAGE` fields, never static text), and the writer produces
  OOXML itself with the standard library, so DOCX needs no extra and no python-docx. "DOCX numbering"
  above is closed; the PDF engine is not.
- 2026-11-13: v0.6 became the release built on legaldown-validator 0.5.0 (see the
  [roadmap](../roadmap.md)), so `pdf` moves to v0.7. The open question's PDF spike now reads v0.7.
- 2026-11-14: v0.7 became the release that makes the render tree public (see the
  [roadmap](../roadmap.md)), so `pdf` moves to v0.8. The open question's PDF spike now reads v0.8.
- 2026-11-24: v0.8 became the release built on legaldown-validator 0.6.0 (see the
  [roadmap](../roadmap.md)), so `pdf` moves to v0.9. The open question's PDF spike now reads v0.9.
- 2026-11-24: v0.9 became the release for hosts and styles (the embedded stylesheet, the template view wording,
  element typography; see the [roadmap](../roadmap.md)), so `pdf` moves to v0.10. The open question's PDF spike now
  reads v0.10.
- 2026-12-22: v0.10 became the release for the content of attachments ([ADR 0009](0009-attachments-through-a-reader.md)),
  so `pdf` moves to v0.11. The open question's PDF spike now reads v0.11.
- 2026-12-28: v0.11 became the release built on legaldown-validator 0.7.0, for specification 0.3 (see the
  [roadmap](../roadmap.md)), so `pdf` moves to v0.12. The open question's PDF spike now reads v0.12.
