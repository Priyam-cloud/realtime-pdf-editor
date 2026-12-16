# 📋 Case Study — Real-Time PDF Editor

> Resume & portfolio-ready case study. Copy the **Resume Bullets** into your CV and the
> **Portfolio Blurb** onto your portfolio site. Replace `[your-link]` placeholders.
> Companion docs: [../README.md](../README.md) · [GITHUB_MESSAGES.md](GITHUB_MESSAGES.md).

---

## At a glance

| | |
|---|---|
| **Project** | Real-Time PDF Editor — edit PDF text in place with fully native output |
| **Platform** | Cross-platform desktop (Windows / macOS / Linux), single Python file |
| **Stack** | Python 3.10+, Tkinter/ttk, PyMuPDF (MuPDF), Pillow |
| **Scale** | ~2,200 lines, single file — `Engine` (PDF logic) + `PDFEditor` (GUI) |
| **License** | AGPL-3.0 |
| **Status** | v1.1.0 — responsiveness & visual-refresh update |

## The problem

Editing a typo in a PDF is a surprisingly hard problem. The cheap solutions all rasterize pages into
images: the result is blurry, text is no longer selectable or searchable, and files balloon in size.
Proper PDF editors are expensive and heavy. What users actually want is simple — *click the wrong word,
fix it, save* — while everything else in the document stays exactly as it was. Doing that means
understanding PDF internals: content streams, embedded (often *subsetted*) fonts, baselines, and
redaction semantics.

## The solution

A lightweight desktop editor that treats the PDF as a document, not a picture:

- **In-place text editing** — click any text run to edit it inline at its true on-screen size; on commit,
  the old run is removed via true PDF redaction (tight baseline band, images/vectors untouched) and the
  new text is re-inserted at the **exact original baseline, size, and colour**.
- **Font-preservation engine** — subset fonts only contain the glyphs originally used, so edited text may
  need glyphs that don't exist. The engine tries: (1) reuse the original embedded font if it covers every
  typed glyph, (2) locate the same family on the user's system, (3) fall back to the closest standard font
  at the *identical* size so the page look never changes.
- **Full annotation toolkit** — highlight/underline/strikeout snapped to words, sticky notes, rectangles,
  ellipses, lines, arrows, freehand ink, image insertion, whiteout, and true (destructive) redaction.
- **Object model** — select/move/resize/nudge/duplicate/copy-paste/z-order with undo/redo (40-step
  snapshot history of document bytes + spans + objects).
- **Document operations** — zoom/fit, thumbnail sidebar, whole-document find & find-replace,
  page rotate/insert/duplicate/delete/move/merge, PNG export at chosen DPI, password-protected PDFs.
- **Lossless save** — edits are re-applied to the *original* bytes as native PDF operations and saved
  with `garbage=3, deflate=True` (streams/images not re-encoded); the opened file can never be overwritten.

## Key engineering decisions

| Decision | Why | Outcome |
|---|---|---|
| Edit via redaction + re-insertion at the original baseline | Preserves layout exactly; no reflow surprises | Typo fixes are invisible |
| Text-only redaction (`images=0, graphics=0`) | Full redaction would destroy nearby art | Neighbouring content untouched |
| 3-tier font fallback (embedded → system → Base-14) | Subset fonts lack new glyphs | Correct glyphs, identical size/look |
| Same `apply_page()` path for preview and save | WYSIWYG guarantee | What you see is what saves |
| Lazy per-page span extraction | Parsing every page eagerly is slow on big files | Fast opens; work done on demand |
| Snapshot undo (bytes + model) | Simple, robust, covers page ops too | 40-step undo/redo incl. page merge/rotate |
| Chunked search/thumbnails + throttled hover (v1.1) | Synchronous full-document scans froze the UI | Responsive even on 500-page PDFs |

## Results (v1.1)

- ⚡ Search, replace, thumbnail building, and hover hit-testing no longer block the UI on large PDFs
- 🎨 Modern flat theme, tooltips on every tool, welcome empty-state, status-bar document info
- 📄 Output stays 100% PDF-native: selectable/searchable text, untouched images & vectors
- 🛡️ Original file protection is structural — Save As is the only write path

## Resume bullets (copy ready)

**Short version (3 bullets):**

> **Real-Time PDF Editor** — Python/Tkinter/PyMuPDF desktop app that edits PDF text in place
> (redaction + re-insertion at the original baseline) instead of rasterizing pages to images. AGPL-3.0.
> - Preserves document fidelity: reuses embedded/subset fonts when glyph coverage allows, falls back to
>   system fonts at identical size; text-only redaction leaves images and vector graphics untouched.
> - Built a full annotation/object engine (markup, draw, redact, images, z-order, 40-step undo/redo)
>   plus page operations, find-replace, and lossless native-PDF saving — originals can never be overwritten.

**Detailed version (pick 4–5):**

> **Real-Time PDF Editor** · Python 3.10+, PyMuPDF/MuPDF, Tkinter/ttk, Pillow · AGPL-3.0 · [your-link]
> - Designed a PDF text-editing engine that redacts edited spans on a tight baseline band and re-inserts
>   text at the exact original origin/size/colour, guaranteeing layout-identical output with selectable text.
> - Solved subset-font glyph coverage with a 3-tier strategy (embedded font reuse → OS font-folder scan →
>   Base-14 fallback at identical size), verified per-glyph with `Font.has_glyph`.
> - Implemented 14 annotation tools (highlight/underline/strike snapped to words, sticky notes, shapes,
>   freehand ink, whiteout, true redaction) with select/move/resize/nudge/duplicate/z-order operations.
> - Built snapshot-based undo/redo (document bytes + span/object model, 40 steps) covering edits and
>   structural page operations: rotate, insert, duplicate, delete, move, and merge.
> - Improved responsiveness in v1.1: chunked whole-document search/replace and thumbnail-sidebar
>   construction, throttled hover hit-testing, nearest-page-first thumbnail rendering, and a modern
>   tooltip-equipped ttk theme — verified with engine + GUI smoke tests.

## Portfolio blurb (2–3 lines)

> **Real-Time PDF Editor** — a single-file Python/PyMuPDF desktop editor that fixes PDF text *in place*
> (same baseline, same font, same look) instead of flattening pages into images. Draw, highlight, redact,
> find-replace across the whole document, and save lossless native PDFs — your original is never touched.

## Skills this project demonstrates

PDF internals (content streams, redaction, subset fonts, MuPDF API) · GUI event handling & rendering
pipelines (Tkinter Canvas) · performance engineering (chunked/coalesced UI work) · undo/redo state design ·
lossless document rewriting · defensive UX (never overwrite originals) · packaging a zero-framework app.

## Interview one-liner

> "Most PDF editors turn pages into pictures. Mine edits the document itself — it removes the old text
> with real PDF redaction and writes the new text back at the exact same position, in the exact same
> font — so the PDF stays a PDF."

## Future scope

Drag & drop opening · recent-files menu · optional confirmed overwrite-save · auto-fit text sizing ·
multi-object selection · PyInstaller single-file builds for Windows/macOS.
