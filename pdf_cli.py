"""Dịch sách PDF kỹ thuật (Anh -> Việt) bằng model local qua Ollama.

Ví dụ:
    # Chia PDF thành file nhỏ theo chương (hoặc --pages-per-file 20)
    python pdf_cli.py split book.pdf -o out/split

    # Làm tất cả: trích xuất -> dịch -> xuất MD/HTML/EPUB (dừng giữa chừng được, chạy lại sẽ tiếp tục)
    python pdf_cli.py run book.pdf -o out/book

    # Chỉ thử vài trang / vài chương
    python pdf_cli.py run book.pdf -o out/test --pages 23-32
    python pdf_cli.py run book.pdf -o out/book --chapters 8-10
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

from pdf_translator.extractor import PdfExtractor, Chapter, save_chapter, load_chapter
from pdf_translator.splitter import split_by_chapter, split_by_pages


def _range(text: Optional[str]) -> Optional[Tuple[int, int]]:
    if not text:
        return None
    a, _, b = text.partition("-")
    return int(a), int(b or a)


def _select(chapters: List[Chapter], chapters_rng, pages_rng) -> List[Chapter]:
    out = []
    for ch in chapters:
        if chapters_rng and not (chapters_rng[0] <= ch.index <= chapters_rng[1]):
            continue
        if pages_rng:
            start, end = max(ch.start_page, pages_rng[0]), min(ch.end_page, pages_rng[1])
            if start > end:
                continue
            ch.start_page, ch.end_page = start, end
        out.append(ch)
    return out


def cmd_split(args) -> None:
    out = Path(args.output)
    if args.pages_per_file:
        paths = split_by_pages(Path(args.pdf), out, args.pages_per_file)
    else:
        paths = split_by_chapter(Path(args.pdf), out)
    print(f"Đã tạo {len(paths)} file trong {out}")


def do_extract(args) -> List[Chapter]:
    work = Path(args.output)
    ex = PdfExtractor(Path(args.pdf))
    chapters = _select(ex.chapter_ranges(include_front=args.include_front),
                       _range(args.chapters), _range(args.pages))
    for ch in chapters:
        ex.extract_chapter(ch, work / "images")
        save_chapter(ch, work / "extracted")
        counts = {}
        for b in ch.blocks:
            counts[b.type] = counts.get(b.type, 0) + 1
        logging.info("Extracted ch %d '%s' p%d-%d: %s", ch.index, ch.title, ch.start_page, ch.end_page, counts)
    (work / "title.txt").write_text(args.title or Path(args.pdf).stem, encoding="utf-8")
    return chapters


def _load_extracted(work: Path, chapters_rng) -> List[Chapter]:
    chapters = [load_chapter(p) for p in sorted((work / "extracted").glob("ch_*.json"))]
    if chapters_rng:
        chapters = [c for c in chapters if chapters_rng[0] <= c.index <= chapters_rng[1]]
    if not chapters:
        sys.exit("Chưa có dữ liệu trích xuất. Chạy lệnh 'extract' hoặc 'run' trước.")
    return chapters


def do_translate(args, chapters: List[Chapter]) -> None:
    from pdf_translator.ollama_client import OllamaClient
    from pdf_translator.translator import ChapterTranslator

    client = OllamaClient(model=args.model, host=args.host, temperature=args.temperature, num_ctx=args.num_ctx)
    client.check()
    tr = ChapterTranslator(client, Path(args.output), max_chars=args.chunk_chars, style=args.style,
                           context=args.context)
    t0 = time.time()
    for ch in chapters:
        if args.retry_failed:
            tr.retry_failed(ch)
        else:
            tr.translate_chapter(ch, redo=args.redo)
    s = tr.stats
    logging.info("Done: %d chunks, %d segments, %d failed, %.0fs", s["chunks"], s["segments"], s["failed"],
                 time.time() - t0)


def do_polish(args, chapters: List[Chapter]) -> None:
    from pdf_translator.quality import Polisher

    counts = Polisher(Path(args.output)).run(Path(args.output), chapters)
    logging.info("Polish: %d fixes", sum(counts.values()))
    for rule, n in counts.most_common():
        logging.info("  %5d  %s", n, rule)


def do_score(args, chapters: List[Chapter]):
    from pdf_translator.quality import Scorer, flag

    work = Path(args.output)
    results = Scorer(model=args.embed_model, host=args.host).run(work, chapters)
    scores = sorted(r["score"] for r in results)
    if scores:
        q = lambda f: scores[min(len(scores) - 1, int(len(scores) * f))]
        logging.info("Scores: min %.3f  p1 %.3f  p5 %.3f  p10 %.3f  median %.3f", scores[0], q(.01), q(.05), q(.10), q(.5))
    flagged = flag(results, args.threshold, args.percent)
    (work / "quality" / "flagged.json").write_text(json.dumps(flagged, ensure_ascii=False, indent=1), encoding="utf-8")
    logging.info("Flagged %d/%d segments -> %s", len(flagged), len(results), work / "quality" / "flagged.json")
    return flagged


def do_review(args, chapters: List[Chapter]) -> None:
    from pdf_translator.ollama_client import OllamaClient
    from pdf_translator.quality import Reviewer

    work = Path(args.output)
    flagged_file = work / "quality" / "flagged.json"
    if not flagged_file.exists():
        sys.exit("Chưa có quality/flagged.json. Chạy lệnh 'score' trước.")
    flagged = json.loads(flagged_file.read_text(encoding="utf-8"))
    client = OllamaClient(model=args.model, host=args.host, temperature=0.1, num_ctx=args.num_ctx)
    client.check()
    reviewer = Reviewer(client, work)
    changes = reviewer.run(chapters, flagged)
    logging.info("Review: %s. Changes logged in %s", dict(reviewer.stats), work / "quality" / "review_changes.json")
    if changes:
        do_polish(args, chapters)


def do_terms(args) -> None:
    from pdf_translator.terms import format_report, term_report

    work = Path(args.output)
    table = format_report(term_report(work, args.term))
    (work / "quality").mkdir(exist_ok=True)
    (work / "quality" / "terms_report.md").write_text(table + "\n", encoding="utf-8")
    print(table)


def do_bench(args) -> None:
    from pdf_translator.bench import run_bench
    from pdf_translator.ollama_client import OllamaClient
    from pdf_translator.translator import ChapterTranslator

    work = Path(args.output)
    client = OllamaClient(model=args.model, host=args.host, temperature=args.temperature, num_ctx=args.num_ctx)
    client.check()
    name = args.name or args.model.replace(":", "-")
    run_bench(work, name, lambda run_dir: ChapterTranslator(client, run_dir, max_chars=args.chunk_chars,
                                                           style=args.style, context=args.context))
    print(f"{'run':28} {'chrF':>6} {'smells':>6} {'failed':>6} {'time':>6}")
    for f in sorted((work / "bench").glob("*/score.json")):
        r = json.loads(f.read_text(encoding="utf-8"))
        print(f"{r['name']:28} {r['chrF']:6.2f} {r['smells']:6d} {r['failed']:6d} {r['seconds']:5d}s")


def do_build(args, chapters: List[Chapter]) -> None:
    import json
    from pdf_translator.renderer import build_outputs

    work = Path(args.output)
    translations = {}
    for ch in chapters:
        p = work / "translated" / f"ch_{ch.index:03d}.json"
        translations[ch.index] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    title_file = work / "title.txt"
    title = args.title or (title_file.read_text(encoding="utf-8") if title_file.exists() else "Book")
    for p in build_outputs(chapters, translations, work, title, code_lang=args.code_lang,
                           bilingual=args.bilingual, epub=not args.no_epub):
        print(f"Đã xuất: {p}")


def main() -> None:
    # Windows consoles default to a legacy code page that cannot print Vietnamese.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Dịch sách PDF kỹ thuật Anh -> Việt bằng Ollama (local)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p, need_pdf=True):
        if need_pdf:
            p.add_argument("pdf", help="Đường dẫn file PDF")
        p.add_argument("-o", "--output", required=True, help="Thư mục làm việc / đầu ra")
        p.add_argument("--chapters", help="Khoảng chương, vd 4-6")
        p.add_argument("--pages", help="Khoảng trang PDF (đánh số từ 1), vd 23-32")
        p.add_argument("--title", help="Tên sách")
        p.add_argument("--include-front", action="store_true", help="Dịch cả phần trước chương đầu (bìa, mục lục)")

    def model_opts(p):
        p.add_argument("--model", default="gemma3:12b")
        p.add_argument("--host", default="http://localhost:11434")
        p.add_argument("--temperature", type=float, default=0.2)
        p.add_argument("--num-ctx", type=int, default=8192)
        p.add_argument("--chunk-chars", type=int, default=2000, help="Số ký tự nguồn tối đa mỗi lần gửi model")
        p.add_argument("--retry-failed", action="store_true", help="Dịch lại các đoạn bị lỗi")
        p.add_argument("--style", action="store_true", help="Thêm hướng dẫn văn phong + ví dụ vào prompt")
        p.add_argument("--redo", action="store_true",
                       help="Dịch lại mọi đoạn (trừ đoạn đã review), vd sau khi đổi model/prompt/glossary")
        p.add_argument("--context", type=int, default=2,
                       help="Gửi kèm N đoạn đã dịch ngay trước làm ngữ cảnh (0 = tắt; đo trên bộ chuẩn: 2 tốt nhất)")

    def build_opts(p):
        p.add_argument("--code-lang", default="swift", help="Ngôn ngữ cho khối code trong Markdown")
        p.add_argument("--bilingual", action="store_true", help="Hiện kèm bản gốc tiếng Anh dưới mỗi đoạn")
        p.add_argument("--no-epub", action="store_true")

    p = sub.add_parser("split", help="Chia PDF thành file nhỏ")
    p.add_argument("pdf")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--pages-per-file", type=int, help="Chia theo N trang thay vì theo chương")
    p.set_defaults(func=cmd_split)

    p = sub.add_parser("extract", help="Trích xuất PDF thành các khối theo chương")
    common(p)
    p.set_defaults(func=lambda a: do_extract(a))

    p = sub.add_parser("translate", help="Dịch dữ liệu đã trích xuất")
    common(p, need_pdf=False)
    model_opts(p)
    p.set_defaults(func=lambda a: do_translate(a, _load_extracted(Path(a.output), _range(a.chapters))))

    load = lambda a: _load_extracted(Path(a.output), _range(a.chapters))

    p = sub.add_parser("polish", help="Thống nhất thuật ngữ trong bản dịch theo glossary.txt")
    common(p, need_pdf=False)
    p.set_defaults(func=lambda a: do_polish(a, load(a)))

    p = sub.add_parser("score", help="Chấm điểm bản dịch bằng embedding, đánh dấu đoạn đáng ngờ")
    common(p, need_pdf=False)
    p.add_argument("--host", default="http://localhost:11434")
    p.add_argument("--embed-model", default="bge-m3")
    p.add_argument("--percent", type=float, default=5, help="Đánh dấu N%% đoạn có điểm thấp nhất")
    p.add_argument("--threshold", type=float, help="Hoặc đánh dấu mọi đoạn có điểm <= ngưỡng này")
    p.set_defaults(func=lambda a: do_score(a, load(a)))

    p = sub.add_parser("review", help="Model mạnh hơn kiểm tra và sửa các đoạn đã đánh dấu")
    common(p, need_pdf=False)
    p.add_argument("--model", default="gemma3:27b")
    p.add_argument("--host", default="http://localhost:11434")
    p.add_argument("--num-ctx", type=int, default=4096)
    p.set_defaults(func=lambda a: do_review(a, load(a)))

    p = sub.add_parser("terms", help="Báo cáo mỗi thuật ngữ được dịch thành những cách nào (quality/terms_report.md)")
    common(p, need_pdf=False)
    p.add_argument("--term", action="append", help="Chỉ xem các thuật ngữ này (lặp lại được)")
    p.set_defaults(func=do_terms)

    p = sub.add_parser("bench", help="Đo chất lượng một cấu hình dịch trên bộ chuẩn (quality/bench_refs.json)")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--name", help="Tên lần chạy (mặc định: tên model)")
    model_opts(p)
    p.set_defaults(func=do_bench)

    p = sub.add_parser("build", help="Xuất Markdown/HTML/EPUB")
    common(p, need_pdf=False)
    build_opts(p)
    p.set_defaults(func=lambda a: do_build(a, _load_extracted(Path(a.output), _range(a.chapters))))

    p = sub.add_parser("run", help="Trích xuất + dịch + xuất file")
    common(p)
    model_opts(p)
    build_opts(p)

    def run(a):
        chapters = do_extract(a)
        do_translate(a, chapters)
        do_polish(a, chapters)
        do_build(a, chapters)
    p.set_defaults(func=run)

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    args.func(args)


if __name__ == "__main__":
    main()
