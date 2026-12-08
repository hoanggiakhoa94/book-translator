"""Benchmark a translation setup on segments with reviewed reference translations.

The reference set lives in <work>/quality/bench_refs.json: {block_id: {chapter, page, src, ref}}.
Each run translates exactly those blocks (in book order, so context is realistic) into
<work>/bench/<name>/ and scores them:
- chrF: character n-gram F-score against the reference (0-100, higher is better).
- smells: countable style/terminology problems seen in real reviews.
- failed segments and wall time.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List

from pdf_translator.extractor import Chapter, load_chapter

# Problems found by human review that a regex can count. Applied outside `inline code`.
SMELLS = {
    "`name` noun order": r"`[^`]+` (?:phương thức|hàm|thuộc tính|biến|kiểu|lớp|node|protocol|array)\b",
    "English plural": r"\b(?:arrays|nodes|protocols|stacks|queues|collections|pointers|extensions|closures|linked lists)\b",
    "English mapped term": r"\b(?:elements?|functions?|methods?|algorithms?)\b",
    "calque phrase": r"Bạn nên thấy|Hãy thử nó|Bạn trước tiên|được biết đến như|, tương ứng|Điều dễ dàng nhất|Khởi viết",
    "graph not đồ thị": r"\bgraphs?\b",
}


def _ngrams(text: str, n: int) -> Counter:
    s = re.sub(r"\s+", "", text)
    return Counter(s[i:i + n] for i in range(len(s) - n + 1))


def chrf(hyps: List[str], refs: List[str], max_n: int = 6, beta: float = 2.0) -> float:
    """Corpus-level chrF (as in sacrebleu: whitespace removed, n = 1..6, beta = 2)."""
    precs, recs = [], []
    for n in range(1, max_n + 1):
        match = hyp_total = ref_total = 0
        for h, r in zip(hyps, refs):
            hc, rc = _ngrams(h, n), _ngrams(r, n)
            match += sum((hc & rc).values())
            hyp_total += sum(hc.values())
            ref_total += sum(rc.values())
        precs.append(match / hyp_total if hyp_total else 0.0)
        recs.append(match / ref_total if ref_total else 0.0)
    p, r = sum(precs) / max_n, sum(recs) / max_n
    if p + r == 0:
        return 0.0
    return 100 * (1 + beta ** 2) * p * r / (beta ** 2 * p + r)


def count_smells(text: str) -> Counter:
    plain = re.sub(r"`[^`]*`|https?://\S+", " ", text)
    c = Counter()
    for name, rx in SMELLS.items():
        target = text if name.startswith("`") else plain
        c[name] += len(re.findall(rx, target))
    return c


def bench_chapters(work: Path, refs: Dict[str, dict]) -> List[Chapter]:
    """Chapters holding only the reference blocks, in book order."""
    out = []
    for idx in sorted({r["chapter"] for r in refs.values()}):
        ch = load_chapter(work / "extracted" / f"ch_{idx:03d}.json")
        ch.blocks = [b for b in ch.blocks if b.id in refs]
        out.append(ch)
    return out


def score_run(run_dir: Path, refs: Dict[str, dict]) -> dict:
    tr: Dict[str, dict] = {}
    for p in (run_dir / "translated").glob("ch_*.json"):
        tr.update(json.loads(p.read_text(encoding="utf-8")))
    ids = [k for k in refs if k in tr]
    hyps = [tr[k]["vi"] for k in ids]
    smells = Counter()
    for h in hyps:
        smells.update(count_smells(h))
    ref_smells = Counter()
    for k in ids:
        ref_smells.update(count_smells(refs[k]["ref"]))
    return {
        "segments": len(ids),
        "missing": len(refs) - len(ids),
        "failed": sum(1 for k in ids if tr[k].get("failed")),
        "chrF": round(chrf(hyps, [refs[k]["ref"] for k in ids]), 2),
        "smells": sum(smells.values()),
        "smells_by_kind": dict(smells),
        "ref_smells": sum(ref_smells.values()),
    }


def run_bench(work: Path, name: str, make_translator, polish: bool = True) -> dict:
    """make_translator(run_dir) -> ChapterTranslator. Returns the score dict (also saved as score.json)."""
    from pdf_translator.quality import Polisher

    refs = json.loads((work / "quality" / "bench_refs.json").read_text(encoding="utf-8"))
    run_dir = work / "bench" / name
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    shutil.copy(work / "glossary.txt", run_dir / "glossary.txt")
    chapters = bench_chapters(work, refs)

    tr = make_translator(run_dir)
    t0 = time.time()
    for ch in chapters:
        tr.translate_chapter(ch)
    seconds = time.time() - t0
    if polish:
        Polisher(run_dir).run(run_dir, chapters)
    score = score_run(run_dir, refs)
    score.update({"name": name, "seconds": round(seconds), "model_calls": tr.stats["chunks"]})
    (run_dir / "score.json").write_text(json.dumps(score, ensure_ascii=False, indent=1), encoding="utf-8")
    logging.info("Bench %s: chrF %.2f, smells %d (reference %d), failed %d, %ds",
                 name, score["chrF"], score["smells"], score["ref_smells"], score["failed"], seconds)
    return score
