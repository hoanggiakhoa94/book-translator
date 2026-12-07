"""Split a big PDF into smaller PDFs, by chapter (bookmarks) or every N pages."""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import List

import pymupdf

from pdf_translator.extractor import PdfExtractor


def _safe_name(text: str, max_len: int = 60) -> str:
    text = re.sub(r"[\/:*?\"<>|]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len].rstrip(" .") or "part"


def _write_range(doc: pymupdf.Document, start: int, end: int, path: Path) -> None:
    part = pymupdf.open()
    part.insert_pdf(doc, from_page=start - 1, to_page=end - 1)
    part.save(str(path), garbage=3, deflate=True)
    part.close()


def split_by_chapter(pdf_path: Path, out_dir: Path, include_front: bool = True) -> List[Path]:
    extractor = PdfExtractor(pdf_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for ch in extractor.chapter_ranges(include_front=include_front):
        path = out_dir / f"{ch.index:03d} - {_safe_name(ch.title)} (p{ch.start_page}-{ch.end_page}).pdf"
        _write_range(extractor.doc, ch.start_page, ch.end_page, path)
        paths.append(path)
        logging.info("Wrote %s", path.name)
    return paths


def split_by_pages(pdf_path: Path, out_dir: Path, pages_per_file: int = 20) -> List[Path]:
    doc = pymupdf.open(str(pdf_path))
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, start in enumerate(range(1, doc.page_count + 1, pages_per_file), 1):
        end = min(start + pages_per_file - 1, doc.page_count)
        path = out_dir / f"part_{i:03d} (p{start}-{end}).pdf"
        _write_range(doc, start, end, path)
        paths.append(path)
        logging.info("Wrote %s", path.name)
    return paths
