"""Render extracted chapters (+ translations) to Markdown, HTML and EPUB."""
from __future__ import annotations

import html
import logging
import re
from pathlib import Path
from typing import Dict, List, Optional

from pdf_translator.extractor import Chapter

CSS = """
body { font-family: "Segoe UI", Arial, sans-serif; line-height: 1.6; max-width: 820px; margin: 2em auto; padding: 0 1em; color: #222; }
h1 { border-bottom: 2px solid #ddd; padding-bottom: .3em; margin-top: 2em; }
pre { background: #f6f8fa; border: 1px solid #e1e4e8; border-radius: 6px; padding: .8em; overflow-x: auto; font-size: 0.85em; line-height: 1.4; }
code { font-family: Menlo, Consolas, monospace; background: #f3f3f3; padding: 0 .2em; border-radius: 3px; }
pre code { background: none; padding: 0; }
img { max-width: 100%; display: block; margin: 1em auto; }
.src { color: #888; font-size: .85em; border-left: 3px solid #eee; padding-left: .6em; }
.failed { background: #fff3cd; }
"""


def _tr(block, translations: Dict[str, dict]) -> dict:
    """Translation record for a block, ignored if the source text changed since translating."""
    t = translations.get(block.id)
    return t if t and t.get("src", block.text) == block.text else {}


def _vi(block, translations: Dict[str, dict]) -> str:
    return _tr(block, translations).get("vi", block.text)


def chapter_to_markdown(ch: Chapter, translations: Dict[str, dict], code_lang: str = "",
                        bilingual: bool = False) -> str:
    out: List[str] = []
    for b in ch.blocks:
        text = _vi(b, translations)
        if b.type == "heading":
            out.append("#" * b.level + " " + text)
        elif b.type == "para":
            out.append(text)
        elif b.type == "bullet":
            out.append("- " + text)
        elif b.type == "numbered":
            out.append(text)
        elif b.type == "code":
            out.append(f"```{code_lang}\n{b.text}\n```")
        elif b.type == "image":
            out.append(f"![]({b.image})")
        if bilingual and b.type in ("para", "bullet", "numbered") and _tr(b, translations):
            out.append("> " + b.text)
    # Join list items with single newlines, everything else with blank lines.
    md = []
    for i, chunk in enumerate(out):
        is_item = chunk.startswith("- ") or re.match(r"^\d+[.)] ", chunk)
        prev_item = i > 0 and (out[i - 1].startswith("- ") or re.match(r"^\d+[.)] ", out[i - 1]))
        md.append(("\n" if is_item and prev_item else "\n\n") + chunk if i else chunk)
    return "".join(md) + "\n"


def inline_html(text: str) -> str:
    codes: List[str] = []

    def keep(m):
        codes.append(m.group(1))
        return f"\x00{len(codes) - 1}\x00"

    text = re.sub(r"`([^`]+)`", keep, text)
    text = html.escape(text)
    text = re.sub(r"\*\*\*(.+?)\*\*\*", r"<strong><em>\1</em></strong>", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: f"<code>{html.escape(codes[int(m.group(1))])}</code>", text)


def chapter_to_html_body(ch: Chapter, translations: Dict[str, dict], bilingual: bool = False) -> str:
    parts: List[str] = []
    list_tag: Optional[str] = None

    def close_list():
        nonlocal list_tag
        if list_tag:
            parts.append(f"</{list_tag}>")
            list_tag = None

    for b in ch.blocks:
        t = _tr(b, translations)
        text = t.get("vi", b.text)
        cls = ' class="failed"' if t.get("failed") else ""
        src = f'<div class="src">{inline_html(b.text)}</div>' if bilingual and t and not t.get("failed") else ""
        if b.type in ("bullet", "numbered"):
            tag = "ul" if b.type == "bullet" else "ol"
            if list_tag != tag:
                close_list()
                parts.append(f"<{tag}>")
                list_tag = tag
            if b.type == "numbered":
                text = re.sub(r"^\s*\d+[.)]\s+", "", text)
            parts.append(f"<li{cls}>{inline_html(text)}{src}</li>")
            continue
        close_list()
        if b.type == "heading":
            lvl = min(b.level, 6)
            parts.append(f"<h{lvl}>{inline_html(text)}</h{lvl}>")
        elif b.type == "para":
            parts.append(f"<p{cls}>{inline_html(text)}</p>{src}")
        elif b.type == "code":
            parts.append(f"<pre><code>{html.escape(b.text)}</code></pre>")
        elif b.type == "image":
            parts.append(f'<img src="{b.image}" alt=""/>')
    close_list()
    return "\n".join(parts)


def build_outputs(chapters: List[Chapter], translations: Dict[int, Dict[str, dict]], out_dir: Path,
                  title: str, code_lang: str = "", bilingual: bool = False, epub: bool = True) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []

    md = "\n\n".join(chapter_to_markdown(c, translations.get(c.index, {}), code_lang, bilingual) for c in chapters)
    p = out_dir / "book_vi.md"
    p.write_text(f"# {title}\n\n" + md, encoding="utf-8")
    written.append(p)

    body = "\n".join(chapter_to_html_body(c, translations.get(c.index, {}), bilingual) for c in chapters)
    p = out_dir / "book_vi.html"
    p.write_text(f"<!DOCTYPE html><html lang=\"vi\"><head><meta charset=\"utf-8\"><title>{html.escape(title)}</title>"
                 f"<style>{CSS}</style></head><body>\n{body}\n</body></html>", encoding="utf-8")
    written.append(p)

    if epub:
        try:
            written.append(_build_epub(chapters, translations, out_dir, title))
        except Exception as exc:  # EPUB is optional
            logging.warning("EPUB build failed: %s", exc)
    return written


def _build_epub(chapters: List[Chapter], translations, out_dir: Path, title: str) -> Path:
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier(re.sub(r"\W+", "-", title.lower())[:60] or "book")
    book.set_title(title)
    book.set_language("vi")
    css = epub.EpubItem(uid="style", file_name="style.css", media_type="text/css", content=CSS)
    book.add_item(css)

    items, added_images = [], set()
    for c in chapters:
        body = chapter_to_html_body(c, translations.get(c.index, {}))
        tr = translations.get(c.index, {})
        heading = next((b for b in c.blocks if b.type == "heading"), None)
        ch_title = _vi(heading, tr) if heading else c.title
        item = epub.EpubHtml(title=ch_title, file_name=f"ch_{c.index:03d}.xhtml", lang="vi")
        item.content = body
        item.add_item(css)
        book.add_item(item)
        items.append(item)
        for b in c.blocks:
            if b.type == "image" and b.image not in added_images:
                img_path = out_dir / b.image
                if img_path.exists():
                    book.add_item(epub.EpubItem(uid=Path(b.image).stem, file_name=b.image,
                                                media_type="image/png", content=img_path.read_bytes()))
                    added_images.add(b.image)

    book.toc = items
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + items
    p = out_dir / "book_vi.epub"
    epub.write_epub(str(p), book)
    return p
