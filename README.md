<div align="center">

# ✏️ Real-Time PDF Editor

### Edit PDF text **in place** — native quality, no rasterized pages, original file never touched

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://python.org)
[![PyMuPDF](https://img.shields.io/badge/PDF%20engine-PyMuPDF-ED9526?style=for-the-badge)](https://pymupdf.readthedocs.io)
[![GUI](https://img.shields.io/badge/GUI-Tkinter-41CD52?style=for-the-badge)](https://docs.python.org/3/library/tkinter.html)
[![Version](https://img.shields.io/badge/Version-1.1.0-FB8C00?style=for-the-badge)](https://github.com/priyam-cloud/realtime-pdf-editor/releases)
[![License](https://img.shields.io/badge/License-AGPL--3.0-success?style=for-the-badge)](LICENSE)

[🚀 Quick Start](#-quick-start) · [✨ Features](#-features) · [⌨️ Shortcuts](#️-keyboard-shortcuts) · [🏗️ How It Works](#️-how-it-works) · [📋 Case Study](docs/CASE_STUDY.md)

</div>

> 📸 **Screenshot:** Add a screenshot of the editor (page + thumbnails + inspector) here —
> drop it in `docs/screenshots/` and link it in this spot.

---

## 💡 Why this editor is different

Most free PDF editors cheat: they **render each page into an image**, let you draw on the picture,
and save a blurry, unselectable result. Text becomes pixels, file sizes explode, and nothing remains searchable.

**Real-Time PDF Editor edits the PDF itself.** Click any existing text and type — the old text is removed
with true PDF redaction and your new text is written back at the **exact same baseline, size, and colour**,
reusing the document's own embedded font when possible. Everything else — images, vector graphics,
layout — stays **100% PDF-native**. Edited regions are rebuilt surgically; the rest of the document
is never touched. And your opened file is **never overwritten**: *Save As* always writes a new file.

---

## 🚀 Quick Start

```bash
git clone https://github.com/priyam-cloud/realtime-pdf-editor.git
cd realtime-pdf-editor

python -m venv .venv
# Windows:  .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate

pip install -r requirements.txt
python realtime_pdf_editor.py            # empty editor — open a PDF with Ctrl+O
python realtime_pdf_editor.py file.pdf   # or open a file directly
```

> **Requirements:** Python 3.10+ · `pymupdf` + `pillow` (see `requirements.txt`) · Tkinter
> (bundled with standard Python on Windows/macOS; on Debian/Ubuntu run `sudo apt install python3-tk`).

---

## ✨ Features

| Area | What you can do |
|------|-----------------|
| 📝 **Text editing** | Click existing text → edit inline (multi-line, fonts, bold/italic, size, colour) · add new text · delete text · whiteout |
| 🖍️ **Markup** | Highlight · underline · strikeout (auto-snaps to words) · sticky notes |
| 🎨 **Draw & annotate** | Rectangle · ellipse · line · arrow · freehand ink · insert images · opacity + fill controls |
| 🔒 **Redact** | True redaction — content is *permanently removed*, not just covered (black box) |
| 🧩 **Objects** | Select · move · resize · nudge (arrows) · duplicate · copy/paste · bring to front / send to back · right-click menu |
| ↩️ **History** | Undo / redo (40 steps) · autosave-safe — original file is never overwritten |
| 🔎 **Find** | Find next/previous with match counter · Find & Replace across the whole document · non-blocking chunked search (v1.1) |
| 🔍 **View** | Zoom (wheel, presets, fit-width, fit-page) · thumbnail sidebar (nearest pages render first) · page navigation (PgUp/PgDn, Home/End) |
| 📄 **Pages** | Rotate · insert blank · duplicate · delete · move up/down · merge pages from another PDF |
| 💾 **Save & export** | Save As (native PDF, lossless — streams/images not re-encoded) · export current page as PNG at any DPI |
| 🔑 **Protected PDFs** | Open password-protected PDFs (you'll be prompted) |

**Known limits (honest list):** on pages with a `/Rotate` value, text editing is disabled until you
rotate the page back to 0° · scanned (image-only) pages have no editable text · if a subset font lacks
a typed glyph, the closest matching font is used at the *same size*.

---

## ⌨️ Keyboard Shortcuts

| Keys | Action | Keys | Action |
|------|--------|------|--------|
| `Ctrl+O` | Open PDF | `Ctrl+S` / `Ctrl+Shift+S` | Save / Save As |
| `Ctrl+Z` / `Ctrl+Y` | Undo / Redo | `Ctrl+C` / `Ctrl+V` / `Ctrl+D` | Copy / Paste / Duplicate |
| `Del` | Delete selection | `Ctrl+F` / `F3` / `Shift+F3` | Find / next / previous |
| `Ctrl+H` | Find & Replace | `Ctrl+G` | Go to page |
| `Ctrl++` / `Ctrl+−` | Zoom in / out | `Ctrl+1` / `Ctrl+2` / `Ctrl+3` | Actual size / Fit width / Fit page |
| `PgUp` / `PgDn` | Previous / next page | `Home` / `End` | First / last page |
| Arrow keys | Nudge selected object | `Shift+Arrows` | Nudge ×10 |
| Mouse wheel | Scroll (auto page-change at edges) | `Ctrl+Wheel` | Zoom |

---

## 🏗️ How It Works

A single-file application (`realtime_pdf_editor.py`, ~2,200 lines) split into two layers:

```
realtime_pdf_editor.py
├── Engine            PDF engine — NO GUI code, fully testable
│   ├── extract_spans()      reads editable text runs (font, size, colour, baseline)
│   ├── font_for()           picks a font that can render your text (below)
│   ├── apply_page()         redacts edited text, re-inserts it, draws objects
│   └── draw_obj()           native PDF drawing for shapes/notes/images/markup
└── PDFEditor (Tk)    GUI — threaded-free but event-coalesced (see v1.1 notes)
    ├── Canvas page view + selection/drag handles + inline text editor
    ├── Thumbnail sidebar (chunked build, nearest-page-first rendering)
    ├── Chunked find / find-replace (UI never blocks on large PDFs)
    └── Snapshot undo/redo (document bytes + spans + objects)
```

**The font strategy** (the hard part of editing PDFs): when you change text, the original font is often
*subset* — it only contains the glyphs originally used. The editor tries, in order:
1. **Reuse the original embedded font** if it contains every glyph you typed
2. **Find the same font family on your system** (Windows/macOS/Linux font folders are scanned)
3. **Closest standard/similar font at the exact same size** (logically identical look)

**Redaction safety:** edited text is removed with `apply_redactions(images=0, graphics=0)` — text only —
so nearby images and vector graphics are never damaged, and a tight baseline band prevents
neighbouring lines from being touched.

**Render = Save:** what you see on screen is produced by the *same* `apply_page()` code path used for
saving, so the preview can never lie about the output.

### 🆕 v1.1 — responsiveness & visual refresh

- **Chunked search & replace** — huge PDFs no longer freeze the window; progress shows in the status bar
- **Chunked thumbnail sidebar** — placeholders build in batches; nearest pages render first
- **Throttled hover hit-testing** — mouse-move checks coalesced to ~25 ms on dense pages
- **Busy cursor** on very large page renders
- Modern flat theme (ttk *clam*), hover **tooltips** on all toolbar tools/buttons
- Friendly **welcome empty-state**, document info in the status bar ("file.pdf • N pages"),
  clickable colour swatches, `Home`/`End` page navigation

---

## 📁 Project Structure

```
realtime-pdf-editor/
├── realtime_pdf_editor.py   # The whole app — Engine + Tk GUI (single file)
├── requirements.txt         # pymupdf, pillow
├── LICENSE                  # AGPL-3.0
├── README.md
└── docs/
    ├── CASE_STUDY.md        # Problem → solution → decisions → resume bullets
    └── GITHUB_MESSAGES.md   # Ready-to-paste commit & release messages
```

---

## 🗺️ Roadmap

- [ ] Drag & drop PDFs onto the window
- [ ] Direct Save (overwrite) with explicit confirmation toggle
- [ ] Font-size auto-fit for replaced text
- [ ] Recent-files menu
- [ ] Multi-select objects

## 🤝 Contributing

Issues and PRs are welcome — please open an issue first. The `Engine` class has no GUI dependencies,
so engine changes are easy to test in isolation.

## 🔒 Privacy note

Everything runs **locally on your machine** — PDFs are never uploaded anywhere. `.gitignore` blocks
your own `*.pdf` files and edited exports from being committed.

## 📄 License

AGPL-3.0 — see [LICENSE](LICENSE). Free to use and modify; derivative works must stay open source.

---

<div align="center">

**Edit PDFs like documents, not like pictures. ⭐ Star this repo if it saved your PDF.**

</div>
