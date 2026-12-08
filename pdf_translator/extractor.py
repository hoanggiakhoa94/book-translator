"""Extract a text-based PDF into structured blocks, chapter by chapter.

Block types:
    heading  (level 1..4)   - translated
    para                    - translated
    bullet / numbered       - translated (list items)
    code                    - kept verbatim, never sent to the model
    image                   - region rendered to PNG, never sent to the model

Inline formatting is kept as light Markdown: `code`, **bold**, *italic*.
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Iterable, List, Optional

import pymupdf

CODE_FONT_HINTS = ("menlo", "mono", "courier", "consolas", "monaco", "inconsolata", "sourcecode", "firacode")
BULLET_CHARS = {"�", "•", "●", "▪", "‣", "–", "-", "*"}
NUMBERED_RE = re.compile(r"^\s*(\d{1,3})[.)]\s+")
SENTENCE_END = tuple(".!?:;)\"'”’")


@dataclass
class Block:
    type: str
    text: str
    page: int
    level: int = 0
    image: str = ""
    id: str = ""


@dataclass
class Chapter:
    index: int
    title: str
    start_page: int  # 1-based, inclusive
    end_page: int    # 1-based, inclusive
    blocks: List[Block] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "title": self.title,
            "start_page": self.start_page,
            "end_page": self.end_page,
            "blocks": [asdict(b) for b in self.blocks],
        }


# --------------------------------------------------------------------------- helpers

def _is_code_font(font: str) -> bool:
    f = font.lower()
    return any(h in f for h in CODE_FONT_HINTS)


def _is_bold(span: dict) -> bool:
    return bool(span["flags"] & 16) or "bold" in span["font"].lower()


def _is_italic(span: dict) -> bool:
    return bool(span["flags"] & 2) or "italic" in span["font"].lower() or "oblique" in span["font"].lower()


def _fix_text(text: str) -> str:
    # Many PDFs map curly apostrophes/quotes to U+FFFD; inside words it is almost always an apostrophe.
    return text.replace("�", "'").replace(" ", " ")


def _wrap(text: str, marker: str) -> str:
    """Wrap text in a Markdown marker while keeping surrounding whitespace outside."""
    stripped = text.strip()
    if not stripped:
        return text
    lead = text[: len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()):]
    return f"{lead}{marker}{stripped}{marker}{trail}"


def _flatten_math_styles(groups: List[tuple]) -> List[tuple]:
    """Bold text with italic letters inside, e.g. a bold O(n): 'O','n' are bold-italic, '(' ')' bold.
    Rendering each piece gives ***O*****(*****n*****)**, so short bold-italic bits next to bold become bold."""
    groups = list(groups)
    for i, (style, text) in enumerate(groups):
        if style == "bi" and len(text.strip()) <= 3:
            near = [groups[j][0] for j in (i - 1, i + 1) if 0 <= j < len(groups)]
            if "b" in near:
                groups[i] = ("b", text)
    merged: List[tuple] = []
    for style, text in groups:
        if merged and merged[-1][0] == style:
            merged[-1] = (style, merged[-1][1] + text)
        else:
            merged.append((style, text))
    return merged


def _spans_to_markdown(spans: List[dict]) -> str:
    """Merge consecutive spans with the same style and convert to inline Markdown."""
    groups: List[tuple] = []
    for s in spans:
        if _is_code_font(s["font"]):
            style = "code"
        elif _is_bold(s) and _is_italic(s):
            style = "bi"
        elif _is_bold(s):
            style = "b"
        elif _is_italic(s):
            style = "i"
        else:
            style = ""
        text = s["text"]
        if groups and (groups[-1][0] == style or not text.strip()):
            groups[-1] = (groups[-1][0], groups[-1][1] + text)
        else:
            groups.append((style, text))
    groups = _flatten_math_styles(groups)

    out = []
    for style, text in groups:
        if style == "code":
            out.append(_wrap(text.replace("`", "'"), "`"))
        else:
            text = _fix_text(text)
            if style == "b":
                out.append(_wrap(text, "**"))
            elif style == "i":
                out.append(_wrap(text, "*"))
            elif style == "bi":
                out.append(_wrap(text, "***"))
            else:
                out.append(text)
    return re.sub(r"[ \t]+", " ", "".join(out)).strip()


def _join_lines(prev: str, nxt: str) -> str:
    if not prev:
        return nxt
    if prev.endswith("-") and nxt[:1].isalpha():
        return prev + nxt
    # Inline code wrapped onto the next line: `storage.map { "\` + `($0)" }` -> one span.
    if prev.endswith("`") and nxt.startswith("`") and len(prev) > 1 and len(nxt) > 1:
        glue = "" if prev[-2] in "\([.{" or nxt[1] in ").,:;]}(" else " "
        return prev[:-1] + glue + nxt[1:]
    return prev + " " + nxt


# --------------------------------------------------------------------------- extractor

class PdfExtractor:
    def __init__(self, pdf_path: Path, margin_ratio: float = 0.08, min_image_size: float = 40):
        self.pdf_path = Path(pdf_path)
        self.doc = pymupdf.open(str(self.pdf_path))
        self.margin_ratio = margin_ratio
        self.min_image_size = min_image_size
        self.body_size, self.body_left, self.heading_levels = self._analyze_layout()
        logging.info("Layout: body size %.1f, left margin %.0f, heading sizes %s",
                     self.body_size, self.body_left, self.heading_levels)

    # ---- layout analysis

    def _sample_pages(self) -> Iterable[pymupdf.Page]:
        n = self.doc.page_count
        step = max(1, n // 400)
        for i in range(0, n, step):
            yield self.doc[i]

    def _analyze_layout(self):
        sizes: Counter = Counter()
        lefts: Counter = Counter()
        heading_sizes: Counter = Counter()
        for page in self._sample_pages():
            for b in page.get_text("dict")["blocks"]:
                for line in b.get("lines", []):
                    for s in line["spans"]:
                        if s["text"].strip() and not _is_code_font(s["font"]):
                            sizes[round(s["size"])] += len(s["text"])
                    if line["spans"] and not _is_code_font(line["spans"][0]["font"]):
                        lefts[round(line["bbox"][0])] += 1
        body = sizes.most_common(1)[0][0] if sizes else 10
        left = lefts.most_common(1)[0][0] if lefts else 72
        for size in sizes:
            if body * 1.4 <= size <= body * 4:
                heading_sizes[size] += 1
        # Cluster sizes within 2pt of each other, biggest first -> level 1, 2, 3...
        levels: dict = {}
        level = 0
        cluster_top = None
        for size in sorted(heading_sizes, reverse=True):
            if cluster_top is None or cluster_top - size >= 2:
                level += 1
                cluster_top = size
            levels[size] = min(level, 4)
        return body, left, levels

    def _heading_level(self, size: float) -> int:
        size = round(size)
        if size in self.heading_levels:
            return self.heading_levels[size]
        if size >= self.body_size * 1.4 and size <= self.body_size * 4:
            return max(self.heading_levels.values(), default=1)
        return 0

    # ---- chapters

    def chapter_ranges(self, include_front: bool = False) -> List[Chapter]:
        toc = [t for t in self.doc.get_toc() if t[0] == 1 and t[2] > 0]
        n = self.doc.page_count
        chapters: List[Chapter] = []
        if not toc:
            # No bookmarks: treat every 20 pages as a "chapter".
            for i, start in enumerate(range(1, n + 1, 20), 1):
                chapters.append(Chapter(i, f"Pages {start}-{min(start + 19, n)}", start, min(start + 19, n)))
            return chapters
        if include_front and toc[0][2] > 1:
            chapters.append(Chapter(0, "Front matter", 1, toc[0][2] - 1))
        for i, (_, title, start) in enumerate(toc):
            end = toc[i + 1][2] - 1 if i + 1 < len(toc) else n
            end = max(end, start)
            chapters.append(Chapter(len(chapters) + (0 if include_front else 1), title.strip(), start, end))
        return chapters

    # ---- page parsing

    def _page_items(self, page: pymupdf.Page):
        """Yield ('line', line_dict) / ('image', bbox) items in reading order, margins removed."""
        h = page.rect.height
        top, bottom = h * self.margin_ratio, h * (1 - self.margin_ratio)
        items = []
        for b in page.get_text("dict")["blocks"]:
            x0, y0, x1, y1 = b["bbox"]
            if b["type"] == 1:
                if y0 >= top and y1 <= bottom and (x1 - x0) >= self.min_image_size and (y1 - y0) >= self.min_image_size:
                    items.append((y0, x0, "image", b["bbox"]))
                continue
            for line in b.get("lines", []):
                lx0, ly0, lx1, ly1 = line["bbox"]
                if (ly0 + ly1) / 2 < top or (ly0 + ly1) / 2 > bottom:
                    continue  # running header / footer / page number
                if not line["spans"]:
                    continue
                # Skip decorative giant text (e.g. big chapter numbers).
                if max(s["size"] for s in line["spans"]) > self.body_size * 4:
                    continue
                items.append((ly0, lx0, "line", line))
        items.sort(key=lambda it: (round(it[0]), it[1]))
        return self._merge_same_row(items)

    @staticmethod
    def _merge_same_row(items):
        """Join line fragments that sit on the same row (e.g. a list number and its text)."""
        merged = []
        for it in items:
            prev = merged[-1] if merged else None
            if (prev and prev[2] == "line" and it[2] == "line" and abs(prev[0] - it[0]) < 2
                    and it[1] >= prev[3]["bbox"][2] - 1):
                a, b = prev[3], it[3]
                gap_span = dict(b["spans"][0], text=" ")
                line = {"bbox": (a["bbox"][0], min(a["bbox"][1], b["bbox"][1]), b["bbox"][2], max(a["bbox"][3], b["bbox"][3])),
                        "spans": a["spans"] + [gap_span] + b["spans"]}
                merged[-1] = (prev[0], prev[1], "line", line)
            else:
                merged.append(it)
        return merged

    def _render_image(self, page: pymupdf.Page, bbox, images_dir: Path, counter: int) -> str:
        images_dir.mkdir(parents=True, exist_ok=True)
        name = f"p{page.number + 1:04d}_{counter}.png"
        pix = page.get_pixmap(clip=pymupdf.Rect(bbox), matrix=pymupdf.Matrix(2, 2))
        pix.save(str(images_dir / name))
        return f"images/{name}"

    def extract_chapter(self, chapter: Chapter, images_dir: Path) -> Chapter:
        blocks: List[Block] = []
        cur: Optional[dict] = None  # current block being built

        def flush():
            nonlocal cur
            if cur and (cur["text"].strip() or cur["type"] == "code"):
                text = cur["text"]
                if cur["type"] == "code":
                    lines = text.split("\n")
                    while lines and not lines[-1].strip():
                        lines.pop()
                    while lines and not lines[0].strip():
                        lines.pop(0)
                    text = "\n".join(lines)
                    if not text.strip():
                        cur = None
                        return
                blocks.append(Block(type=cur["type"], text=text.strip("\n") if cur["type"] == "code" else text.strip(),
                                    page=cur["page"], level=cur.get("level", 0)))
            cur = None

        for pno in range(chapter.start_page - 1, chapter.end_page):
            page = self.doc[pno]
            img_counter = 0
            first_on_page = True
            for y0, x0, kind, obj in self._page_items(page):
                if kind == "image":
                    flush()
                    img_counter += 1
                    path = self._render_image(page, obj, images_dir, img_counter)
                    blocks.append(Block(type="image", text="", page=pno + 1, image=path))
                    first_on_page = False
                    continue

                line = obj
                spans = line["spans"]
                raw = "".join(s["text"] for s in spans)
                lx0, ly0, lx1, ly1 = line["bbox"]
                non_blank = [s for s in spans if s["text"].strip()]
                all_code = bool(non_blank) and all(_is_code_font(s["font"]) for s in non_blank)
                blank_code = not non_blank and all(_is_code_font(s["font"]) for s in spans)
                max_size = max(s["size"] for s in non_blank) if non_blank else self.body_size

                # ---- code lines
                if blank_code:
                    if cur and cur["type"] == "code":
                        cur["text"] += "\n"
                        cur["y1"] = ly1
                    continue
                if all_code and (lx0 >= self.body_left + 6 or (cur and cur["type"] == "code")):
                    code_line = raw.rstrip()
                    if cur and cur["type"] == "code":
                        cur["text"] += "\n" + code_line
                    else:
                        flush()
                        cur = {"type": "code", "text": code_line, "page": pno + 1}
                    cur["y1"] = ly1
                    first_on_page = False
                    continue
                if not non_blank:
                    continue

                # ---- headings
                level = self._heading_level(max_size)
                if level:
                    text = _fix_text("".join(s["text"] for s in non_blank)).strip()
                    if cur and cur["type"] == "heading" and cur["level"] == level and ly0 - cur["y1"] < max_size:
                        cur["text"] = _join_lines(cur["text"], text)
                    else:
                        flush()
                        cur = {"type": "heading", "level": level, "text": text, "page": pno + 1}
                    cur["y1"] = ly1
                    first_on_page = False
                    continue

                # ---- list items
                first_text = spans[0]["text"].strip()
                rest_spans = spans[1:] if first_text in BULLET_CHARS and len(first_text) == 1 else None
                md = _spans_to_markdown(rest_spans if rest_spans is not None else spans)
                if not md:
                    continue
                num = NUMBERED_RE.match(md)
                gap = ly0 - cur["y1"] if cur and "y1" in cur else 999
                if rest_spans is not None:
                    flush()
                    cur = {"type": "bullet", "text": md, "page": pno + 1}
                elif num and lx0 <= self.body_left + 4:
                    flush()
                    cur = {"type": "numbered", "text": md, "page": pno + 1}
                # ---- continuation of current paragraph / list item
                elif cur and cur["type"] in ("para", "bullet", "numbered") and (
                    (not first_on_page and gap < self.body_size * 0.45)
                    or (first_on_page and not cur["text"].rstrip().endswith(SENTENCE_END))
                ) and (cur["type"] == "para" or lx0 > self.body_left + 4 or first_on_page):
                    cur["text"] = _join_lines(cur["text"], md)
                else:
                    flush()
                    cur = {"type": "para", "text": md, "page": pno + 1}
                cur["y1"] = ly1
                first_on_page = False
            # keep cur open across page boundary (paragraph / code may continue)
            if cur:
                cur["y1"] = -999  # gap on next page is meaningless
        flush()

        for i, b in enumerate(blocks):
            b.id = f"c{chapter.index:03d}_b{i:04d}"
        chapter.blocks = blocks
        return chapter


def save_chapter(chapter: Chapter, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"ch_{chapter.index:03d}.json"
    path.write_text(json.dumps(chapter.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def load_chapter(path: Path) -> Chapter:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    ch = Chapter(data["index"], data["title"], data["start_page"], data["end_page"])
    ch.blocks = [Block(**b) for b in data["blocks"]]
    return ch
