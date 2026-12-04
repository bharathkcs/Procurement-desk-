"""Structure-aware chunking (spec 10.2 step 2). Suspicious lines are excluded (10.8).

- Split by section headings; target CHUNK_TARGET_TOKENS (350) with CHUNK_OVERLAP_TOKENS (50) overlap.
- A line is never split. Table rows (lines with " | " or 2+ wide column gaps) are grouped into table chunks
  rendered as markdown row groups with the header row repeated in every group; a table row is never split
  and never shares a chunk with prose.
- Every chunk keeps page, line_start, line_end, bbox and section_path ("Part 2 > 2.3 Delivery")."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.config import get_settings
from app.parsing.pdf import ParsedDocument

TARGET_TOKENS, OVERLAP_TOKENS = 350, 50
_HEADING = re.compile(r"^(\d+(\.\d+)*\s+[A-Z][^:]{0,60}$|[A-Z][A-Za-z &/-]{2,40}$)")
_LEVEL = re.compile(r"^(\d+(?:\.\d+)*)\s")
_TABLE_ROW = re.compile(r"\s\|\s|\S\s{3,}\S.*\S\s{3,}\S")


@dataclass
class Chunk:
    id: str
    kind: str                     # document | record
    text: str
    meta: dict = field(default_factory=dict)   # filename, page, line_start, line_end, bbox, section_path, vendor, agent...

    @property
    def raw_text(self) -> str:
        """Original line text (tables are rendered as markdown in `text`)."""
        return self.meta.get("raw") or self.text


def _tokens(s: str) -> int:
    return len(s.split())


def is_table_row(text: str) -> bool:
    return bool(_TABLE_ROW.search(text))


def _cells(text: str) -> list[str]:
    parts = [c.strip() for c in (text.split("|") if "|" in text else re.split(r"\s{3,}", text))]
    return [c for c in parts if c]


def _md_row(text: str) -> str:
    return "| " + " | ".join(_cells(text)) + " |"


def _section_path(stack: list[tuple[int, str]]) -> str:
    return " > ".join(t for _, t in stack)


def chunk_document(doc: ParsedDocument, doc_id: str, extra: dict | None = None) -> list[Chunk]:
    s = get_settings()
    target, overlap = s.chunk_target_tokens or TARGET_TOKENS, s.chunk_overlap_tokens or OVERLAP_TOKENS
    out: list[Chunk] = []
    stack: list[tuple[int, str]] = []
    for page in doc.pages:
        buf, table = [], []
        lines = [l for l in doc.logical_lines() if l.page == page.number]      # wrapped "price:" lines joined; suspicious dropped

        def flush_table():
            nonlocal table
            if not table:
                return
            header, rows = table[0], table[1:] or []
            group, n = [], _tokens(header.text)
            for r in rows:
                if group and n + _tokens(r.text) > target:
                    out.append(_mk_table(doc, doc_id, header, group, _section_path(stack), extra, len(out)))
                    group, n = [], _tokens(header.text)
                group.append(r)
                n += _tokens(r.text)
            out.append(_mk_table(doc, doc_id, header, group, _section_path(stack), extra, len(out)))
            table = []

        def close_table():
            # a table needs 2+ consecutive rows; a lone column-gap line (e.g. "Ref: ..   To: ..") stays prose, so a
            # letterhead is not split into fragments that lose the document title
            nonlocal buf, table
            if len(table) >= 2:
                if buf:
                    out.append(_mk(doc, doc_id, buf, _section_path(stack), extra, len(out)))
                    buf = []
                flush_table()
            else:
                buf.extend(table)
                table = []

        for ln in lines:
            if is_table_row(ln.text):
                table.append(ln)
                continue
            close_table()
            if _HEADING.match(ln.text) and not ln.text.endswith("."):
                if buf:
                    out.append(_mk(doc, doc_id, buf, _section_path(stack), extra, len(out)))
                    buf = []
                m = _LEVEL.match(ln.text)
                level = len(m.group(1).split(".")) if m else 1
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, ln.text))
            buf.append(ln)
            if sum(_tokens(x.text) for x in buf) >= target:
                out.append(_mk(doc, doc_id, buf, _section_path(stack), extra, len(out)))
                keep, n = [], 0
                for x in reversed(buf):
                    n += _tokens(x.text)
                    keep.insert(0, x)
                    if n >= overlap:
                        break
                buf = keep
        close_table()
        if buf:
            out.append(_mk(doc, doc_id, buf, _section_path(stack), extra, len(out)))
    return out


def _bbox(lines):
    return [min(l.bbox[0] for l in lines), min(l.bbox[1] for l in lines), max(l.bbox[2] for l in lines), max(l.bbox[3] for l in lines)]


def _mk(doc, doc_id, lines, section, extra, i) -> Chunk:
    return Chunk(f"{doc_id}:{i}", "document", "\n".join(l.text for l in lines),
                 {"filename": doc.filename, "page": lines[0].page, "line_start": lines[0].n, "line_end": lines[-1].n,
                  "bbox": _bbox(lines), "section_path": section, "lines": [(l.n, l.text) for l in lines], **(extra or {})})


def _mk_table(doc, doc_id, header, rows, section, extra, i) -> Chunk:
    sep = "| " + " | ".join("---" for _ in _cells(header.text)) + " |"
    md = "\n".join([_md_row(header.text), sep] + [_md_row(r.text) for r in rows])
    allr = [header] + rows
    return Chunk(f"{doc_id}:{i}", "document", md,
                 {"filename": doc.filename, "page": allr[0].page, "line_start": min(l.n for l in allr), "line_end": max(l.n for l in allr),
                  "bbox": _bbox(allr), "section_path": section, "table": True, "raw": "\n".join(l.text for l in allr),
                  "lines": [(l.n, l.text) for l in allr], **(extra or {})})
