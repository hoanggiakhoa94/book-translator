"""Quality pass after translation: polish (terminology), score (embeddings), review (stronger model).

All three work on <work>/translated/ch_XXX.json in place and never touch code blocks.
- polish: deterministic fixes from glossary.txt (mapped terms left in English, English plurals of
  keep-terms, `name` + noun word order, 'wrong => right' rules).
- score:  cosine similarity of source vs translation with a multilingual embedding model (bge-m3);
  low scores mark likely meaning errors, omissions or shifted segments.
- review: a stronger local model checks only the flagged segments and returns a corrected
  translation, which must pass the same validation as normal translation.
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import httpx

from pdf_translator.extractor import Block, Chapter
from pdf_translator.ollama_client import OllamaClient
from pdf_translator.translator import (
    INLINE_CODE_RE, NUM_PREFIX_RE, TRANSLATABLE, URL_RE, build_term_regex, capitalize_sentences,
    load_fix_rules, load_glossary, protect, required_terms, restore, term_alternatives, validate,
)

# Never rewrite inline code, URLs or path-like tokens (swift-algorithm-club, a/b.swift).
CODE_SPLIT_RE = re.compile(r"(`[^`]*`|https?://\S+|www\.\S+|\S+\.(?:com|org|net|io|dev)\S*)")
WORD_L, WORD_R = r"(?<![\w/.-])", r"(?![\w/-]|\.\w)"
# Vietnamese nouns that go before a name: "`remove` phương thức" -> "phương thức `remove`".
NOUNS_BEFORE_NAME = ["phương thức", "hàm", "thuộc tính", "biến", "kiểu", "lớp", "tham số", "node",
                     "protocol", "array", "struct", "class", "enum", "extension", "closure", "dictionary"]


# English glosses kept on purpose: "(dense graph)", "**amortized cost**". Left alone when they hold no
# Vietnamese letter.
ENGLISH_SPAN_RE = re.compile(r"(\([^()]*\)|\*\*[^*]+\*\*|\*[^*]+\*)")
VI_LETTER_RE = re.compile(r"[ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]", re.I)


def _outside_code(text: str, fn) -> str:
    """Apply fn to the parts of text that are not `inline code`, URLs or English-only glosses."""
    def plain(part: str) -> str:
        spans = ENGLISH_SPAN_RE.split(part)
        return "".join(s if i % 2 and not VI_LETTER_RE.search(s) else fn(s) for i, s in enumerate(spans))
    return "".join(p if i % 2 else plain(p) for i, p in enumerate(CODE_SPLIT_RE.split(text)))


def _load_pairs(work: Path, chapters: List[Chapter]):
    """Yield (chapter, data, block, record) for every translated text block."""
    for ch in chapters:
        p = work / "translated" / f"ch_{ch.index:03d}.json"
        if not p.exists():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        for b in ch.blocks:
            rec = data.get(b.id)
            if b.type in TRANSLATABLE and rec and rec.get("src") == b.text:
                yield ch, data, b, rec


def _save(work: Path, ch: Chapter, data: dict) -> None:
    p = work / "translated" / f"ch_{ch.index:03d}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


# --------------------------------------------------------------------------- polish

class Polisher:
    def __init__(self, work: Path):
        glossary = work / "glossary.txt"
        self.keep, self.mapped = load_glossary(glossary)
        self.fix_rules = load_fix_rules(glossary)
        # Whole words only: "nút con" must not match inside a longer word.
        self.fix_res = [(re.compile((WORD_L if a[:1].isalnum() else "") + re.escape(a)
                                    + (r"(?!\w)" if a[-1:].isalnum() else "")), a, b) for a, b in self.fix_rules]
        nouns = "|".join(re.escape(n) for n in NOUNS_BEFORE_NAME)
        self.order_re = re.compile(r"(`[^`]+`) (" + nouns + r")\b(?! `)")
        # Lower-case English plurals of keep-terms ("các nodes" -> "các node"); Vietnamese has no plural.
        plural = [t for t in self.keep if t.islower() and not t.endswith("s")]  # "linked lists" too
        self.plural_re = (re.compile(WORD_L + "(" + "|".join(map(re.escape, plural)) + ")s" + WORD_R)
                          if plural else None)
        # Mapped terms the model left in English ("element" -> "phần tử"). Lower-case only:
        # a capitalized word is usually a type name (`Element`).
        keep_re = build_term_regex(self.keep)
        # Keep-English terms are masked so "binary search tree" never becomes "binary search cây".
        self.keep_split = re.compile("(" + keep_re.pattern + ")", re.IGNORECASE) if keep_re else None
        # Multi-word terms also match with a capital first letter ("Merge sort" at a sentence start;
        # otherwise only "sort" would be replaced: "Merge sắp xếp"). Single capitalized words are
        # usually type names (`Tree`), so those stay case-sensitive.
        def term_rx(k):
            head = f"[{k[0].upper()}{k[0]}]" if " " in k else re.escape(k[0])
            return re.compile(WORD_L + head + re.escape(k[1:]) + "s?" + WORD_R)
        self.mapped_re = [(term_rx(k), k, term_alternatives(v)[0])
                          for k, v in sorted(self.mapped.items(), key=lambda kv: -len(kv[0])) if k.islower()]

    def fix(self, text: str) -> Tuple[str, Counter]:
        counts: Counter = Counter()

        def sub(pattern, repl, label, s):
            new, n = pattern.subn(repl, s)
            counts[label] += n
            return new

        out = text
        for rx, a, b in self.fix_res:
            out = _outside_code(out, lambda s, rx=rx, a=a, b=b: sub(rx, b, f"{a} => {b}", s))
        if self.plural_re:
            out = _outside_code(out, lambda s: sub(self.plural_re, r"\1", "English plural", s))
        def unkept(fn):
            if not self.keep_split:
                return fn
            return lambda s: "".join(p if i % 2 else fn(p) for i, p in enumerate(self.keep_split.split(s)))
        for rx, k, vi in self.mapped_re:
            repl = (lambda m, vi=vi: vi[:1].upper() + vi[1:] if m.group(0)[:1].isupper() else vi)
            out = _outside_code(out, unkept(lambda s, rx=rx, k=k, repl=repl, vi=vi: sub(rx, repl, f"{k} -> {vi}", s)))
        out = sub(self.order_re, r"\2 \1", "`name` noun -> noun `name`", out)
        return out, counts

    def run(self, work: Path, chapters: List[Chapter]) -> Counter:
        total: Counter = Counter()
        dirty = {}
        for ch, data, b, rec in _load_pairs(work, chapters):
            if rec.get("failed"):
                continue
            new, counts = self.fix(rec["vi"])
            if new != rec["vi"]:
                # Moving a noun to the front can leave a lower-case sentence start.
                if rec["vi"][:1].isupper() or b.text[:1].isupper():
                    new = capitalize_sentences(new) if b.type != "heading" else new[:1].upper() + new[1:]
                rec["vi"] = new
                total.update(counts)
                dirty[ch.index] = (ch, data)
        for ch, data in dirty.values():
            _save(work, ch, data)
        return +total


# --------------------------------------------------------------------------- score

def _plain(text: str) -> str:
    """Text for embedding: drop markdown markers, keep words and code names."""
    text = re.sub(r"[*_`#>]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _cos(a: List[float], b: List[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class Scorer:
    def __init__(self, model: str = "bge-m3", host: str = "http://localhost:11434", batch: int = 32):
        self.model, self.host, self.batch = model, host.rstrip("/"), batch
        self.client = httpx.Client(timeout=600)

    def embed(self, texts: List[str]) -> List[List[float]]:
        out = []
        for i in range(0, len(texts), self.batch):
            r = self.client.post(f"{self.host}/api/embed", json={"model": self.model, "input": texts[i:i + self.batch],
                                                                  "keep_alive": "10m"})
            r.raise_for_status()
            out += r.json()["embeddings"]
        return out

    def run(self, work: Path, chapters: List[Chapter], min_chars: int = 30) -> List[dict]:
        """Return one record per scored segment: {id, chapter, score, reasons}, saved to quality/scores.json."""
        pairs = [(ch, b, rec) for ch, _, b, rec in _load_pairs(work, chapters) if len(b.text) >= min_chars]
        t0 = time.time()
        src_vec = self.embed([_plain(b.text) for _, b, _ in pairs])
        vi_vec = self.embed([_plain(rec["vi"]) for _, _, rec in pairs])
        logging.info("Embedded %d segment pairs in %.0fs", len(pairs), time.time() - t0)

        keep, mapped = load_glossary(work / "glossary.txt")
        keep_re = build_term_regex(keep)
        results = []
        for (ch, b, rec), sv, vv in zip(pairs, src_vec, vi_vec):
            reasons = []
            if rec.get("failed"):
                reasons.append("translation failed")
            # Mapped term in the source but its Vietnamese form missing in the translation.
            for en, alts in required_terms(b.text, keep_re, mapped):
                if not any(a.lower() in rec["vi"].lower() for a in alts):
                    reasons.append(f"'{en}' should be '{alts[0]}'")
            strip = lambda x: re.sub(r"`[^`]*`|https?://\S+", "", x)
            if sorted(re.findall(r"\d+", strip(b.text))) != sorted(re.findall(r"\d+", strip(rec["vi"]))):
                reasons.append("numbers differ")
            results.append({"id": b.id, "chapter": ch.index, "score": round(_cos(sv, vv), 4), "reasons": reasons,
                            "reviewed": bool(rec.get("reviewed"))})
        (work / "quality").mkdir(exist_ok=True)
        (work / "quality" / "scores.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
        return results


def flag(results: List[dict], threshold: Optional[float], percent: float) -> List[dict]:
    """Segments to review: lowest `percent` % by score (or below `threshold`) plus any with reasons."""
    scored = sorted(results, key=lambda r: r["score"])
    cut = threshold if threshold is not None else (scored[max(0, int(len(scored) * percent / 100) - 1)]["score"]
                                                   if scored else 0)
    return [r for r in scored if not r["reviewed"] and (r["score"] <= cut or r["reasons"])]


# --------------------------------------------------------------------------- review

REVIEW_PROMPT = """You are a senior technical editor reviewing an English -> Vietnamese translation of a programming book.

You get the English source, the current Vietnamese translation, and the previous paragraph for context.
Check ONLY for real problems: wrong meaning, missing or added information, wrong technical sense, \
text from another paragraph, or Vietnamese that is clearly unnatural. Ignore small style preferences.

Rules for a corrected translation:
- Copy every [[...]] exactly (hidden code like [[c3]] and English keywords like [[array]]), each exactly once.
- Keep **bold** / *italic* markers and a leading list number like "2.".
- Use "bạn" for "you". {glossary}

Answer with JSON only:
{{"ok": true}}  if the translation is correct, or
{{"ok": false, "problem": "<short reason in Vietnamese>", "fixed": "<the full corrected Vietnamese translation>"}}"""


def _protect_translation(vi: str, saved: Dict[int, str], term_re) -> str:
    """Put the same [[cN]] placeholders back into an existing translation so the reviewer must keep them."""
    by_code = {code: n for n, code in saved.items()}
    vi = INLINE_CODE_RE.sub(lambda m: f"[[c{by_code[m.group(0)]}]]" if m.group(0) in by_code else m.group(0), vi)
    vi = URL_RE.sub(lambda m: f"[[c{by_code[m.group(0)]}]]" if m.group(0) in by_code else m.group(0), vi)
    if term_re is not None:
        vi = term_re.sub(lambda m: f"[[{m.group(0)}]]", vi)
    return vi


def _parse_json(raw: str) -> Optional[dict]:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


class Reviewer:
    def __init__(self, client: OllamaClient, work: Path):
        self.client, self.work = client, work
        self.keep, self.mapped = load_glossary(work / "glossary.txt")
        self.term_re = build_term_regex(self.keep)
        self.stats = Counter()

    def _prompt(self, src: str) -> str:
        mapped = [f"{en} -> {alts[0]}" for en, alts in required_terms(src, self.term_re, self.mapped)]
        return REVIEW_PROMPT.format(glossary=("Always translate: " + "; ".join(mapped) + ".") if mapped else "")

    def review_block(self, block: Block, rec: dict, prev_src: str):
        """(problem, fixed_vi) when the reviewer fixed a problem, None when the text is fine,
        "unchecked" when no valid answer came back."""
        src, saved = protect(block.text, self.term_re)
        cur = _protect_translation(rec["vi"], saved, self.term_re)
        user = f"Previous paragraph (context only):\n{prev_src or '-'}\n\nEnglish:\n{src}\n\nVietnamese:\n{cur}"
        for attempt in range(2):
            ans = _parse_json(self.client.chat(self._prompt(block.text), user))
            if ans is None:
                self.stats["bad json"] += 1
                continue
            if ans.get("ok") is True or not ans.get("fixed"):
                return None
            fixed = str(ans["fixed"]).strip()
            if not re.match(r"[-*] ", src):
                fixed = re.sub(r"^[-*] +", "", fixed)  # reviewer sometimes adds a list bullet
            if not NUM_PREFIX_RE.match(src):
                fixed = NUM_PREFIX_RE.sub("", fixed, count=1).lstrip()  # ...or a list number
            if fixed == cur or restore(fixed, saved) == rec["vi"]:
                return None  # claimed a problem but changed nothing (maybe only dropped [[term]] marks)
            # A fix much longer than both source and current text is a hallucinated paragraph.
            if len(fixed) > max(len(cur), len(src)) * 1.8 + 30:
                self.stats["fix rejected"] += 1
                logging.warning("Review fix for %s rejected: too long", block.id)
                continue
            err = validate(src, fixed, list(saved), required=required_terms(block.text, self.term_re, self.mapped))
            if err:
                self.stats["fix rejected"] += 1
                logging.warning("Review fix for %s rejected: %s", block.id, err)
                continue
            m_num = NUM_PREFIX_RE.match(src)
            if m_num and not NUM_PREFIX_RE.match(fixed):
                fixed = m_num.group(0).strip() + " " + fixed
            return str(ans.get("problem", "")).strip(), restore(fixed, saved)
        return "unchecked"  # no usable answer: leave it for the next review run

    def run(self, chapters: List[Chapter], flagged: List[dict]) -> List[dict]:
        want = {f["id"]: f for f in flagged}
        changes = []
        t0 = time.time()
        for ch in chapters:
            p = self.work / "translated" / f"ch_{ch.index:03d}.json"
            if not p.exists():
                continue
            data = json.loads(p.read_text(encoding="utf-8"))
            prev, dirty = "", False
            for b in ch.blocks:
                if b.type not in TRANSLATABLE:
                    continue
                rec = data.get(b.id)
                if b.id in want and rec and not rec.get("reviewed"):
                    self.stats["checked"] += 1
                    res = self.review_block(b, rec, prev)
                    if res == "unchecked":
                        self.stats["unchecked"] += 1
                    elif res:
                        problem, fixed = res
                        changes.append({"id": b.id, "src": b.text, "before": rec["vi"], "after": fixed,
                                        "problem": problem, "score": want[b.id]["score"]})
                        rec.update({"vi": fixed, "reviewed": True, "review_problem": problem,
                                    "vi_before_review": rec["vi"]})
                        rec.pop("failed", None)
                        self.stats["fixed"] += 1
                        dirty = True
                    else:
                        rec["reviewed"] = True
                        dirty = True
                    if self.stats["checked"] % 10 == 0:
                        logging.info("  reviewed %d/%d, fixed %d (%.0fs)", self.stats["checked"], len(want),
                                     self.stats["fixed"], time.time() - t0)
                prev = b.text
            if dirty:
                _save(self.work, ch, data)
        (self.work / "quality").mkdir(exist_ok=True)
        log = self.work / "quality" / "review_changes.json"
        old = json.loads(log.read_text(encoding="utf-8")) if log.exists() else []
        log.write_text(json.dumps(old + changes, ensure_ascii=False, indent=1), encoding="utf-8")
        return changes
