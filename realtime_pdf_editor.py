"""
Real-Time PDF Editor
==========================

Requirements:   pip install pymupdf pillow
Run:            python realtime_pdf_editor.py [file.pdf]
Version:        1.1.0 (see CHANGELOG in README / GitHub releases)

FEATURES
--------
Edit existing text in place | add text (multi-line, fonts, bold/italic, colour) |
highlight / underline / strikeout (snaps to words) | sticky notes | rectangle,
ellipse, line, arrow, freehand draw | insert images | whiteout | true redaction |
select / move / resize / nudge / duplicate / copy / paste / z-order | undo & redo |
find, next/prev, find & replace | zoom (wheel, presets, fit width/page) | thumbnails |
rotate / insert blank / duplicate / delete / move / merge pages | export page as PNG |
password-protected PDFs | Save / Save As (original is never overwritten).

Limits: editing text on pages with a /Rotate value is disabled (rotate back first);
scanned pages have no text to edit; subset fonts lacking a typed glyph fall back to
the closest standard/system font at the SAME size.
"""

from __future__ import annotations

import copy
import math
import os
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

try:
    import pymupdf as fitz  # modern name
except ImportError:  # older installs
    import fitz

import tkinter as tk
import tkinter.font as tkfont
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk

APP_NAME = "Real-Time PDF Editor"
__version__ = "1.1.0"
MIN_ZOOM, MAX_ZOOM = 0.25, 6.0
MARGIN = 24
THUMB_W = 150
MAX_HISTORY = 40
ASC = 0.92           # ascent ratio used to place added text baselines
LINE_H = 1.2         # line-height ratio for added text
APPBG = "#eceff3"    # window background (v1.1 visual refresh)
ACCENT = "#1677ff"   # selection / highlight accent (matches thumbnails)

BASE14 = {
    ("helv", False, False): "helv", ("helv", True, False): "hebo",
    ("helv", False, True): "heit", ("helv", True, True): "hebi",
    ("tiro", False, False): "tiro", ("tiro", True, False): "tibo",
    ("tiro", False, True): "tiit", ("tiro", True, True): "tibi",
    ("cour", False, False): "cour", ("cour", True, False): "cobo",
    ("cour", False, True): "coit", ("cour", True, True): "cobi",
}
FAMILIES = {"Helvetica": "helv", "Times": "tiro", "Courier": "cour"}
FAMILY_NAMES = {v: k for k, v in FAMILIES.items()}
TK_FAMILY = {"helv": "Arial", "tiro": "Times New Roman", "cour": "Courier New"}
MARKUP = ("highlight", "underline", "strike")
SHAPE_HANDLE = ("rect", "ellipse", "image", "redact")


def hex_color(c) -> str:
    return "#%02x%02x%02x" % tuple(int(max(0, min(1, v)) * 255) for v in c)


def guess_family(name: str, flags: int) -> str:
    low = (name or "").lower()
    if flags & 8 or any(k in low for k in ("cour", "mono", "consol", "typewriter")):
        return "cour"
    if "sans" not in low and (flags & 4 or any(k in low for k in (
            "times", "serif", "roman", "georgia", "garamond", "minion",
            "cambria", "palatino", "bookman", "century"))):
        return "tiro"
    return "helv"


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class TextSpan:
    """An existing run of PDF text that can be edited."""
    page: int
    rect: fitz.Rect            # current extents (hit testing / selection)
    orig_rect: fitz.Rect       # original extents (what gets redacted)
    ox: float                  # baseline origin (exact PDF position)
    oy: float
    text: str
    font: str                  # original PDF font name
    size: float                # original size - never altered unless the user asks
    color: Tuple[float, float, float]
    family: str = "helv"
    bold: bool = False
    italic: bool = False
    original: str = ""
    edited: bool = False
    restyled: bool = False     # user changed family/bold/italic -> cannot reuse font
    oox: float = 0.0           # ORIGINAL baseline origin (what gets redacted)
    ooy: float = 0.0

    def clone(self):
        c = copy.copy(self)
        c.rect = fitz.Rect(self.rect)
        c.orig_rect = fitz.Rect(self.orig_rect)
        return c

    def redact_rect(self) -> fitz.Rect:
        o = self.orig_rect
        # Tight band around the baseline so neighbouring lines are never touched.
        return fitz.Rect(o.x0 + 0.3, self.ooy - self.size * 0.74,
                         o.x1 - 0.3, self.ooy + self.size * 0.20)


@dataclass
class Obj:
    """An object added by the user."""
    kind: str                       # text rect ellipse line arrow ink image note
    page: int                       # highlight underline strike redact
    rect: Optional[fitz.Rect] = None
    text: str = ""
    family: str = "helv"
    size: float = 14.0
    bold: bool = False
    italic: bool = False
    color: Optional[Tuple[float, float, float]] = (0, 0, 0)
    fill: Optional[Tuple[float, float, float]] = None
    width: float = 1.5
    opacity: float = 1.0
    pts: list = field(default_factory=list)
    quads: list = field(default_factory=list)
    path: Optional[str] = None
    fixed_w: bool = False           # text box with user-set width -> wraps text

    def clone(self):
        c = copy.copy(self)
        c.rect = fitz.Rect(self.rect) if self.rect else None
        c.pts = list(self.pts)
        c.quads = [fitz.Rect(q) for q in self.quads]
        return c

    def bounds(self) -> fitz.Rect:
        if self.kind in ("line", "arrow", "ink") and self.pts:
            xs = [p[0] for p in self.pts]
            ys = [p[1] for p in self.pts]
            m = self.width / 2 + 2
            return fitz.Rect(min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m)
        if self.kind in MARKUP and self.quads:
            r = fitz.Rect(self.quads[0])
            for q in self.quads[1:]:
                r = r | fitz.Rect(q)
            return r
        return fitz.Rect(self.rect)

    def assign_geom(self, src: "Obj"):
        self.rect = fitz.Rect(src.rect) if src.rect else None
        self.pts = list(src.pts)
        self.quads = [fitz.Rect(q) for q in src.quads]

    def translate(self, dx: float, dy: float):
        if self.rect:
            r = self.rect
            self.rect = fitz.Rect(r.x0 + dx, r.y0 + dy, r.x1 + dx, r.y1 + dy)
        self.pts = [(x + dx, y + dy) for x, y in self.pts]
        self.quads = [fitz.Rect(q.x0 + dx, q.y0 + dy, q.x1 + dx, q.y1 + dy) for q in self.quads]


@dataclass
class Snap:
    data: bytes
    spans: Dict[int, List[TextSpan]]
    objs: List[Obj]
    page: int


# ---------------------------------------------------------------------------
# PDF engine (no GUI code - fully testable)
# ---------------------------------------------------------------------------

class Engine:
    def __init__(self):
        self._fonts: Dict[str, fitz.Font] = {}
        self._sysfont_cache: Dict[tuple, Optional[str]] = {}

    # -- metrics ----------------------------------------------------------
    def font(self, key: str) -> fitz.Font:
        if key not in self._fonts:
            self._fonts[key] = fitz.Font(key)
        return self._fonts[key]

    def text_len(self, fam, bold, italic, size, text) -> float:
        f = self.font(BASE14[(fam, bool(bold), bool(italic))])
        return max((f.text_length(l, fontsize=size) for l in (text or " ").split("\n")), default=0)

    def wrap_lines(self, o: Obj) -> List[str]:
        text = o.text or ""
        if not o.fixed_w:
            return text.split("\n")
        f = self.font(BASE14[(o.family, bool(o.bold), bool(o.italic))])
        avail = max(8.0, o.rect.width - 2)
        out = []
        for para in text.split("\n"):
            cur = ""
            for word in para.split(" "):
                t = (cur + " " + word) if cur else word
                if not cur or f.text_length(t, fontsize=o.size) <= avail:
                    cur = t
                else:
                    out.append(cur)
                    cur = word
            out.append(cur)
        return out

    def layout_text(self, o: Obj):
        r = o.rect
        if o.fixed_w:
            n = max(1, len(self.wrap_lines(o)))
            o.rect = fitz.Rect(r.x0, r.y0, r.x1, r.y0 + n * o.size * LINE_H + 2)
        else:
            w = self.text_len(o.family, o.bold, o.italic, o.size, o.text or " ")
            n = (o.text or " ").count("\n") + 1
            o.rect = fitz.Rect(r.x0, r.y0, r.x0 + w + 2, r.y0 + n * o.size * LINE_H + 2)

    # -- extraction -------------------------------------------------------
    def extract_spans(self, page, pno: int) -> List[TextSpan]:
        if page.rotation:
            return []
        d = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP)
        runs = []
        for b in d.get("blocks", []):
            if b.get("type") != 0:
                continue
            for ln in b.get("lines", []):
                dx, dy = ln.get("dir", (1, 0))
                if abs(dy) > 0.05 or dx < 0:
                    continue  # vertical / mirrored text is left alone
                cur = None
                for sp in ln.get("spans", []):
                    txt = sp.get("text", "")
                    if not txt:
                        continue
                    key = (sp["font"], round(sp["size"], 2), sp["color"], sp["flags"])
                    r = fitz.Rect(sp["bbox"])
                    if cur and cur["key"] == key and r.x0 - cur["rect"].x1 < 0.6 * sp["size"]:
                        cur["text"] += txt
                        cur["rect"] = cur["rect"] | r
                    else:
                        if cur:
                            runs.append(cur)
                        cur = dict(key=key, text=txt, rect=r, origin=sp["origin"], sp=sp)
                if cur:
                    runs.append(cur)
        out = []
        for c in runs:
            if not c["text"].strip():
                continue
            sp = c["sp"]
            ci = sp.get("color", 0)
            color = (((ci >> 16) & 255) / 255, ((ci >> 8) & 255) / 255, (ci & 255) / 255)
            name = sp.get("font", "")
            low = name.lower()
            flags = sp.get("flags", 0)
            bold = bool(flags & 16) or any(k in low for k in ("bold", "black", "heavy", "-bd"))
            italic = bool(flags & 2) or any(k in low for k in ("italic", "oblique", "-it"))
            out.append(TextSpan(
                page=pno, rect=fitz.Rect(c["rect"]), orig_rect=fitz.Rect(c["rect"]),
                ox=float(c["origin"][0]), oy=float(c["origin"][1]), text=c["text"],
                font=name, size=float(sp["size"]), color=color,
                family=guess_family(name, flags), bold=bold, italic=italic,
                original=c["text"],
                oox=float(c["origin"][0]), ooy=float(c["origin"][1])))
        return out

    def snap_words(self, page, rect: fitz.Rect) -> List[fitz.Rect]:
        """Line-by-line rectangles of the words touched by `rect` (for markup)."""
        lines: Dict[tuple, fitz.Rect] = {}
        for w in page.get_text("words"):
            r = fitz.Rect(w[:4])
            if r.intersects(rect):
                k = (w[5], w[6])
                lines[k] = lines[k] | r if k in lines else r
        return list(lines.values()) or [fitz.Rect(rect)]

    # -- fonts ------------------------------------------------------------
    @staticmethod
    def _norm(n: str) -> str:
        n = n or ""
        if "+" in n[:8]:
            n = n.split("+", 1)[1]
        return re.sub(r"[\s,\-_]", "", n).lower()

    def _embedded(self, page, name: str, text: str) -> Optional[str]:
        """Re-use the ORIGINAL embedded font if it contains every needed glyph."""
        want = self._norm(name)
        try:
            fonts = page.get_fonts(full=True)
        except Exception:
            return None
        for it in fonts:
            xref, ext, base = it[0], it[1], it[3]
            if self._norm(base) != want or ext in ("n/a", ""):
                continue
            try:
                buf = page.parent.extract_font(xref)[3]
                if not buf:
                    continue
                f = fitz.Font(fontbuffer=buf)
                if not all(f.has_glyph(ord(ch)) for ch in text if not ch.isspace()):
                    return None
                alias = f"orig{xref}"
                page.insert_font(fontname=alias, fontbuffer=buf)
                return alias
            except Exception:
                continue
        return None

    _FONT_DIRS = [
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
        "/Library/Fonts", "/System/Library/Fonts", os.path.expanduser("~/Library/Fonts"),
        "/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"),
        os.path.expanduser("~/.local/share/fonts"),
    ]
    _ALIASES = {"timesnewroman": "times", "couriernew": "cour", "calibri": "calibri",
                "verdana": "verdana", "tahoma": "tahoma", "georgia": "georgia"}
    _STYLE_SFX = {
        (False, False): ["", "regular"], (True, False): ["bold", "bd", "b"],
        (False, True): ["italic", "oblique", "i"], (True, True): ["bolditalic", "boldoblique", "bi", "z"],
    }

    def _font_index(self) -> Dict[str, str]:
        if getattr(self, "_idx", None) is None:
            self._idx = {}
            for d in self._FONT_DIRS:
                for root, _dirs, files in os.walk(d):
                    for fn in files:
                        if fn.lower().endswith((".ttf", ".otf")):
                            self._idx.setdefault(self._norm(os.path.splitext(fn)[0]), os.path.join(root, fn))
        return self._idx

    def _named_font(self, name: str, bold: bool, italic: bool, text: str) -> Optional[str]:
        """Find the ORIGINAL font family on this computer (subset fonts can't be reused)."""
        key = re.sub(r"(bold|italic|oblique|regular|mt|ps)", "", self._norm(name))
        if not key:
            return None
        idx = self._font_index()
        for base in (key, self._ALIASES.get(key, key)):
            for sfx in self._STYLE_SFX[(bold, italic)]:
                path = idx.get(self._norm(base + sfx))
                if path:
                    try:
                        f = fitz.Font(fontfile=path)
                        if all(f.has_glyph(ord(ch)) for ch in text if not ch.isspace()):
                            return path
                    except Exception:
                        pass
        return None

    def _system_font(self, fam, bold, italic) -> Optional[str]:
        key = (fam, bold, italic)
        if key in self._sysfont_cache:
            return self._sysfont_cache[key]
        sfx = {(False, False): "", (True, False): "bd", (False, True): "i", (True, True): "bi"}[(bold, italic)]
        win = {"helv": "arial", "tiro": "times", "cour": "cour"}[fam] + sfx + ".ttf"
        dj = {"helv": "DejaVuSans", "tiro": "DejaVuSerif", "cour": "DejaVuSansMono"}[fam]
        djs = {(False, False): "", (True, False): "-Bold", (False, True): "-Oblique",
               (True, True): "-BoldOblique"}[(bold, italic)]
        cands = [
            os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", win),
            f"/Library/Fonts/{win}", f"/System/Library/Fonts/Supplemental/{win}",
            f"/usr/share/fonts/truetype/dejavu/{dj}{djs}.ttf",
            f"/usr/share/fonts/dejavu/{dj}{djs}.ttf",
            f"/usr/share/fonts/TTF/{dj}{djs}.ttf",
        ]
        found = next((p for p in cands if os.path.exists(p)), None)
        self._sysfont_cache[key] = found
        return found

    def font_for(self, page, fam, bold, italic, text, embedded: Optional[str] = None) -> str:
        if embedded:
            alias = self._embedded(page, embedded, text)
            if alias:
                return alias
            path = self._named_font(embedded, bool(bold), bool(italic), text)
            if path:
                try:
                    alias = "nm_" + self._norm(os.path.basename(path))[:20]
                    page.insert_font(fontname=alias, fontfile=path)
                    return alias
                except Exception:
                    pass
        base = BASE14[(fam, bool(bold), bool(italic))]
        if all(ord(ch) < 256 for ch in text):
            return base
        path = self._system_font(fam, bool(bold), bool(italic))
        if path:
            try:
                alias = f"sys_{base}"
                page.insert_font(fontname=alias, fontfile=path)
                return alias
            except Exception:
                pass
        return base

    # -- writing ----------------------------------------------------------
    @staticmethod
    def _redact(page, keep_art: bool):
        if keep_art:   # text only: images + vector graphics are preserved (quality!)
            try:
                page.apply_redactions(images=0, graphics=0)
            except TypeError:
                page.apply_redactions(images=0)
        else:
            page.apply_redactions()

    def apply_page(self, page, pno: int, spans: List[TextSpan], objs: List[Obj]):
        edited = [s for s in spans if s.edited]
        if edited:
            for s in edited:
                page.add_redact_annot(s.redact_rect(), fill=False)
            self._redact(page, keep_art=True)
        reds = [o for o in objs if o.kind == "redact"]
        if reds:
            for o in reds:
                page.add_redact_annot(fitz.Rect(o.rect), fill=(0, 0, 0))
            self._redact(page, keep_art=False)

        for s in edited:
            if not s.text.strip():
                continue
            name = self.font_for(page, s.family, s.bold, s.italic, s.text,
                                 embedded=None if s.restyled else s.font)
            # Exact original baseline + exact original size => identical look.
            page.insert_text(fitz.Point(s.ox, s.oy), s.text, fontname=name,
                             fontsize=s.size, color=s.color, overlay=True)
        for o in objs:
            if o.kind != "redact":
                self.draw_obj(page, o)

    def draw_obj(self, page, o: Obj):
        k = o.kind
        op = {} if o.opacity >= 0.999 else dict(stroke_opacity=o.opacity, fill_opacity=o.opacity)
        stroke = o.color if o.width > 0 else None
        if k == "text" and o.text.strip():
            name = self.font_for(page, o.family, o.bold, o.italic, o.text)
            for i, line in enumerate(self.wrap_lines(o)):
                if line.strip():
                    page.insert_text(
                        fitz.Point(o.rect.x0 + 1, o.rect.y0 + o.size * ASC + i * o.size * LINE_H),
                        line, fontname=name, fontsize=o.size, color=o.color, overlay=True,
                        **({} if o.opacity >= 0.999 else {"fill_opacity": o.opacity}))
        elif k in ("rect", "ellipse"):
            sh = page.new_shape()
            (sh.draw_rect if k == "rect" else sh.draw_oval)(fitz.Rect(o.rect))
            sh.finish(color=stroke, fill=o.fill, width=o.width, **op)
            sh.commit()
        elif k in ("line", "arrow") and len(o.pts) >= 2:
            a, b = fitz.Point(o.pts[0]), fitz.Point(o.pts[1])
            sh = page.new_shape()
            sh.draw_line(a, b)
            if k == "arrow":
                ang = math.atan2(b.y - a.y, b.x - a.x)
                L = max(9.0, o.width * 4.5)
                h1 = fitz.Point(b.x - L * math.cos(ang - 0.45), b.y - L * math.sin(ang - 0.45))
                h2 = fitz.Point(b.x - L * math.cos(ang + 0.45), b.y - L * math.sin(ang + 0.45))
                sh.draw_polyline([h1, b, h2])
            sh.finish(color=o.color, width=o.width, closePath=False, lineCap=1, lineJoin=1,
                      stroke_opacity=o.opacity)
            sh.commit()
        elif k == "ink" and len(o.pts) >= 2:
            sh = page.new_shape()
            sh.draw_polyline([fitz.Point(p) for p in o.pts])
            sh.finish(color=o.color, width=o.width, closePath=False, lineCap=1, lineJoin=1,
                      stroke_opacity=o.opacity)
            sh.commit()
        elif k == "image" and o.path:
            page.insert_image(fitz.Rect(o.rect), filename=o.path, keep_proportion=False, overlay=True)
        elif k in MARKUP:
            q = o.quads or [o.rect]
            fn = {"highlight": page.add_highlight_annot, "underline": page.add_underline_annot,
                  "strike": page.add_strikeout_annot}[k]
            an = fn(quads=q)
            an.set_colors(stroke=o.color)
            an.set_opacity(o.opacity)
            an.update()
        elif k == "note":
            an = page.add_text_annot(fitz.Point(o.rect.x0, o.rect.y0), o.text, icon="Note")
            an.set_colors(stroke=o.color)
            an.update()


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

TOOLS = [
    ("select", "Select"), ("text", "Text"), ("highlight", "Highlight"),
    ("underline", "Underline"), ("strike", "Strike"), ("note", "Note"),
    ("rect", "Rectangle"), ("ellipse", "Ellipse"), ("line", "Line"),
    ("arrow", "Arrow"), ("ink", "Draw"), ("image", "Image"),
    ("whiteout", "Whiteout"), ("redact", "Redact"),
]
HINTS = {
    "select": "Click text to edit it. Click an object to select, drag to move. Del deletes.",
    "text": "Click on the page and type. Enter = done, Shift+Enter = new line, Esc = cancel.",
    "highlight": "Drag over text to highlight it.",
    "underline": "Drag over text to underline it.",
    "strike": "Drag over text to strike it out.",
    "note": "Click where the sticky note should go.",
    "rect": "Drag to draw a rectangle.", "ellipse": "Drag to draw an ellipse.",
    "line": "Drag to draw a line.", "arrow": "Drag to draw an arrow.",
    "ink": "Hold the mouse button and draw freehand.",
    "image": "Click where the image should go.",
    "whiteout": "Drag to cover an area with white.",
    "redact": "Drag over content to PERMANENTLY remove it (black box).",
}


class ToolTip:
    """Lightweight hover tooltip for toolbar widgets (v1.1 visual polish)."""

    def __init__(self, widget, text, delay=600):
        self.widget, self.text, self.delay = widget, text, delay
        self._job = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _hide(self, _e=None):
        if self._job:
            try:
                self.widget.after_cancel(self._job)
            except Exception:
                pass
            self._job = None
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None

    def _schedule(self, _e=None):
        self._hide()
        self._job = self.widget.after(self.delay, self._pop)

    def _pop(self):
        self._job = None
        try:
            if not self.widget.winfo_exists():
                return
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        except Exception:
            return
        self._tip = tk.Toplevel(self.widget)
        self._tip.wm_overrideredirect(True)
        self._tip.wm_geometry(f"+{x}+{y}")
        tk.Label(self._tip, text=self.text, background="#fffbe6", foreground="#333333",
                 relief="solid", borderwidth=1, font=("Segoe UI", 9), padx=6, pady=3).pack()


class PDFEditor(tk.Tk):
    def __init__(self, path: Optional[str] = None):
        super().__init__()
        self.engine = Engine()
        self.title(APP_NAME)
        self.geometry("1500x920")
        self.minsize(1000, 650)
        self.configure(bg=APPBG)
        try:
            self.option_add("*Font", ("Segoe UI", 10))
        except Exception:
            pass
        self._apply_theme()
        try:
            self.px = max(1.0, min(3.0, float(self.tk.call("tk", "scaling"))))
        except Exception:
            self.px = 1.333

        # document state
        self.doc: Optional[fitz.Document] = None
        self.pdf_bytes: Optional[bytes] = None
        self.pdf_path: Optional[str] = None
        self.save_path: Optional[str] = None
        self.page_index = 0
        self.zoom = 1.0
        self.scale = self.zoom * self.px
        self.spans: Dict[int, List[TextSpan]] = {}
        self.objs: List[Obj] = []
        self.sel_span: Optional[TextSpan] = None
        self.sel_obj: Optional[Obj] = None
        self.clip: List[Obj] = []
        self.version = 0
        self.modified = False
        self._tmp = None                 # (key, doc) cached edited single-page doc
        self.undo_stack: List[Snap] = []
        self.redo_stack: List[Snap] = []

        # view state
        self.page_img: Optional[Image.Image] = None
        self.photo = None
        self.origin = (MARGIN, MARGIN)
        self._rj = None
        self._resize_job = None
        self._keep_view = None
        self._last_scroll = 0.0
        self.drag = None
        self.editor = None
        self.hits: List[Tuple[int, fitz.Rect]] = []
        self.hit_i = -1
        self.last_query = ""
        self.thumb_refs: Dict[int, ImageTk.PhotoImage] = {}
        self.thumb_items: Dict[int, int] = {}
        self.thumb_pos: List[Tuple[int, int]] = []
        self.thumb_queue: List[int] = []
        # v1.1 responsiveness state: coalesced hover, chunked search/replace,
        # and chunked thumbnail-sidebar construction (generation-guarded).
        self._hover_job = None
        self._hover_xy = None
        self._search_gen = 0
        self._searching = False
        self._search_next = 0
        self._replace_gen = 0
        self._thumb_gen = 0
        self._thumb_next = 0
        self._thumb_y = 10
        self._thumb_h = 0

        # style state (defaults for new objects / mirrors of the selection)
        self.color = (0.0, 0.0, 0.0)
        self.fill = (1.0, 0.95, 0.4)
        self._loading = False
        self.tool_var = tk.StringVar(value="select")
        self.status_var = tk.StringVar(value="Open a PDF to begin (Ctrl+O).")
        self.docinfo_var = tk.StringVar(value="No document open")
        self.page_var = tk.StringVar(value="0")
        self.total_var = tk.StringVar(value="/ 0")
        self.zoom_var = tk.StringVar(value="100%")
        self.search_var = tk.StringVar()
        self.family_var = tk.StringVar(value="Helvetica")
        self.size_var = tk.StringVar(value="14")
        self.bold_var = tk.BooleanVar(value=False)
        self.italic_var = tk.BooleanVar(value=False)
        self.fill_on = tk.BooleanVar(value=False)
        self.width_var = tk.StringVar(value="1.5")
        self.opacity_var = tk.DoubleVar(value=1.0)

        self._build_menu()
        self._build_toolbar()
        self._build_body()
        self._bind_events()
        self.protocol("WM_DELETE_WINDOW", self.close_app)
        self.after(60, self._draw_welcome)
        if path and os.path.exists(path):
            self.after(100, lambda: self.load_path(path))

    # ------------------------------------------------------------------ UI
    def _apply_theme(self):
        """Modern, consistent flat look across platforms (v1.1 visual refresh)."""
        try:
            st = ttk.Style(self)
            if "clam" in st.theme_names():
                st.theme_use("clam")
            st.configure(".", background=APPBG, font=("Segoe UI", 10))
            st.configure("TFrame", background=APPBG)
            st.configure("TLabel", background=APPBG)
            st.configure("TButton", padding=(10, 4))
            st.configure("Toolbutton", padding=(7, 3))
            st.configure("TRadiobutton", background=APPBG, padding=(6, 3))
            st.configure("TCheckbutton", background=APPBG)
        except Exception:
            pass

    def _build_menu(self):
        m = tk.Menu(self)

        f = tk.Menu(m, tearoff=0)
        f.add_command(label="Open…", accelerator="Ctrl+O", command=self.open_dialog)
        f.add_command(label="Save", accelerator="Ctrl+S", command=self.save)
        f.add_command(label="Save As…", accelerator="Ctrl+Shift+S", command=self.save_as)
        f.add_command(label="Export page as PNG…", command=self.export_png)
        f.add_separator()
        f.add_command(label="Exit", command=self.close_app)
        m.add_cascade(label="File", menu=f)

        e = tk.Menu(m, tearoff=0)
        e.add_command(label="Undo", accelerator="Ctrl+Z", command=self.undo)
        e.add_command(label="Redo", accelerator="Ctrl+Y", command=self.redo)
        e.add_separator()
        e.add_command(label="Copy", accelerator="Ctrl+C", command=self.copy_selected)
        e.add_command(label="Paste", accelerator="Ctrl+V", command=self.paste)
        e.add_command(label="Duplicate", accelerator="Ctrl+D", command=self.duplicate)
        e.add_command(label="Delete", accelerator="Del", command=self.delete_selected)
        e.add_separator()
        e.add_command(label="Find", accelerator="Ctrl+F", command=self.focus_search)
        e.add_command(label="Find && Replace…", accelerator="Ctrl+H", command=self.find_replace)
        m.add_cascade(label="Edit", menu=e)

        p = tk.Menu(m, tearoff=0)
        p.add_command(label="Rotate Left", command=lambda: self.rotate_page(-90))
        p.add_command(label="Rotate Right", command=lambda: self.rotate_page(90))
        p.add_separator()
        p.add_command(label="Insert Blank Page After", command=self.insert_blank)
        p.add_command(label="Duplicate Page", command=self.duplicate_page)
        p.add_command(label="Insert Pages From PDF…", command=self.insert_pdf)
        p.add_command(label="Delete Page", command=self.delete_page)
        p.add_separator()
        p.add_command(label="Move Page Up", command=lambda: self.move_page(-1))
        p.add_command(label="Move Page Down", command=lambda: self.move_page(1))
        p.add_command(label="Go To Page…", accelerator="Ctrl+G", command=self.goto_dialog)
        m.add_cascade(label="Page", menu=p)

        v = tk.Menu(m, tearoff=0)
        v.add_command(label="Zoom In", accelerator="Ctrl++", command=lambda: self.set_zoom(self.zoom * 1.2))
        v.add_command(label="Zoom Out", accelerator="Ctrl+-", command=lambda: self.set_zoom(self.zoom / 1.2))
        v.add_command(label="Actual Size", accelerator="Ctrl+1", command=lambda: self.set_zoom(1.0))
        v.add_command(label="Fit Width", accelerator="Ctrl+2", command=self.fit_width)
        v.add_command(label="Fit Page", accelerator="Ctrl+3", command=self.fit_page)
        m.add_cascade(label="View", menu=v)
        self.config(menu=m)

    def _build_toolbar(self):
        top = ttk.Frame(self)
        top.pack(fill=tk.X, padx=6, pady=(6, 2))
        def B(parent, t, c, w=None, tip=None):
            b = ttk.Button(parent, text=t, command=c, width=w)
            if tip:
                ToolTip(b, tip)
            return b
        B(top, "Open", self.open_dialog, 6, tip="Open a PDF  (Ctrl+O)").pack(side=tk.LEFT, padx=1)
        B(top, "Save", self.save, 6, tip="Save  (Ctrl+S) — the opened file is never overwritten").pack(side=tk.LEFT, padx=1)
        B(top, "Save As", self.save_as, 8, tip="Save As…  (Ctrl+Shift+S)").pack(side=tk.LEFT, padx=1)
        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        B(top, "Undo", self.undo, 6, tip="Undo  (Ctrl+Z)").pack(side=tk.LEFT, padx=1)
        B(top, "Redo", self.redo, 6, tip="Redo  (Ctrl+Y)").pack(side=tk.LEFT, padx=1)
        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        B(top, "◀", self.prev_page, 3, tip="Previous page  (PgUp)").pack(side=tk.LEFT)
        self.page_entry = ttk.Entry(top, textvariable=self.page_var, width=5, justify="center")
        self.page_entry.pack(side=tk.LEFT, padx=2)
        self.page_entry.bind("<Return>", lambda e: self.goto(self._int(self.page_var.get(), 1) - 1))
        ttk.Label(top, textvariable=self.total_var, width=6).pack(side=tk.LEFT)
        B(top, "▶", self.next_page, 3, tip="Next page  (PgDn)").pack(side=tk.LEFT)
        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        B(top, "−", lambda: self.set_zoom(self.zoom / 1.2), 3, tip="Zoom out  (Ctrl+−)").pack(side=tk.LEFT)
        zc = ttk.Combobox(top, textvariable=self.zoom_var, width=6, justify="center",
                          values=["50%", "75%", "100%", "125%", "150%", "200%", "300%", "400%"])
        zc.pack(side=tk.LEFT, padx=2)
        zc.bind("<<ComboboxSelected>>", self._zoom_from_entry)
        zc.bind("<Return>", self._zoom_from_entry)
        B(top, "+", lambda: self.set_zoom(self.zoom * 1.2), 3, tip="Zoom in  (Ctrl++)").pack(side=tk.LEFT)
        B(top, "Fit W", self.fit_width, 6, tip="Fit width  (Ctrl+2)").pack(side=tk.LEFT, padx=(4, 1))
        B(top, "Fit Page", self.fit_page, 8, tip="Fit page  (Ctrl+3)").pack(side=tk.LEFT, padx=1)
        ttk.Separator(top, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        ttk.Label(top, text="Find:").pack(side=tk.LEFT)
        self.search_entry = ttk.Entry(top, textvariable=self.search_var, width=22)
        self.search_entry.pack(side=tk.LEFT, padx=3)
        self.search_entry.bind("<Return>", lambda e: self.find(True))
        self.search_entry.bind("<Shift-Return>", lambda e: self.find(False))
        B(top, "▲", lambda: self.find(False), 3, tip="Find previous  (Shift+Enter)").pack(side=tk.LEFT)
        B(top, "▼", lambda: self.find(True), 3, tip="Find next  (Enter / F3)").pack(side=tk.LEFT)

        tools = ttk.Frame(self)
        tools.pack(fill=tk.X, padx=6, pady=(0, 4))
        for key, label in TOOLS:
            rb = ttk.Radiobutton(tools, text=label, value=key, variable=self.tool_var,
                                 style="Toolbutton", command=lambda k=key: self.set_tool(k))
            rb.pack(side=tk.LEFT, padx=1)
            ToolTip(rb, HINTS.get(key, label))
        ttk.Separator(tools, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=6)
        B(tools, "⟲ Rotate", lambda: self.rotate_page(-90)).pack(side=tk.LEFT, padx=1)
        B(tools, "Rotate ⟳", lambda: self.rotate_page(90)).pack(side=tk.LEFT, padx=1)
        B(tools, "+ Blank", self.insert_blank).pack(side=tk.LEFT, padx=1)
        B(tools, "Delete Page", self.delete_page).pack(side=tk.LEFT, padx=1)

    def _build_body(self):
        bar = ttk.Frame(self, relief=tk.SUNKEN)
        bar.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Label(bar, textvariable=self.status_var, anchor="w").pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=6, pady=2)
        ttk.Label(bar, textvariable=self.docinfo_var, anchor="e",
                  foreground="#666666").pack(side=tk.RIGHT, padx=8)
        pw = ttk.Panedwindow(self, orient=tk.HORIZONTAL)
        pw.pack(fill=tk.BOTH, expand=True)

        side = ttk.Frame(pw, width=190)
        self.thumb = tk.Canvas(side, background="#e3e7ec", highlightthickness=0, width=180)
        tsb = ttk.Scrollbar(side, orient=tk.VERTICAL, command=self.thumb.yview)
        self.thumb.configure(yscrollcommand=tsb.set)
        self.thumb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tsb.pack(side=tk.RIGHT, fill=tk.Y)
        pw.add(side, weight=0)

        center = ttk.Frame(pw)
        self.canvas = tk.Canvas(center, background="#505050", highlightthickness=0)
        vb = ttk.Scrollbar(center, orient=tk.VERTICAL, command=self.canvas.yview)
        hb = ttk.Scrollbar(center, orient=tk.HORIZONTAL, command=self.canvas.xview)
        self.canvas.configure(xscrollcommand=hb.set, yscrollcommand=vb.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        vb.grid(row=0, column=1, sticky="ns")
        hb.grid(row=1, column=0, sticky="ew")
        center.rowconfigure(0, weight=1)
        center.columnconfigure(0, weight=1)
        pw.add(center, weight=1)

        insp = ttk.Frame(pw, width=240)
        pw.add(insp, weight=0)
        self._build_inspector(insp)

    def _build_inspector(self, f):
        pad = dict(padx=10, anchor="w")
        ttk.Label(f, text="Properties", font=("Segoe UI", 12, "bold")).pack(pady=(10, 6), **pad)

        ttk.Label(f, text="Font").pack(**pad)
        cb = ttk.Combobox(f, textvariable=self.family_var, values=list(FAMILIES), state="readonly", width=16)
        cb.pack(pady=2, **pad)
        cb.bind("<<ComboboxSelected>>", self.on_style)

        row = ttk.Frame(f)
        row.pack(fill=tk.X, padx=10, pady=4)
        ttk.Label(row, text="Size").pack(side=tk.LEFT)
        sp = ttk.Spinbox(row, from_=4, to=200, increment=0.5, textvariable=self.size_var, width=6,
                         command=self.on_style)
        sp.pack(side=tk.LEFT, padx=6)
        sp.bind("<Return>", self.on_style)
        sp.bind("<FocusOut>", self.on_style)

        row = ttk.Frame(f)
        row.pack(fill=tk.X, padx=10)
        ttk.Checkbutton(row, text="Bold", variable=self.bold_var, command=self.on_style).pack(side=tk.LEFT)
        ttk.Checkbutton(row, text="Italic", variable=self.italic_var, command=self.on_style).pack(side=tk.LEFT, padx=8)

        ttk.Separator(f).pack(fill=tk.X, padx=10, pady=8)
        row = ttk.Frame(f)
        row.pack(fill=tk.X, padx=10, pady=2)
        ttk.Button(row, text="Colour", width=9, command=lambda: self.pick_color("color")).pack(side=tk.LEFT)
        self.sw_color = tk.Label(row, width=4, bg=hex_color(self.color), relief=tk.SUNKEN, cursor="hand2")
        self.sw_color.pack(side=tk.LEFT, padx=6)
        self.sw_color.bind("<Button-1>", lambda e: self.pick_color("color"))
        row = ttk.Frame(f)
        row.pack(fill=tk.X, padx=10, pady=2)
        ttk.Button(row, text="Fill", width=9, command=lambda: self.pick_color("fill")).pack(side=tk.LEFT)
        self.sw_fill = tk.Label(row, width=4, bg=hex_color(self.fill), relief=tk.SUNKEN, cursor="hand2")
        self.sw_fill.pack(side=tk.LEFT, padx=6)
        self.sw_fill.bind("<Button-1>", lambda e: self.pick_color("fill"))
        ttk.Checkbutton(row, text="On", variable=self.fill_on, command=self.on_style).pack(side=tk.LEFT)

        row = ttk.Frame(f)
        row.pack(fill=tk.X, padx=10, pady=6)
        ttk.Label(row, text="Line width").pack(side=tk.LEFT)
        sw = ttk.Spinbox(row, from_=0, to=30, increment=0.5, textvariable=self.width_var, width=5,
                         command=self.on_style)
        sw.pack(side=tk.LEFT, padx=6)
        sw.bind("<Return>", self.on_style)
        sw.bind("<FocusOut>", self.on_style)

        ttk.Label(f, text="Opacity").pack(**pad)
        sc = ttk.Scale(f, from_=0.1, to=1.0, variable=self.opacity_var, orient=tk.HORIZONTAL)
        sc.pack(fill=tk.X, padx=10, pady=2)
        sc.bind("<ButtonRelease-1>", self.on_style)

        ttk.Separator(f).pack(fill=tk.X, padx=10, pady=8)
        ttk.Label(f, text="Arrange", font=("Segoe UI", 10, "bold")).pack(**pad)
        row = ttk.Frame(f)
        row.pack(fill=tk.X, padx=10, pady=3)
        ttk.Button(row, text="Front", width=7, command=lambda: self.z_order(True)).pack(side=tk.LEFT)
        ttk.Button(row, text="Back", width=7, command=lambda: self.z_order(False)).pack(side=tk.LEFT, padx=4)
        row = ttk.Frame(f)
        row.pack(fill=tk.X, padx=10, pady=3)
        ttk.Button(row, text="Duplicate", width=9, command=self.duplicate).pack(side=tk.LEFT)
        ttk.Button(row, text="Delete", width=7, command=self.delete_selected).pack(side=tk.LEFT, padx=4)

        ttk.Separator(f).pack(fill=tk.X, padx=10, pady=8)
        self.hint = ttk.Label(f, text=HINTS["select"], wraplength=210, justify=tk.LEFT)
        self.hint.pack(**pad)
        ttk.Label(f, text="\nThe original PDF is never overwritten.\nSave As writes a new file.",
                  wraplength=210, justify=tk.LEFT, foreground="#555").pack(**pad)

    def _bind_events(self):
        g = self._guard
        self.bind("<Control-o>", lambda e: self.open_dialog())
        self.bind("<Control-s>", lambda e: self.save())
        self.bind("<Control-S>", lambda e: self.save_as())
        self.bind("<Control-f>", lambda e: self.focus_search())
        self.bind("<Control-h>", lambda e: self.find_replace())
        self.bind("<Control-g>", lambda e: self.goto_dialog())
        self.bind("<F3>", lambda e: self.find(True))
        self.bind("<Shift-F3>", lambda e: self.find(False))
        for k in ("<Control-plus>", "<Control-equal>"):
            self.bind(k, lambda e: self.set_zoom(self.zoom * 1.2))
        self.bind("<Control-minus>", lambda e: self.set_zoom(self.zoom / 1.2))
        self.bind("<Control-Key-1>", lambda e: self.set_zoom(1.0))
        self.bind("<Control-Key-2>", lambda e: self.fit_width())
        self.bind("<Control-Key-3>", lambda e: self.fit_page())
        self.bind("<Control-z>", g(self.undo))
        self.bind("<Control-y>", g(self.redo))
        self.bind("<Control-Z>", g(self.redo))
        self.bind("<Control-c>", g(self.copy_selected))
        self.bind("<Control-v>", g(self.paste))
        self.bind("<Control-d>", g(self.duplicate))
        self.bind("<Delete>", g(self.delete_selected))
        self.bind("<BackSpace>", g(self.delete_selected))
        self.bind("<Escape>", self._escape)
        self.bind("<Prior>", g(self.prev_page))
        self.bind("<Next>", g(self.next_page))
        self.bind("<Home>", g(lambda: self.doc and self.goto(0)))
        self.bind("<End>", g(lambda: self.doc and self.goto(self.n_pages() - 1)))
        for key, (dx, dy) in {"Left": (-1, 0), "Right": (1, 0), "Up": (0, -1), "Down": (0, 1)}.items():
            self.bind(f"<{key}>", g(lambda dx=dx, dy=dy: self.nudge(dx, dy)))
            self.bind(f"<Shift-{key}>", g(lambda dx=dx, dy=dy: self.nudge(dx * 10, dy * 10)))

        c = self.canvas
        c.bind("<Button-1>", self.on_down)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_up)
        c.bind("<Double-Button-1>", self.on_double)
        c.bind("<Motion>", self.on_move)
        c.bind("<Configure>", self.on_resize)
        c.bind("<MouseWheel>", self.on_wheel)
        c.bind("<Button-4>", lambda e: self.on_wheel(e, 1))
        c.bind("<Button-5>", lambda e: self.on_wheel(e, -1))
        if sys.platform == "darwin":
            c.bind("<Button-2>", self.on_context)
            c.bind("<Control-Button-1>", self.on_context)
        else:
            c.bind("<Button-3>", self.on_context)
        t = self.thumb
        t.bind("<MouseWheel>", lambda e: t.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        t.bind("<Button-4>", lambda e: t.yview_scroll(-1, "units"))
        t.bind("<Button-5>", lambda e: t.yview_scroll(1, "units"))

    def _guard(self, fn):
        """Run global shortcuts only when the user is not typing in a text widget."""
        def wrapper(e=None):
            w = self.focus_get()
            if isinstance(w, (tk.Text, tk.Entry, ttk.Entry, ttk.Spinbox, ttk.Combobox)):
                return None
            fn()
            return "break"
        return wrapper

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _int(s, d=1):
        try:
            return int(float(s))
        except Exception:
            return d

    @staticmethod
    def _float(s, d):
        try:
            return float(s)
        except Exception:
            return d

    def set_status(self, t):
        self.status_var.set(t)

    def update_title(self):
        n = os.path.basename(self.pdf_path) if self.pdf_path else ""
        self.title(f"{'* ' if self.modified else ''}{n + ' - ' if n else ''}{APP_NAME}")

    def n_pages(self):
        return self.doc.page_count if self.doc else 0

    def editable(self):
        return bool(self.doc) and self.doc[self.page_index].rotation == 0

    def spans_for(self, p) -> List[TextSpan]:
        if p not in self.spans:
            self.spans[p] = self.engine.extract_spans(self.doc[p], p)
        return self.spans[p]

    def page_has_edits(self, p) -> bool:
        return any(s.edited for s in self.spans.get(p, [])) or any(o.page == p for o in self.objs)

    def p2c(self, x, y):
        return self.origin[0] + x * self.scale, self.origin[1] + y * self.scale

    def c2p(self, x, y):
        return (x - self.origin[0]) / self.scale, (y - self.origin[1]) / self.scale

    def cxy(self, e):
        return self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)

    # -------------------------------------------------------------- history
    def snapshot(self) -> Snap:
        return Snap(self.pdf_bytes, {p: [s.clone() for s in v] for p, v in self.spans.items()},
                    [o.clone() for o in self.objs], self.page_index)

    def _push(self, snap: Snap):
        self.undo_stack.append(snap)
        if len(self.undo_stack) > MAX_HISTORY:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def push_undo(self):
        self._push(self.snapshot())

    def restore(self, snap: Snap):
        self.close_editor(False)
        changed_bytes = snap.data is not self.pdf_bytes
        if changed_bytes:
            self.open_bytes(snap.data)
        self.spans = {p: [s.clone() for s in v] for p, v in snap.spans.items()}
        self.objs = [o.clone() for o in snap.objs]
        self.sel_span = self.sel_obj = None
        self.version += 1
        self.modified = True
        self.update_title()
        self.goto(min(snap.page, self.n_pages() - 1), force=True)
        if changed_bytes:
            self.build_thumbs()

    def undo(self):
        self.close_editor(True)
        if not self.undo_stack:
            return
        self.redo_stack.append(self.snapshot())
        self.restore(self.undo_stack.pop())

    def redo(self):
        self.close_editor(True)
        if not self.redo_stack:
            return
        self.undo_stack.append(self.snapshot())
        self.restore(self.redo_stack.pop())

    def changed(self):
        self.version += 1
        self.modified = True
        self.update_title()
        self.request_render(0)

    # ------------------------------------------------------- open / load
    def open_dialog(self):
        if not self.confirm_discard():
            return
        p = filedialog.askopenfilename(title="Open PDF", filetypes=[("PDF files", "*.pdf"), ("All", "*.*")])
        if p:
            self.load_path(p)

    def confirm_discard(self) -> bool:
        if not self.modified:
            return True
        a = messagebox.askyesnocancel("Unsaved changes", "Save your changes first?")
        if a is None:
            return False
        if a:
            return self.save_as()
        return True

    def load_path(self, path):
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            data = open(path, "rb").read()
            doc = fitz.open(stream=data, filetype="pdf")
            if doc.needs_pass:
                ok = False
                for _ in range(3):
                    pw = simpledialog.askstring("Password", "This PDF is password protected.\nPassword:", show="*")
                    if pw is None:
                        doc.close()
                        return
                    if doc.authenticate(pw):
                        ok = True
                        break
                if not ok:
                    raise ValueError("Wrong password.")
                data = doc.tobytes(encryption=fitz.PDF_ENCRYPT_NONE)
            doc.close()
            self.open_bytes(data)
            if self.doc.page_count == 0:
                raise ValueError("The PDF has no pages.")
        except Exception as ex:
            messagebox.showerror("Open error", f"{type(ex).__name__}: {ex}")
            return
        finally:
            self.config(cursor="")
        self.pdf_path, self.save_path = path, None
        self.spans, self.objs = {}, []
        self.sel_span = self.sel_obj = None
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.hits, self.hit_i, self.last_query = [], -1, ""
        self._search_gen += 1
        self._searching = False
        self.modified = False
        self.update_title()
        self.page_index = 0
        self.build_thumbs()
        self.set_zoom(1.0, render=False)
        self.fit_width()
        self.set_status(f"Opened {os.path.basename(path)} - {self.n_pages()} page(s).")
        self.docinfo_var.set(f"{os.path.basename(path)}  •  {self.n_pages()} page(s)")

    def open_bytes(self, data: bytes):
        self._drop_tmp()
        if self.doc:
            try:
                self.doc.close()
            except Exception:
                pass
        self.pdf_bytes = data
        self.doc = fitz.open(stream=data, filetype="pdf")
        self.total_var.set(f"/ {self.doc.page_count}")
        self.docinfo_var.set(f"{self.doc.page_count} page(s)")

    def _drop_tmp(self):
        if self._tmp:
            try:
                self._tmp[1].close()
            except Exception:
                pass
            self._tmp = None

    # ------------------------------------------------------------ rendering
    def _draw_welcome(self):
        """Friendly empty state shown before any PDF is opened (v1.1)."""
        c = self.canvas
        try:
            if not c.winfo_exists():
                return
        except Exception:
            return
        c.delete("all")
        w, h = max(c.winfo_width(), 300), max(c.winfo_height(), 200)
        cx, cy = w // 2, h // 2
        c.create_text(cx, cy - 48, text="Real-Time PDF Editor", fill="#dfe6ee",
                      font=("Segoe UI", 22, "bold"))
        c.create_text(cx, cy - 8, text="Open a PDF to begin  —  Ctrl+O", fill="#9fb4c8",
                      font=("Segoe UI", 12))
        c.create_text(cx, cy + 22,
                      text="Edit text in place · draw · highlight · redact · your original file is never overwritten",
                      fill="#7e93a8", font=("Segoe UI", 10))
        c.create_text(cx, cy + 54, text=f"v{__version__}", fill="#66798c",
                      font=("Segoe UI", 9))

    def _after_resize(self):
        if self.page_img:
            self.place_page()
        elif not self.doc:
            self._draw_welcome()

    def render_doc_page(self, p):
        """Page with all edits applied - the same code path used for saving."""
        if not self.page_has_edits(p):
            return self.doc[p]
        key = (p, self.version)
        if self._tmp and self._tmp[0] == key:
            return self._tmp[1][0]
        self._drop_tmp()
        tmp = fitz.open()
        tmp.insert_pdf(self.doc, from_page=p, to_page=p)
        self.engine.apply_page(tmp[0], p, self.spans.get(p, []), [o for o in self.objs if o.page == p])
        self._tmp = (key, tmp)
        return tmp[0]

    def request_render(self, delay=30):
        if self._rj:
            self.after_cancel(self._rj)
        self._rj = self.after(delay, self._do_render)

    def _do_render(self):
        self._rj = None
        self.render()

    def render(self):
        if not self.doc:
            self._draw_welcome()
            return
        self.close_editor(True)
        try:
            page = self.render_doc_page(self.page_index)
            s = self.scale
            # Show a busy cursor on very large renders so the app never *looks* frozen.
            big = s * s * page.rect.width * page.rect.height > 9_000_000
            if big:
                self.config(cursor="watch")
                self.update_idletasks()
            pix = page.get_pixmap(matrix=fitz.Matrix(s, s), alpha=False)
            self.page_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            if big:
                self.config(cursor="")
        except Exception as ex:
            messagebox.showerror("Render error", f"{type(ex).__name__}: {ex}")
            return
        self.photo = ImageTk.PhotoImage(self.page_img)
        self.place_page()
        if self.page_has_edits(self.page_index):
            self.update_thumb(self.page_index, self.page_img)
        self.set_status(HINTS.get(self.tool_var.get(), "Ready."))

    def place_page(self):
        if not self.page_img:
            return
        self.close_editor(True)
        w, h = self.page_img.size
        cw = max(self.canvas.winfo_width(), 100)
        sr_w = max(cw, w + 2 * MARGIN)
        sr_h = h + 2 * MARGIN
        ox, oy = (sr_w - w) // 2, MARGIN
        self.origin = (ox, oy)
        c = self.canvas
        c.delete("all")
        c.create_rectangle(ox + 4, oy + 4, ox + w + 4, oy + h + 4, fill="#2a2a2a", outline="", tags="shadow")
        c.create_image(ox, oy, image=self.photo, anchor=tk.NW, tags="page")
        c.configure(scrollregion=(0, 0, sr_w, sr_h))
        if self._keep_view:
            cx, cy = self._keep_view
            self._keep_view = None
            ch = max(c.winfo_height(), 100)
            c.xview_moveto(max(0, cx - min(1, cw / sr_w) / 2))
            c.yview_moveto(max(0, cy - min(1, ch / sr_h) / 2))
        self.draw_overlay()

    def on_resize(self, _e=None):
        if self._resize_job:
            self.after_cancel(self._resize_job)
        self._resize_job = self.after(120, self._after_resize)

    # ---------------------------------------------------------- thumbnails
    def build_thumbs(self):
        t = self.thumb
        t.delete("all")
        self.thumb_refs.clear()
        self.thumb_items.clear()
        self.thumb_pos = []
        self.thumb_queue = []
        self._thumb_h = 0
        self._thumb_gen += 1
        gen = self._thumb_gen
        if not self.doc:
            return
        # v1.1 responsiveness: placeholders are created in small batches so that
        # opening a 500-page PDF no longer freezes the sidebar for seconds.
        self._thumb_next = 0
        self._thumb_y = 10
        self.after(0, lambda: self._thumb_build_step(gen))

    def _thumb_build_step(self, gen):
        if gen != self._thumb_gen or not self.doc:
            return
        t = self.thumb
        end = min(self.n_pages(), self._thumb_next + 60)
        for p in range(self._thumb_next, end):
            r = self.doc[p].rect
            h = max(20, int(THUMB_W * r.height / max(r.width, 1)))
            y = self._thumb_y
            t.create_rectangle(10, y, THUMB_W + 10, y + h, fill="white", outline="#999", width=1,
                               tags=("thr", f"th{p}", f"thr{p}"))
            t.create_text(THUMB_W / 2 + 10, y + h + 11, text=str(p + 1), tags=f"th{p}")
            t.tag_bind(f"th{p}", "<Button-1>", lambda e, p=p: self.goto(p))
            self.thumb_pos.append((y, h))
            self._thumb_y = y + h + 28
        self._thumb_next = end
        self._thumb_h = self._thumb_y
        t.configure(scrollregion=(0, 0, THUMB_W + 20, self._thumb_y))
        if end < self.n_pages():
            self.after(0, lambda: self._thumb_build_step(gen))
            return
        # Nearest pages first, so the page you're viewing fills in immediately.
        self.thumb_queue = sorted(range(self.n_pages()), key=lambda p: abs(p - self.page_index))
        self.after(10, lambda: self._thumb_step(gen))
        self.mark_thumb()

    def _thumb_step(self, gen=None):
        if gen is None:
            gen = self._thumb_gen
        if gen != self._thumb_gen or not self.thumb_queue or not self.doc:
            return
        p = self.thumb_queue.pop(0)
        try:
            if p not in self.thumb_refs and p < self.n_pages():
                page = self.doc[p]
                s = THUMB_W / page.rect.width
                pix = page.get_pixmap(matrix=fitz.Matrix(s, s), alpha=False)
                self.update_thumb(p, Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        except Exception:
            pass
        self.after(4, lambda: self._thumb_step(gen))

    def update_thumb(self, p, img: Image.Image):
        if p >= len(self.thumb_pos):
            return
        y, h = self.thumb_pos[p]
        im = img.copy()
        im.thumbnail((THUMB_W, h), Image.Resampling.BILINEAR)
        ph = ImageTk.PhotoImage(im)
        self.thumb_refs[p] = ph
        if p in self.thumb_items:
            self.thumb.delete(self.thumb_items[p])
        self.thumb_items[p] = self.thumb.create_image(10, y, image=ph, anchor=tk.NW, tags=f"th{p}")
        self.mark_thumb()

    def mark_thumb(self):
        try:
            self.thumb.itemconfigure("thr", outline="#999", width=1)
            self.thumb.itemconfigure(f"thr{self.page_index}", outline="#1677ff", width=3)
            self.thumb.tag_raise(f"thr{self.page_index}")
        except Exception:
            pass  # placeholder for this page may not exist yet (chunked build)
        if self.page_index < len(self.thumb_pos):
            y, h = self.thumb_pos[self.page_index]
            tot = max(1, getattr(self, "_thumb_h", 0))  # cached — no O(n) bbox("all") scan
            v0, v1 = self.thumb.yview()
            if y / tot < v0 or (y + h) / tot > v1:
                self.thumb.yview_moveto(max(0, (y - 10) / tot))

    # ---------------------------------------------------------- navigation
    def goto(self, p, force=False):
        if not self.doc:
            return
        p = max(0, min(self.n_pages() - 1, int(p)))
        if p == self.page_index and not force:
            self.page_var.set(str(p + 1))
            return
        self.close_editor(True)
        self.page_index = p
        self.sel_span = self.sel_obj = None
        self.page_var.set(str(p + 1))
        self.mark_thumb()
        if len(self.thumb_queue) > 20:  # keep rendering nearest-to-view thumbs first
            self.thumb_queue.sort(key=lambda q: abs(q - p))
        self.render()
        self.canvas.yview_moveto(0)
        if not self.editable():
            self.set_status("This page has a rotation: rotate it back to 0° to edit its text or add objects.")

    def prev_page(self):
        self.goto(self.page_index - 1)

    def next_page(self):
        self.goto(self.page_index + 1)

    def goto_dialog(self):
        if self.doc:
            n = simpledialog.askinteger("Go to page", f"Page (1-{self.n_pages()}):",
                                        minvalue=1, maxvalue=self.n_pages())
            if n:
                self.goto(n - 1)

    def set_zoom(self, z, render=True):
        z = max(MIN_ZOOM, min(MAX_ZOOM, z))
        if self.doc and self.canvas.winfo_width() > 1:
            self._keep_view = (sum(self.canvas.xview()) / 2, sum(self.canvas.yview()) / 2)
        self.zoom = z
        self.scale = z * self.px
        self.zoom_var.set(f"{round(z * 100)}%")
        if render and self.doc:
            self.request_render(40)

    def _zoom_from_entry(self, _e=None):
        v = self._float(self.zoom_var.get().replace("%", ""), 100) / 100
        self.set_zoom(v)

    def fit_width(self):
        if self.doc:
            avail = max(200, self.canvas.winfo_width() - 2 * MARGIN - 6)
            self.set_zoom(avail / (self.doc[self.page_index].rect.width * self.px))

    def fit_page(self):
        if self.doc:
            r = self.doc[self.page_index].rect
            aw = max(200, self.canvas.winfo_width() - 2 * MARGIN - 6)
            ah = max(200, self.canvas.winfo_height() - 2 * MARGIN)
            self.set_zoom(min(aw / (r.width * self.px), ah / (r.height * self.px)))

    def on_wheel(self, e, d=None):
        if d is None:
            d = 1 if e.delta > 0 else -1
        if e.state & 0x4:
            self.set_zoom(self.zoom * (1.1 if d > 0 else 1 / 1.1))
            return "break"
        if e.state & 0x1:
            self.canvas.xview_scroll(-d * 3, "units")
            return "break"
        y0, y1 = self.canvas.yview()
        now = time.time()
        at_end = (d < 0 and y1 >= 0.999) or (d > 0 and y0 <= 0.001)
        if at_end and now - self._last_scroll > 0.3:
            if d < 0 and self.page_index < self.n_pages() - 1:
                self.goto(self.page_index + 1)
                self._last_scroll = now
                return "break"
            if d > 0 and self.page_index > 0:
                self.goto(self.page_index - 1)
                self.canvas.yview_moveto(1.0)
                self._last_scroll = now
                return "break"
        if not at_end:
            self._last_scroll = now
        self.canvas.yview_scroll(-d * 3, "units")
        return "break"

    # -------------------------------------------------------------- tools
    def set_tool(self, tool):
        self.close_editor(True)
        self.tool_var.set(tool)
        self.hint.config(text=HINTS.get(tool, ""))
        self.set_status(HINTS.get(tool, ""))
        self.canvas.configure(cursor="arrow" if tool == "select" else ("xterm" if tool == "text" else "crosshair"))
        if tool != "select":
            self.sel_span = self.sel_obj = None
            self.draw_overlay()

    def _escape(self, _e=None):
        if self.editor:
            self.close_editor(False)
        else:
            self.sel_span = self.sel_obj = None
            self.set_tool("select")

    # ------------------------------------------------------ hit testing
    def find_span_at(self, px, py):
        if not self.editable():
            return None
        pt = fitz.Point(px, py)
        tol = 2 / self.scale
        for s in reversed(self.spans_for(self.page_index)):
            if not s.text.strip():
                continue
            r = fitz.Rect(s.rect.x0 - tol, s.rect.y0 - tol, s.rect.x1 + tol, s.rect.y1 + tol)
            if r.contains(pt):
                return s
        return None

    @staticmethod
    def _seg_dist(p, a, b):
        ax, ay, bx, by = a[0], a[1], b[0], b[1]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = 0 if L == 0 else max(0, min(1, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L))
        return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))

    def find_obj_at(self, px, py):
        tol = 5 / self.scale
        for o in reversed(self.objs):
            if o.page != self.page_index:
                continue
            if o.kind in ("line", "arrow", "ink"):
                if any(self._seg_dist((px, py), a, b) <= tol + o.width / 2
                       for a, b in zip(o.pts, o.pts[1:])):
                    return o
            else:
                b = o.bounds()
                if fitz.Rect(b.x0 - tol, b.y0 - tol, b.x1 + tol, b.y1 + tol).contains(fitz.Point(px, py)):
                    return o
        return None

    def handles(self, o: Obj):
        if o.kind in ("line", "arrow") and len(o.pts) >= 2:
            return {"p0": o.pts[0], "p1": o.pts[1]}
        if o.kind == "text" and o.rect:
            r = o.rect
            return {"w": (r.x0, (r.y0 + r.y1) / 2), "e": (r.x1, (r.y0 + r.y1) / 2)}
        if o.kind in SHAPE_HANDLE and o.rect:
            return {"se": (o.rect.x1, o.rect.y1)}
        return {}

    def handle_at(self, o: Obj, cx, cy):
        for name, (hx, hy) in self.handles(o).items():
            sx, sy = self.p2c(hx, hy)
            if abs(sx - cx) <= 7 and abs(sy - cy) <= 7:
                return name
        return None

    # -------------------------------------------------------------- mouse
    def on_down(self, e):
        if not self.doc:
            return
        self.canvas.focus_set()
        self.close_editor(True)
        cx, cy = self.cxy(e)
        px, py = self.c2p(cx, cy)
        t = self.tool_var.get()
        if t == "select":
            self._select_down(cx, cy, px, py)
            return
        if not self.editable():
            self.set_status("Rotate this page back to 0° before adding objects.")
            return
        if t == "text":
            o = Obj(kind="text", page=self.page_index, rect=fitz.Rect(px, py, px + 20, py + 20),
                    family=FAMILIES[self.family_var.get()], size=self._float(self.size_var.get(), 14),
                    bold=self.bold_var.get(), italic=self.italic_var.get(), color=self.color,
                    opacity=self.opacity_var.get())
            self.start_editor(o, "new")
        elif t == "note":
            txt = simpledialog.askstring("Sticky note", "Note text:")
            if txt:
                self.add_obj(Obj(kind="note", page=self.page_index, text=txt, color=(1, 0.85, 0),
                                 rect=fitz.Rect(px, py, px + 18, py + 18)))
                self.set_tool("select")
        elif t == "image":
            self.add_image(px, py)
        else:
            self.drag = dict(mode="create", tool=t, start=(px, py), pts=[(px, py)])

    def _select_down(self, cx, cy, px, py):
        if self.sel_obj and self.sel_obj.page == self.page_index:
            h = self.handle_at(self.sel_obj, cx, cy)
            if h:
                self.drag = dict(mode=h, obj=self.sel_obj, orig=self.sel_obj.clone(),
                                 snap=self.snapshot(), moved=False, start=(px, py))
                return
        o = self.find_obj_at(px, py)
        if o:
            self.sel_obj, self.sel_span = o, None
            self.load_style(o)
            self.drag = dict(mode="move", obj=o, orig=o.clone(), snap=self.snapshot(),
                             moved=False, start=(px, py))
            self.draw_overlay()
            return
        s = self.find_span_at(px, py)
        if s:
            self.sel_span, self.sel_obj = s, None
            self.load_style(s)
            self.draw_overlay()
            # press = maybe drag (move) ; release without moving = edit
            self.drag = dict(mode="spanmove", span=s, orig=s.clone(), snap=self.snapshot(),
                             moved=False, start=(px, py))
            return
        if self.sel_span or self.sel_obj:
            self.sel_span = self.sel_obj = None
            self.draw_overlay()
        if not self.editable():
            self.set_status("This page is rotated - text editing is disabled here.")

    def on_drag(self, e):
        d = self.drag
        if not d:
            return
        cx, cy = self.cxy(e)
        px, py = self.c2p(cx, cy)
        m = d["mode"]
        c = self.canvas
        if m == "create":
            t = d["tool"]
            c.delete("tmp")
            sx, sy = self.p2c(*d["start"])
            if t == "ink":
                last = d["pts"][-1]
                if math.hypot(px - last[0], py - last[1]) * self.scale > 1.5:
                    d["pts"].append((px, py))
                flat = [v for p in d["pts"] for v in self.p2c(*p)]
                if len(flat) >= 4:
                    c.create_line(*flat, fill="#00a2ff", width=2, tags="tmp", smooth=True)
            elif t in ("line", "arrow"):
                c.create_line(sx, sy, cx, cy, fill="#00a2ff", width=2, tags="tmp",
                              arrow=tk.LAST if t == "arrow" else None)
            elif t == "ellipse":
                c.create_oval(sx, sy, cx, cy, outline="#00a2ff", width=2, tags="tmp")
            else:
                col = {"redact": "#000000", "whiteout": "#ffffff"}.get(t, "#00a2ff")
                c.create_rectangle(sx, sy, cx, cy, outline=col, width=2, dash=(4, 3), tags="tmp")
            return
        dx, dy = px - d["start"][0], py - d["start"][1]
        if not d["moved"] and math.hypot(dx, dy) * self.scale < 3:
            return
        d["moved"] = True
        if m == "spanmove":
            s, so = d["span"], d["orig"]
            s.ox, s.oy = so.ox + dx, so.oy + dy
            r = so.rect
            s.rect = fitz.Rect(r.x0 + dx, r.y0 + dy, r.x1 + dx, r.y1 + dy)
            s.edited = True
            self.draw_overlay()
            return
        o = d["obj"]
        o.assign_geom(d["orig"])
        if m == "move":
            o.translate(dx, dy)
        elif m in ("w", "e") and o.kind == "text":
            r = d["orig"].rect
            o.fixed_w = True
            if m == "e":
                o.rect = fitz.Rect(r.x0, r.y0, max(r.x0 + 12, px), r.y1)
            else:
                o.rect = fitz.Rect(min(px, r.x1 - 12), r.y0, r.x1, r.y1)
            self.engine.layout_text(o)
        elif m == "se":
            r = d["orig"].rect
            w = max(4.0, px - r.x0)
            h = max(4.0, py - r.y0)
            if o.kind == "image":
                h = w * r.height / max(r.width, 1e-6)
            o.rect = fitz.Rect(r.x0, r.y0, r.x0 + w, r.y0 + h)
        elif m in ("p0", "p1"):
            i = 0 if m == "p0" else 1
            o.pts[i] = (px, py)
        self.draw_overlay()

    def on_up(self, e):
        d = self.drag
        self.drag = None
        self.canvas.delete("tmp")
        if not d:
            return
        if d["mode"] == "spanmove":
            if d["moved"]:
                self._push(d["snap"])
                self.changed()
            else:
                self.start_editor(d["span"], "span")
            return
        if d["mode"] != "create":
            if d["moved"]:
                self._push(d["snap"])
                self.changed()
            return
        px, py = self.c2p(*self.cxy(e))
        sx, sy = d["start"]
        t = d["tool"]
        pg = self.page_index
        rect = fitz.Rect(min(sx, px), min(sy, py), max(sx, px), max(sy, py))
        fill = self.fill if self.fill_on.get() else None
        w = self._float(self.width_var.get(), 1.5)
        op = self.opacity_var.get()
        if t in ("line", "arrow"):
            if math.hypot(px - sx, py - sy) < 3:
                return
            self.add_obj(Obj(kind=t, page=pg, pts=[(sx, sy), (px, py)], color=self.color,
                             width=max(w, 0.5), opacity=op), keep_tool=True)
        elif t == "ink":
            if len(d["pts"]) >= 2:
                self.add_obj(Obj(kind="ink", page=pg, pts=d["pts"], color=self.color,
                                 width=max(w, 0.5), opacity=op), keep_tool=True)
        elif rect.width >= 3 and rect.height >= 3:
            if t in ("rect", "ellipse"):
                o = Obj(kind=t, page=pg, rect=rect, color=self.color, fill=fill, width=w, opacity=op)
            elif t == "whiteout":
                o = Obj(kind="rect", page=pg, rect=rect, color=None, fill=(1, 1, 1), width=0)
            elif t == "redact":
                o = Obj(kind="redact", page=pg, rect=rect, color=(0, 0, 0))
            else:
                col = (1, 0.92, 0.1) if t == "highlight" else self.color
                o = Obj(kind=t, page=pg, rect=rect, color=col, opacity=1.0,
                        quads=self.engine.snap_words(self.doc[pg], rect))
            self.add_obj(o, keep_tool=True)

    def add_obj(self, o: Obj, keep_tool=False):
        self.push_undo()
        self.objs.append(o)
        self.sel_obj, self.sel_span = o, None
        self.changed()

    def add_image(self, px, py):
        path = filedialog.askopenfilename(title="Insert image", filetypes=[
            ("Images", "*.png *.jpg *.jpeg *.bmp *.webp *.gif *.tif *.tiff"), ("All", "*.*")])
        if not path:
            return
        try:
            with Image.open(path) as im:
                wpx, hpx = im.size
            w = min(250.0, float(wpx))
            h = w * hpx / max(wpx, 1)
            pr = self.doc[self.page_index].rect
            x = min(px, pr.width - w)
            y = min(py, pr.height - h)
            self.add_obj(Obj(kind="image", page=self.page_index, path=path,
                             rect=fitz.Rect(max(0, x), max(0, y), max(0, x) + w, max(0, y) + h)))
            self.set_tool("select")
        except Exception as ex:
            messagebox.showerror("Image error", str(ex))

    def on_double(self, e):
        if not self.doc or self.tool_var.get() != "select":
            return
        px, py = self.c2p(*self.cxy(e))
        o = self.find_obj_at(px, py)
        if o and o.kind in ("text", "note"):
            if o.kind == "note":
                txt = simpledialog.askstring("Sticky note", "Note text:", initialvalue=o.text)
                if txt is not None:
                    self.push_undo()
                    o.text = txt
                    self.changed()
            else:
                self.start_editor(o, "text")

    def on_move(self, e):
        # v1.1 responsiveness: hit-testing on *every* <Motion> event is expensive on
        # dense pages, so coalesce motion events to one hover check every ~25 ms.
        if self.drag or not self.doc:
            return
        self._hover_xy = (e.x, e.y)
        if self._hover_job:
            return
        self._hover_job = self.after(25, self._hover_tick)

    def _hover_tick(self):
        self._hover_job = None
        if self._hover_xy is None or self.drag or not self.doc:
            return
        x, y = self._hover_xy
        self._hover_xy = None

        class _E:
            pass

        ev = _E()
        ev.x, ev.y = x, y
        self._hover_body(ev)

    def _hover_body(self, e):
        self.canvas.delete("hov")
        if self.tool_var.get() != "select":
            return
        cx, cy = self.cxy(e)
        px, py = self.c2p(cx, cy)
        if self.sel_obj and self.handle_at(self.sel_obj, cx, cy):
            self.canvas.configure(cursor="sizing")
            return
        if self.find_obj_at(px, py):
            self.canvas.configure(cursor="fleur")
            return
        s = self.find_span_at(px, py)
        if s:
            self.canvas.configure(cursor="xterm")
            self.set_status("Click to edit this text - drag to move it.")
            x0, y0 = self.p2c(s.rect.x0, s.rect.y0)
            x1, y1 = self.p2c(s.rect.x1, s.rect.y1)
            self.canvas.create_rectangle(x0 - 1, y0 - 1, x1 + 1, y1 + 1, outline="#66aaff",
                                         width=1, tags="hov")
        else:
            self.canvas.configure(cursor="arrow")

    def on_context(self, e):
        if not self.doc:
            return
        px, py = self.c2p(*self.cxy(e))
        o = self.find_obj_at(px, py)
        s = None if o else self.find_span_at(px, py)
        m = tk.Menu(self, tearoff=0)
        if o:
            self.sel_obj, self.sel_span = o, None
            self.load_style(o)
            self.draw_overlay()
            if o.kind == "text":
                m.add_command(label="Edit text", command=lambda: self.start_editor(o, "text"))
            m.add_command(label="Duplicate", command=self.duplicate)
            m.add_command(label="Copy", command=self.copy_selected)
            m.add_command(label="Bring to front", command=lambda: self.z_order(True))
            m.add_command(label="Send to back", command=lambda: self.z_order(False))
            m.add_separator()
            m.add_command(label="Delete", command=self.delete_selected)
        elif s:
            self.sel_span, self.sel_obj = s, None
            self.load_style(s)
            self.draw_overlay()
            m.add_command(label="Edit text", command=lambda: self.start_editor(s, "span"))
            if s.edited:
                m.add_command(label="Restore original text", command=lambda: self.restore_span(s))
            m.add_command(label="Delete text", command=self.delete_selected)
        else:
            self._ctx_pos = (px, py)
            m.add_command(label="Paste here", command=lambda: self.paste(at=(px, py)),
                          state="normal" if self.clip else "disabled")
        m.tk_popup(e.x_root, e.y_root)

    def restore_span(self, s: TextSpan):
        self.push_undo()
        s.text, s.edited, s.restyled = s.original, False, False
        s.rect = fitz.Rect(s.orig_rect)
        s.ox, s.oy = s.oox, s.ooy
        self.changed()

    # ----------------------------------------------------------- overlay
    def draw_overlay(self):
        c = self.canvas
        c.delete("ov")
        if not self.doc or not self.page_img:
            return
        for i, (p, r) in enumerate(self.hits):
            if p != self.page_index:
                continue
            x0, y0 = self.p2c(r.x0, r.y0)
            x1, y1 = self.p2c(r.x1, r.y1)
            cur = i == self.hit_i
            c.create_rectangle(x0 - 1, y0 - 1, x1 + 1, y1 + 1, outline="#ff5500" if cur else "#ffb000",
                               width=3 if cur else 2, tags="ov")
        if self.sel_span and self.sel_span.page == self.page_index:
            r = self.sel_span.rect
            x0, y0 = self.p2c(r.x0, r.y0)
            x1, y1 = self.p2c(r.x1, r.y1)
            c.create_rectangle(x0 - 2, y0 - 2, x1 + 2, y1 + 2, outline="#0a84ff", width=2, tags="ov")
        o = self.sel_obj
        if o and o.page == self.page_index:
            b = o.bounds()
            x0, y0 = self.p2c(b.x0, b.y0)
            x1, y1 = self.p2c(b.x1, b.y1)
            c.create_rectangle(x0, y0, x1, y1, outline="#0a84ff", width=1, dash=(4, 3), tags="ov")
            if self.drag and self.drag.get("moved") and o.kind in ("line", "arrow", "ink"):
                flat = [v for p in o.pts for v in self.p2c(*p)]
                c.create_line(*flat, fill="#0a84ff", width=2, tags="ov")
            for (hx, hy) in self.handles(o).values():
                sx, sy = self.p2c(hx, hy)
                c.create_rectangle(sx - 5, sy - 5, sx + 5, sy + 5, fill="white", outline="#0a84ff",
                                   width=2, tags="ov")

    # ------------------------------------------------------- inline editor
    def sample_bg(self, r: fitz.Rect) -> str:
        img = self.page_img
        if img is None:
            return "#ffffff"
        s = self.scale
        W, H = img.size
        x0, y0, x1, y1 = r.x0 * s, r.y0 * s, r.x1 * s, r.y1 * s
        cy, cx = (y0 + y1) / 2, (x0 + x1) / 2
        pts = [(x0 - 3, cy), (x1 + 3, cy), (x0 - 3, y0 - 2), (x1 + 3, y0 - 2),
               (x0 - 3, y1 + 2), (x1 + 3, y1 + 2), (cx, y0 - 2), (cx, y1 + 2)]
        vals = [img.getpixel((int(x), int(y))) for x, y in pts if 0 <= x < W and 0 <= y < H]
        return "#%02x%02x%02x" % Counter(vals).most_common(1)[0][0] if vals else "#ffffff"

    def start_editor(self, target, kind):
        self.close_editor(True)
        if kind == "span":
            fam, bold, italic, size, color, text = (target.family, target.bold, target.italic,
                                                    target.size, target.color, target.text)
        else:
            fam, bold, italic, size, color, text = (target.family, target.bold, target.italic,
                                                    target.size, target.color or (0, 0, 0), target.text)
        # Pixel-sized font (negative size) => same visual size as the PDF text. This
        # is what fixes the "text gets bigger" problem caused by point-based Tk fonts.
        font = tkfont.Font(family=TK_FAMILY[fam], size=-max(6, int(round(size * self.scale))),
                           weight="bold" if bold else "normal", slant="italic" if italic else "roman")
        asc, ls = font.metrics("ascent"), font.metrics("linespace")
        r = target.rect
        x0, y0 = self.p2c(r.x0, r.y0)
        x1, y1 = self.p2c(r.x1, r.y1)
        if kind == "span":
            _, by = self.p2c(target.ox, target.oy)
            top = min(y0, by - asc)
            pad = max(0, int(by - asc - top))
            bg, thick = self.sample_bg(r), 0
            minw, minh = max(20, x1 - x0 + 4), max(y1 - top, 10)
        else:
            top, pad, bg, thick = y0, 0, "#fffff2", 1
            minw, minh = (max(30, x1 - x0) if target.fixed_w else 30), ls + 4
        fg = hex_color(color)
        t = tk.Text(self.canvas, font=font, fg=fg, bg=bg, insertbackground=fg, bd=0, relief="flat",
                    highlightthickness=thick, highlightbackground="#0a84ff", highlightcolor="#0a84ff",
                    wrap="word" if (kind != "span" and target.fixed_w) else "none", undo=True, padx=0, pady=pad, selectbackground="#3390ff",
                    selectforeground="white")
        t.insert("1.0", text)
        win = self.canvas.create_window(x0, top, window=t, anchor="nw", width=int(minw), height=int(minh),
                                        tags="editor")
        self.editor = dict(text=t, win=win, target=target, kind=kind, font=font, ls=ls, pad=pad,
                           minw=minw, minh=minh,
                           fixed=(kind != "span" and target.fixed_w))
        self.autosize_editor()

        def on_return(ev):
            if (ev.state & 0x1) and kind != "span":
                return None            # Shift+Enter -> newline
            self.close_editor(True)
            return "break"
        t.bind("<Return>", on_return)
        t.bind("<Escape>", lambda ev: (self.close_editor(False), "break")[1])
        t.bind("<KeyRelease>", self.autosize_editor)
        t.bind("<<Paste>>", lambda ev: self.after(10, self.autosize_editor))
        t.focus_force()
        t.tag_add("sel", "1.0", "end-1c")
        self.after(200, lambda: t.winfo_exists() and self.editor and self.editor["text"] is t
                   and t.bind("<FocusOut>", lambda ev: self.close_editor(True)))
        self.set_status("Editing - Enter to apply, Esc to cancel"
                        + ("" if kind == "span" else ", Shift+Enter for a new line") + ".")

    def autosize_editor(self, _e=None):
        ed = self.editor
        if not ed:
            return
        lines = ed["text"].get("1.0", "end-1c").split("\n")
        if ed["fixed"]:
            res = ed["text"].count("1.0", "end-1c", "displaylines")
            n = res[0] if res else len(lines)
            w = ed["minw"]
            h = ed["pad"] + max(1, n) * ed["ls"] + 4
        else:
            w = max(ed["font"].measure(l) for l in lines) + 10
            h = ed["pad"] + len(lines) * ed["ls"] + 4
        self.canvas.itemconfigure(ed["win"], width=int(max(w, ed["minw"])), height=int(max(h, ed["minh"])))

    def close_editor(self, commit=True):
        ed = self.editor
        if not ed:
            return
        self.editor = None
        try:
            text = ed["text"].get("1.0", "end-1c")
            self.canvas.delete(ed["win"])
            ed["text"].destroy()
        except Exception:
            return
        tgt, kind = ed["target"], ed["kind"]
        if not commit:
            self.draw_overlay()
            return
        if kind == "span":
            new = text.replace("\n", " ")
            if new != tgt.text:
                self.push_undo()
                tgt.text, tgt.edited = new, True
                w = self.engine.text_len(tgt.family, tgt.bold, tgt.italic, tgt.size, new)
                tgt.rect = fitz.Rect(tgt.rect.x0, tgt.rect.y0, tgt.rect.x0 + max(w, 4), tgt.rect.y1)
                self.changed()
        elif kind == "new":
            if text.strip():
                self.push_undo()
                tgt.text = text
                self.engine.layout_text(tgt)
                self.objs.append(tgt)
                self.sel_obj, self.sel_span = tgt, None
                self.changed()
                self.set_tool("select")
        else:
            if text != tgt.text:
                self.push_undo()
                if text.strip():
                    tgt.text = text
                    self.engine.layout_text(tgt)
                else:
                    self.objs = [o for o in self.objs if o is not tgt]
                    self.sel_obj = None
                self.changed()
        self.draw_overlay()

    # -------------------------------------------------------- style panel
    def load_style(self, t):
        self._loading = True
        try:
            if isinstance(t, TextSpan):
                self.family_var.set(FAMILY_NAMES[t.family])
                self.size_var.set(f"{t.size:.1f}".rstrip("0").rstrip("."))
                self.bold_var.set(t.bold)
                self.italic_var.set(t.italic)
                self.color = t.color
            elif isinstance(t, Obj):
                if t.kind == "text":
                    self.family_var.set(FAMILY_NAMES[t.family])
                    self.size_var.set(f"{t.size:.1f}".rstrip("0").rstrip("."))
                    self.bold_var.set(t.bold)
                    self.italic_var.set(t.italic)
                if t.color:
                    self.color = t.color
                self.fill_on.set(t.fill is not None and t.kind in ("rect", "ellipse"))
                if t.fill:
                    self.fill = t.fill
                self.width_var.set(f"{t.width:g}")
                self.opacity_var.set(t.opacity)
            self.sw_color.config(bg=hex_color(self.color))
            self.sw_fill.config(bg=hex_color(self.fill))
        finally:
            self._loading = False

    def pick_color(self, which):
        cur = self.color if which == "color" else self.fill
        res = colorchooser.askcolor(color=hex_color(cur), title="Choose colour")
        if not res or not res[0]:
            return
        c = tuple(v / 255 for v in res[0])
        if which == "color":
            self.color = c
            self.sw_color.config(bg=hex_color(c))
        else:
            self.fill = c
            self.sw_fill.config(bg=hex_color(c))
            self.fill_on.set(True)
        self.on_style()

    def on_style(self, _e=None):
        if self._loading:
            return
        s, o = self.sel_span, self.sel_obj
        if not s and not o:
            return
        fam = FAMILIES[self.family_var.get()]
        size = max(2.0, self._float(self.size_var.get(), 12))
        bold, italic = self.bold_var.get(), self.italic_var.get()
        if s:
            if (fam, bold, italic, size, self.color) == (s.family, s.bold, s.italic, s.size, s.color):
                return
            self.push_undo()
            if (fam, bold, italic) != (s.family, s.bold, s.italic):
                s.restyled = True
            s.family, s.bold, s.italic, s.size, s.color = fam, bold, italic, size, self.color
            s.edited = True
            w = self.engine.text_len(fam, bold, italic, size, s.text)
            s.rect = fitz.Rect(s.rect.x0, s.rect.y0, s.rect.x0 + max(w, 4), s.rect.y1)
            self.changed()
            return
        before = (o.family, o.size, o.bold, o.italic, o.color, o.fill, o.width, o.opacity)
        n_fill = self.fill if (self.fill_on.get() and o.kind in ("rect", "ellipse")) else \
            (o.fill if o.kind not in ("rect", "ellipse") else None)
        width = max(0.0, self._float(self.width_var.get(), o.width))
        new = (fam if o.kind == "text" else o.family, size if o.kind == "text" else o.size,
               bold if o.kind == "text" else o.bold, italic if o.kind == "text" else o.italic,
               self.color if o.color is not None else None, n_fill,
               width if o.kind not in ("text", "image", "redact") else o.width,
               self.opacity_var.get() if o.kind != "redact" else 1.0)
        if new == before:
            return
        self.push_undo()
        o.family, o.size, o.bold, o.italic, o.color, o.fill, o.width, o.opacity = new
        if o.kind == "text":
            self.engine.layout_text(o)
        self.changed()

    # ---------------------------------------------------------- object ops
    def delete_selected(self):
        self.close_editor(True)
        if self.sel_span:
            self.push_undo()
            self.sel_span.text, self.sel_span.edited = "", True
            self.sel_span = None
            self.changed()
        elif self.sel_obj:
            self.push_undo()
            self.objs = [o for o in self.objs if o is not self.sel_obj]
            self.sel_obj = None
            self.changed()

    def copy_selected(self):
        if self.sel_obj:
            self.clip = [self.sel_obj.clone()]
            self.set_status("Copied.")

    def paste(self, at=None):
        if not self.clip or not self.doc or not self.editable():
            return
        self.push_undo()
        c = self.clip[0].clone()
        c.page = self.page_index
        b = c.bounds()
        if at:
            c.translate(at[0] - b.x0, at[1] - b.y0)
        else:
            c.translate(14, 14)
            self.clip = [c.clone()]
        self.objs.append(c)
        self.sel_obj, self.sel_span = c, None
        self.changed()

    def duplicate(self):
        if self.sel_obj:
            self.clip = [self.sel_obj.clone()]
            self.paste()

    def z_order(self, front: bool):
        o = self.sel_obj
        if o and o in self.objs:
            self.push_undo()
            self.objs.remove(o)
            self.objs.append(o) if front else self.objs.insert(0, o)
            self.changed()

    def nudge(self, dx, dy):
        if self.sel_obj:
            self.push_undo()
            self.sel_obj.translate(dx * 0.5, dy * 0.5)
            self.changed()

    # -------------------------------------------------------------- search
    def focus_search(self):
        self.search_entry.focus_set()
        self.search_entry.select_range(0, tk.END)

    def find(self, forward=True):
        if not self.doc:
            return
        q = self.search_var.get().strip()
        if not q:
            return
        if self._searching and q == self.last_query:
            return  # first search still running — it will jump to the first hit
        if q != self.last_query:
            self.last_query = q
            self.hits = []
            self.hit_i = -1
            self._search_gen += 1
            gen = self._search_gen
            self._searching = True
            self._search_next = 0
            self.config(cursor="watch")
            self.set_status(f'Searching for "{q}"…')
            self.after(0, lambda: self._find_step(gen, q, forward))
            return
        self._find_advance(forward)

    def _find_step(self, gen, q, forward):
        """Chunked search (v1.1): scan a few pages per tick so large PDFs stay responsive."""
        if gen != self._search_gen or not self.doc:
            self._searching = False
            return
        end = min(self.n_pages(), self._search_next + 8)
        for p in range(self._search_next, end):
            for r in self.doc[p].search_for(q):
                self.hits.append((p, r))
        self._search_next = end
        if end < self.n_pages():
            self.set_status(f'Searching for "{q}"… page {end} of {self.n_pages()}')
            self.after(5, lambda: self._find_step(gen, q, forward))
            return
        self._searching = False
        self.config(cursor="")
        if not self.hits:
            self.set_status(f'"{q}" not found.')
            self.draw_overlay()
            return
        if self.hits:  # start from the current page
            self.hit_i = next((i for i, (p, _) in enumerate(self.hits) if p >= self.page_index), 0) - \
                         (1 if forward else -1)
        self._find_advance(forward)

    def _find_advance(self, forward):
        if not self.hits:
            return
        self.hit_i = (self.hit_i + (1 if forward else -1)) % len(self.hits)
        p, r = self.hits[self.hit_i]
        if p != self.page_index:
            self.goto(p)
        else:
            self.draw_overlay()
        cx, cy = self.p2c(r.x0, r.y0)
        sr = self.canvas.cget("scrollregion").split()
        if len(sr) == 4:
            self.canvas.yview_moveto(max(0, (cy - self.canvas.winfo_height() / 3) / max(1, float(sr[3]))))
        self.set_status(f'Match {self.hit_i + 1} of {len(self.hits)} for "{self.last_query}" (page {p + 1}).')

    def find_replace(self):
        if not self.doc:
            return
        q = simpledialog.askstring("Find & Replace", "Find:", initialvalue=self.search_var.get())
        if not q:
            return
        rep = simpledialog.askstring("Find & Replace", f'Replace "{q}" with:')
        if rep is None:
            return
        pat = re.compile(re.escape(q), re.I)
        snap = self.snapshot()
        self._replace_gen += 1
        gen = self._replace_gen
        state = {"p": 0, "n": 0}
        self.config(cursor="watch")
        self.set_status("Replacing…")

        def step():
            # Chunked replace (v1.1): a few pages per tick keeps the UI alive.
            if gen != self._replace_gen or not self.doc:
                self.config(cursor="")
                return
            end = min(self.n_pages(), state["p"] + 10)
            for p in range(state["p"], end):
                for s in self.spans_for(p):
                    if pat.search(s.text):
                        s.text = pat.sub(lambda _m: rep, s.text)
                        s.edited = True
                        w = self.engine.text_len(s.family, s.bold, s.italic, s.size, s.text)
                        s.rect = fitz.Rect(s.rect.x0, s.rect.y0, s.rect.x0 + max(w, 4), s.rect.y1)
                        state["n"] += 1
            state["p"] = end
            if end < self.n_pages():
                self.set_status(f'Replacing… page {end} of {self.n_pages()} ({state["n"]} so far)')
                self.after(5, step)
                return
            self.config(cursor="")
            if state["n"]:
                self._push(snap)
                self.changed()
            self.set_status(f'Replaced text in {state["n"]} run(s).')

        self.after(0, step)

    # ------------------------------------------------------------ page ops
    def _page_op(self, fn, new_page=None, label="Page operation"):
        if not self.doc:
            return
        self.close_editor(True)
        snap = self.snapshot()
        try:
            out = self.build_output()
            new_index = fn(out)
            data = out.tobytes(garbage=1, deflate=True)
            out.close()
        except Exception as ex:
            messagebox.showerror(label, f"{type(ex).__name__}: {ex}")
            return
        self._push(snap)
        self.open_bytes(data)
        self.spans, self.objs = {}, []
        self.sel_span = self.sel_obj = None
        self.hits, self.hit_i, self.last_query = [], -1, ""
        self._search_gen += 1
        self._searching = False
        self.version += 1
        self.modified = True
        self.update_title()
        self.build_thumbs()
        self.goto(max(0, min(self.n_pages() - 1, self.page_index if new_index is None else new_index)),
                  force=True)

    def rotate_page(self, deg):
        p = self.page_index
        self._page_op(lambda o: (o[p].set_rotation((o[p].rotation + deg) % 360), None)[1], label="Rotate")

    def insert_blank(self):
        p = self.page_index

        def fn(o):
            r = o[p].rect
            o.new_page(pno=p + 1, width=r.width, height=r.height)
            return p + 1
        self._page_op(fn, label="Insert page")

    def duplicate_page(self):
        p = self.page_index

        def fn(o):
            o.fullcopy_page(p, p + 1 if p + 1 < o.page_count else -1)
            return p + 1
        self._page_op(fn, label="Duplicate page")

    def delete_page(self):
        if not self.doc:
            return
        if self.n_pages() <= 1:
            messagebox.showinfo("Delete page", "A PDF must keep at least one page.")
            return
        if not messagebox.askyesno("Delete page", f"Delete page {self.page_index + 1}?"):
            return
        p = self.page_index
        self._page_op(lambda o: (o.delete_page(p), min(p, o.page_count - 1))[1], label="Delete page")

    def move_page(self, d):
        p = self.page_index
        to = p + d
        if not self.doc or to < 0 or to >= self.n_pages():
            return

        def fn(o):
            o.move_page(p, to if d < 0 else (to + 1 if to + 1 < o.page_count else -1))
            return to
        self._page_op(fn, label="Move page")

    def insert_pdf(self):
        if not self.doc:
            return
        path = filedialog.askopenfilename(title="Insert pages from PDF", filetypes=[("PDF", "*.pdf")])
        if not path:
            return
        p = self.page_index

        def fn(o):
            src = fitz.open(path)
            if src.needs_pass:
                raise ValueError("Encrypted PDFs cannot be merged.")
            o.insert_pdf(src, start_at=p + 1)
            src.close()
            return p + 1
        self._page_op(fn, label="Insert PDF")

    # -------------------------------------------------------------- saving
    def build_output(self) -> fitz.Document:
        """Re-open the ORIGINAL bytes and apply edits as native PDF operations."""
        out = fitz.open(stream=self.pdf_bytes, filetype="pdf")
        for p in range(out.page_count):
            if self.page_has_edits(p):
                self.engine.apply_page(out[p], p, self.spans.get(p, []), [o for o in self.objs if o.page == p])
        return out

    def _write(self, path) -> bool:
        self.close_editor(True)
        self.config(cursor="watch")
        self.set_status("Saving…")
        self.update_idletasks()
        try:
            out = self.build_output()
            # Lossless: streams/images are not re-encoded, unused objects are dropped.
            out.save(path, garbage=3, deflate=True)
            out.close()
        except Exception as ex:
            messagebox.showerror("Save error", f"{type(ex).__name__}: {ex}")
            self.set_status("Save failed.")
            return False
        finally:
            self.config(cursor="")
        self.save_path = path
        self.modified = False
        self.update_title()
        self.set_status(f"Saved: {path}")
        return True

    def save(self):
        if not self.doc:
            return False
        return self._write(self.save_path) if self.save_path else self.save_as()

    def save_as(self) -> bool:
        if not self.doc:
            messagebox.showwarning("No PDF", "Open a PDF first.")
            return False
        init = os.path.splitext(os.path.basename(self.pdf_path or "document"))[0] + "_edited.pdf"
        path = filedialog.asksaveasfilename(title="Save edited PDF", defaultextension=".pdf",
                                            initialfile=init, filetypes=[("PDF files", "*.pdf")])
        if not path:
            return False
        if self.pdf_path and os.path.abspath(path) == os.path.abspath(self.pdf_path):
            messagebox.showwarning("Original PDF", "Choose a different file name - the original stays untouched.")
            return False
        return self._write(path)

    def export_png(self):
        if not self.doc:
            return
        dpi = simpledialog.askinteger("Export PNG", "Resolution (DPI):", initialvalue=300, minvalue=36, maxvalue=1200)
        if not dpi:
            return
        path = filedialog.asksaveasfilename(defaultextension=".png", filetypes=[("PNG", "*.png")],
                                            initialfile=f"page_{self.page_index + 1}.png")
        if path:
            self.render_doc_page(self.page_index).get_pixmap(dpi=dpi, alpha=False).save(path)
            self.set_status(f"Exported {path}")

    def close_app(self):
        self.close_editor(True)
        if self.modified:
            a = messagebox.askyesnocancel("Unsaved changes", "You have unsaved changes.\n\nSave before closing?")
            if a is None:
                return
            if a and not self.save():
                return
        self._drop_tmp()
        try:
            if self.doc:
                self.doc.close()
        except Exception:
            pass
        self.destroy()


def main():
    app = PDFEditor(sys.argv[1] if len(sys.argv) > 1 else None)
    app.mainloop()


if __name__ == "__main__":
    main()
