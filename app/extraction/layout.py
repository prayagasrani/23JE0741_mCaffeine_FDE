"""A tiny page-layout model shared by the text-layer reader and the OCR reader.

Both pdfplumber (digital PDFs) and Tesseract (OCR) give us words with boxes.
We group them into visual lines, and split each line into *segments* wherever
there is a large horizontal gap. That lets the parser handle both layouts:

  inline:   "Vendor : ABC Industries          Delivery : Bhiwandi Warehouse"
            -> two segments, so the vendor value stops before "Delivery".
  stacked:  "Purchase Order No.     Order Date     Currency"
            "PO-2026-005            22/11/2026     INR (Rs.)"
            -> the value is the segment directly *below* the label.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median


@dataclass
class Word:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    conf: float | None = None  # OCR confidence 0-100; None for text layer

    @property
    def height(self) -> float:
        return max(self.bottom - self.top, 1.0)

    @property
    def cy(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass
class Segment:
    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def x0(self) -> float:
        return self.words[0].x0

    @property
    def x1(self) -> float:
        return self.words[-1].x1


@dataclass
class Line:
    words: list[Word]
    segments: list[Segment] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def height(self) -> float:
        return median(w.height for w in self.words)


def build_lines(words: list[Word], gap_factor: float = 2.0) -> list[Line]:
    """Cluster words into lines by vertical centre, then split into segments."""
    words = [w for w in words if w.text.strip()]
    if not words:
        return []
    med_h = median(w.height for w in words)
    words.sort(key=lambda w: (w.cy, w.x0))
    lines: list[list[Word]] = []
    for w in words:
        if lines and abs(w.cy - _line_cy(lines[-1])) <= 0.5 * med_h:
            lines[-1].append(w)
        else:
            lines.append([w])
    result: list[Line] = []
    for lw in lines:
        lw.sort(key=lambda w: w.x0)
        line = Line(words=lw)
        h = line.height
        seg: list[Word] = [lw[0]]
        for prev, cur in zip(lw, lw[1:]):
            if cur.x0 - prev.x1 > gap_factor * h:
                line.segments.append(Segment(seg))
                seg = []
            seg.append(cur)
        line.segments.append(Segment(seg))
        result.append(line)
    return result


def _line_cy(words: list[Word]) -> float:
    return sum(w.cy for w in words) / len(words)


def segment_below(lines: list[Line], line_idx: int, seg: Segment, max_lines: int = 2) -> Segment | None:
    """The segment in the next line(s) that sits in the same column as `seg`."""
    for nxt in lines[line_idx + 1: line_idx + 1 + max_lines]:
        tol = 3 * nxt.height
        candidates = [
            c for c in nxt.segments
            if abs(c.x0 - seg.x0) <= tol or c.x0 <= seg.x0 <= c.x1
        ]
        if candidates:
            return min(candidates, key=lambda c: abs(c.x0 - seg.x0))
    return None
