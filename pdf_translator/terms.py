"""Terminology consistency report: how was each English term translated across the book?

For an English term T, take the translations of all segments whose source contains T and find the
Vietnamese word n-grams that are much more frequent there than in the rest of the book (lift). Those
n-grams are the renderings the model used for T. Several strong candidates = inconsistent terminology.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Dict, List, Tuple

from pdf_translator.translator import load_glossary

# Domain terms worth checking besides glossary entries. Extend per book.
CANDIDATES = [
    "neighbor", "vertex", "vertices", "edge", "child", "children", "parent", "root", "leaf", "subtree",
    "sibling", "tail", "head", "pivot", "queue", "stack", "heap", "graph", "undirected", "directed",
    "weight", "path", "traversal", "traverse", "index", "partition", "swap", "recursion", "recursive",
    "base case", "iterate", "depth", "height", "level", "priority", "comparator", "implementation",
    "interface", "conform", "constraint", "challenge", "solution", "node", "tree", "binary search",
    "sort", "sorted", "merge", "bucket", "adjacency list", "adjacency matrix", "spanning tree",
    "shortest path", "cost", "visited", "dequeue", "enqueue", "push", "pop", "peek", "insertion",
    "removal", "lookup", "amortized", "overhead", "trade-off", "playground", "starter project",
]

TOKEN_RE = re.compile(r"[a-zà-ỹđ]+", re.I)
STOP = set("và của là các một những cho với trong được để này đó khi có không bạn thì sẽ đã từ như vào ra "
           "nó tại theo trên dưới cũng hay hoặc rằng nếu vì nên mà".split())


def _tokens(vi: str) -> List[str]:
    vi = re.sub(r"`[^`]*`|https?://\S+|\*", " ", vi.lower())
    return TOKEN_RE.findall(vi)


def _ngrams(tokens: List[str], max_n: int = 3) -> set:
    out = set()
    for n in range(1, max_n + 1):
        for i in range(len(tokens) - n + 1):
            g = tokens[i:i + n]
            if g[0] in STOP or g[-1] in STOP:
                continue
            out.add(" ".join(g))
    return out


def term_report(work: Path, terms: List[str] = None, top: int = 4, min_segments: int = 4) -> List[dict]:
    pairs: List[Tuple[str, str]] = []
    for p in sorted((work / "translated").glob("ch_*.json")):
        for rec in json.loads(p.read_text(encoding="utf-8")).values():
            if not rec.get("failed"):
                pairs.append((rec["src"], rec["vi"]))
    grams = [_ngrams(_tokens(vi)) for _, vi in pairs]
    df = Counter(g for gs in grams for g in gs)
    total = len(pairs)

    keep, mapped = load_glossary(work / "glossary.txt")
    terms = terms or sorted(set(CANDIDATES) | set(mapped))
    report = []
    for term in terms:
        rx = re.compile(r"(?<![\w-])" + re.escape(term) + r"(?:e?s)?(?![\w-])", re.I)
        hit = [i for i, (src, _) in enumerate(pairs) if rx.search(re.sub(r"`[^`]*`", " ", src))]
        if len(hit) < min_segments:
            continue
        local = Counter(g for i in hit for g in grams[i])
        cands = []
        for g, c in local.items():
            if c < 2:
                continue
            lift = (c / len(hit)) / (df[g] / total)
            if lift >= 3:
                cands.append((c * math.log(lift), g, c))
        cands.sort(reverse=True)
        # Drop n-grams contained in a stronger candidate ("cạnh" inside "các cạnh").
        chosen: List[Tuple[str, int]] = []
        for _, g, c in cands:
            if any(g in h or h in g for h, _ in chosen):
                continue
            chosen.append((g, c))
            if len(chosen) >= top:
                break
        report.append({"term": term, "segments": len(hit), "renderings": chosen,
                       "glossary": mapped.get(term) or ("(giữ nguyên)" if term in keep else "")})
    return report


def format_report(report: List[dict]) -> str:
    lines = ["| Thuật ngữ | Số đoạn | Glossary | Các cách dịch tìm thấy (số đoạn) |", "|---|---|---|---|"]
    for r in sorted(report, key=lambda r: -r["segments"]):
        cand = " · ".join(f"{g} ({c})" for g, c in r["renderings"]) or "-"
        glossary = r["glossary"].replace("|", " / ")  # "a|b" alternatives would break the table
        lines.append(f"| {r['term']} | {r['segments']} | {glossary} | {cand} |")
    return "\n".join(lines)
