"""PDF parsing with page / line / bbox for citations (spec section 6.2).

PyMuPDF gives text with coordinates and span styling, which lets us find
invisible or tiny text. Docling/OCR are later-phase additions behind the
same `ParsedDocument` shape.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf as fitz  # PyMuPDF

from app.trust.injection import TINY_FONT_PT, color_is_invisible, looks_like_injection

_BOILERPLATE = re.compile(r"^(synthetic demo document\b.*|page \d+ of \d+)$", re.I)


@dataclass
class Line:
    page: int
    n: int                      # 1-based line number within the page
    text: str
    bbox: tuple[float, float, float, float]
    suspicious: str | None = None   # reason, when flagged
    n_end: int | None = None        # last line when two physical lines were joined


@dataclass
class Page:
    number: int
    lines: list[Line]
    ocr: bool = False
    vision: bool = False        # text came from the LLM_VISION fallback (parsing.vision_page)

    @property
    def text(self) -> str:
        return "\n".join(l.text for l in self.lines)

    @property
    def clean_text(self) -> str:
        return "\n".join(l.text for l in self.lines if not l.suspicious)


@dataclass
class ParsedDocument:
    filename: str
    sha256: str
    pages: list[Page]
    suspicious: list[dict] = field(default_factory=list)

    @property
    def ocr_pages(self) -> list[int]:
        return [p.number for p in self.pages if p.ocr]

    def clean_lines(self, drop_boilerplate: bool = True) -> list[Line]:
        out: list[Line] = []
        for p in self.pages:
            for l in p.lines:
                if l.suspicious:
                    continue
                if drop_boilerplate and _BOILERPLATE.match(l.text.strip()):
                    continue
                out.append(l)
        return out

    def logical_lines(self) -> list[Line]:
        """Clean lines, with a line that ends in ':' joined to the next one
        (wrapped price lines such as 'Lump sum price ...:' + 'INR 4,00,00,000')."""
        lines = self.clean_lines()
        out: list[Line] = []
        i = 0
        while i < len(lines):
            cur = lines[i]
            if cur.text.rstrip().endswith(":") and i + 1 < len(lines) and lines[i + 1].page == cur.page:
                nxt = lines[i + 1]
                bb = (min(cur.bbox[0], nxt.bbox[0]), cur.bbox[1], max(cur.bbox[2], nxt.bbox[2]), nxt.bbox[3])
                out.append(Line(cur.page, cur.n, f"{cur.text.rstrip()} {nxt.text.strip()}", bb, n_end=nxt.n))
                i += 2
            else:
                out.append(cur)
                i += 1
        return out


OCR_DPI = 300
MIN_TEXT_CHARS = 20          # a page with less text than this and an image is treated as scanned


def ocr_page(page) -> list[tuple[str, tuple, float]]:
    """Tesseract OCR of one page -> [(line text, bbox in PDF points, mean word confidence)]."""
    import shutil
    import subprocess
    import tempfile
    if not shutil.which("tesseract"):
        return []
    pix = page.get_pixmap(dpi=OCR_DPI)
    with tempfile.TemporaryDirectory() as td:
        img = Path(td) / "p.png"
        pix.save(img)
        out = subprocess.run(["tesseract", str(img), "stdout", "--psm", "4", "-l", os.getenv("OCR_LANGS", "eng"), "tsv"],
                             capture_output=True, text=True, timeout=120).stdout
    k = 72.0 / OCR_DPI
    groups: dict[tuple, list] = {}
    for row in out.splitlines()[1:]:
        f = row.split("\t")
        if len(f) < 12 or f[0] != "5" or not f[11].strip():
            continue
        key = (int(f[2]), int(f[3]), int(f[4]))
        groups.setdefault(key, []).append((int(f[6]), int(f[7]), int(f[8]), int(f[9]), float(f[10]), f[11]))
    lines = []
    for ws in groups.values():
        x0 = min(w[0] for w in ws); y0 = min(w[1] for w in ws)
        x1 = max(w[0] + w[2] for w in ws); y1 = max(w[1] + w[3] for w in ws)
        lines.append((" ".join(w[5] for w in ws), (x0 * k, y0 * k, x1 * k, y1 * k), sum(w[4] for w in ws) / len(ws)))
    return lines


def _min_chars_after_ocr() -> int:
    from app.config import get_settings
    return get_settings().ocr_min_text_chars_per_page


def _vision_lines(page, pno: int, filename: str) -> list[Line]:
    """LLM_VISION transcription of a scanned page (spec 10.2); [] when disabled or unavailable. The model returns
    no coordinates, so each line gets an equal horizontal band of the page; lines are screened for injection."""
    from app.parsing import vision
    if not vision.enabled():
        return []
    texts, _res = vision.vision_page(page.get_pixmap(dpi=OCR_DPI).tobytes("png"), pno, filename)
    if not texts:
        return []
    r = page.rect
    h = (r.y1 - r.y0) / len(texts)
    return [Line(pno, 0, t, (round(r.x0, 1), round(r.y0 + i * h, 1), round(r.x1, 1), round(r.y0 + (i + 1) * h, 1)),
                 "addressed_to_ai_reviewer" if looks_like_injection(t) else None) for i, t in enumerate(texts)]


def parse_pdf(path: str | Path) -> ParsedDocument:
    path = Path(path)
    data = path.read_bytes()
    doc = fitz.open(stream=data, filetype="pdf")
    pages: list[Page] = []
    flagged: list[dict] = []
    for pno, page in enumerate(doc, start=1):
        raw = page.get_text("dict")
        lines: list[Line] = []
        for block in raw["blocks"]:
            for ln in block.get("lines", []):
                spans = [s for s in ln["spans"] if s["text"].strip()]
                if not spans:
                    continue
                text = " ".join(s["text"].strip() for s in spans)
                reason = None
                if any(s["size"] < TINY_FONT_PT for s in spans):
                    reason = "tiny_text"
                elif all(color_is_invisible(s["color"]) for s in spans):
                    reason = "invisible_text"
                elif looks_like_injection(text):
                    reason = "addressed_to_ai_reviewer"
                lines.append(Line(pno, 0, text, tuple(round(v, 1) for v in ln["bbox"]), reason))
        is_ocr = False
        if sum(len(l.text) for l in lines) < MIN_TEXT_CHARS and page.get_images():
            for text, bb, conf in ocr_page(page):            # scanned page: OCR fallback (spec 10.2)
                reason = "addressed_to_ai_reviewer" if looks_like_injection(text) else None
                lines.append(Line(pno, 0, text, tuple(round(v, 1) for v in bb), reason))
            is_ocr = True
        is_vision = False
        if is_ocr and sum(len(l.text) for l in lines) < _min_chars_after_ocr():
            vlines = _vision_lines(page, pno, path.name)             # still too little text: vision fallback
            if vlines:
                lines = [l for l in lines if l.suspicious] + vlines
                is_vision = True
        lines.sort(key=lambda l: (round(l.bbox[1]), l.bbox[0]))
        for i, l in enumerate(lines, start=1):
            l.n = i
            if l.suspicious:
                flagged.append({"document": path.name, "page": pno, "line": i, "text": l.text,
                                "reason": l.suspicious, "action": "flag_and_ignore"})
        pages.append(Page(pno, lines, ocr=is_ocr, vision=is_vision))
    return ParsedDocument(path.name, hashlib.sha256(data).hexdigest(), pages, flagged)
