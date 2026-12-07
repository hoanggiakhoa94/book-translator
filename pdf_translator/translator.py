"""Translate extracted chapters chunk by chunk with protection for code and keywords.

- Code blocks and images are never sent to the model.
- Inline code (`...`) and URLs are replaced by placeholders [[c1]], [[c2]]... before sending
  and restored afterwards, so the model can't change them.
- IT keywords from the glossary are kept in English via the prompt (only the terms that
  appear in the current chunk are listed, to keep the prompt short).
- Each output segment is validated (placeholders, bold markers, actually translated);
  failed chunks are retried, then split into single paragraphs.
- Progress is saved after every chunk, so the job can be stopped and resumed.
"""
from __future__ import annotations

import collections
import json
import logging
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from pdf_translator.extractor import Block, Chapter
from pdf_translator.ollama_client import OllamaClient

TRANSLATABLE = {"heading", "para", "bullet", "numbered"}
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
URL_RE = re.compile(r"\b(?:https?://|www\.)[^\s)\]]*[^\s)\].,;:!?'\"]|\b[\w.-]+\.(?:com|org|net|io|dev)(?:/[^\s)\]]*)?\b")
PLACEHOLDER_RE = re.compile(r"\[\[c(\d+)\]\]")
TERM_MARK_RE = re.compile(r"\[\[(?!c\d+\]\])([^\[\]\n]+)\]\]")
SEGMENT_RE = re.compile(r"^\s*@@(\d+)@@\s*$", re.MULTILINE)
VI_CHARS_RE = re.compile(r"[ăâđêôơưàảãáạằẳẵắặầẩẫấậèẻẽéẹềểễếệìỉĩíịòỏõóọồổỗốộờởỡớợùủũúụừửữứựỳỷỹýỵ]", re.IGNORECASE)

DEFAULT_GLOSSARY = """# Mỗi dòng một thuật ngữ. Sửa file này để đổi cách dịch cho cả cuốn sách.
#   term            -> bắt buộc giữ nguyên tiếng Anh (bản dịch thiếu từ này sẽ bị dịch lại)
#   term = bản dịch -> luôn dịch theo bản dịch này (bản dịch thiếu từ này sẽ bị dịch lại);
#                      nhiều cách chấp nhận được: term = cách 1|cách 2 (model được bảo dùng cách 1)
#   sai => đúng     -> sửa trong bản dịch sau khi dịch (lệnh polish), vd "điểm tựa => pivot"
# Không đưa từ tiếng Anh thông dụng/nhiều nghĩa (set, key, sort, graph...) vào danh sách giữ nguyên.

# --- Giữ nguyên tiếng Anh
API
array
Big O
Big O notation
binary search tree
collection
protocol
struct
class
enum
extension
closure
generic
optional
playground
initializer
subscript
iterator
tuple
value type
reference type
value semantics
copy-on-write
stack
queue
linked list
doubly linked list
ring buffer
heap
trie
hash table
dictionary
node
framework
pointer
repository
commit
deploy
cache
pivot
bucket

priority queue
min-priority queue
max-priority queue
min-heap
max-heap
sift down
sift up
quicksort
heapsort
heap sort
BFS
DFS
enqueue
dequeue
deque
AVL tree
# --- Luôn dịch thống nhất
algorithm = thuật toán
runtime = thời gian chạy
compiler = trình biên dịch
data structure = cấu trúc dữ liệu
time complexity = độ phức tạp thời gian
space complexity = độ phức tạp không gian
element = phần tử
method = phương thức
function = hàm
constant time = thời gian hằng số
linear time = thời gian tuyến tính
quadratic time = thời gian bậc hai
logarithmic time = thời gian logarit
quasilinear = tựa tuyến tính
binary tree = cây nhị phân
graph = đồ thị
undirected graph = đồ thị vô hướng
directed graph = đồ thị có hướng
neighbor = láng giềng
subtree = cây con
amortized = khấu hao
vertex = đỉnh
vertices = đỉnh
edge = cạnh
weight = trọng số
path = đường đi
shortest path = đường đi ngắn nhất
spanning tree = cây khung
minimum spanning tree = cây khung nhỏ nhất
adjacency list = danh sách kề
adjacency matrix = ma trận kề
tree = cây
root = gốc
leaf = lá
leaves = lá
child = con
children = con
parent = cha
height = chiều cao
depth = độ sâu|chiều sâu
level = mức
traversal = duyệt
traverse = duyệt
visit = thăm
visited = thăm
recursion = đệ quy
recursive = đệ quy
base case = trường hợp cơ sở
partition = phân vùng
swap = hoán đổi
index = chỉ số
indices = chỉ số
lookup = tra cứu|tìm kiếm
binary search = tìm kiếm nhị phân
breadth-first search = tìm kiếm theo chiều rộng
depth-first search = tìm kiếm theo chiều sâu
insertion sort = sắp xếp chèn
selection sort = sắp xếp chọn
bubble sort = sắp xếp nổi bọt
merge sort = sắp xếp trộn
radix sort = sắp xếp theo cơ số
sort = sắp xếp
sorted = sắp xếp
merge = trộn|hợp nhất
implementation = triển khai|cài đặt
interface = giao diện
conform = tuân thủ|tuân theo
challenge = thử thách
solution = giải pháp|lời giải

# --- Sửa sau khi dịch (lệnh polish)
Ký hiệu Big O notation => Ký hiệu Big O
ký hiệu Big O notation => ký hiệu Big O
Big O notation => ký hiệu Big O
điểm tựa => pivot
chỉ mục => chỉ số
hàng đợi sau đến trước => vào sau, ra trước
hàng đợi ưu tiên queue => priority queue
hàng đợi ưu tiên Queue => priority queue
hàng đợi ưu tiên => priority queue
Hàng đợi ưu tiên => Priority queue
hàng đợi => queue
Hàng đợi => Queue
giá trị chốt => pivot
phần tử chốt => pivot
hàng xóm => láng giềng
nút con => node con
nút cha => node cha
nút gốc => node gốc
nút lá => node lá
nút mới => node mới
nút đầu => node đầu
nút cuối => node cuối
nút hiện tại => node hiện tại
nút tiếp theo => node tiếp theo
các nút => các node
một nút => một node
Nút => Node
chi phí trung bình => chi phí khấu hao
xô => bucket
Hãy thử nó => Chạy thử
được biết đến như => được gọi là
priority queue nhỏ nhất queue => min-priority queue
priority queue lớn nhất queue => max-priority queue
queue ưu tiên nhỏ nhất => min-priority queue
queue ưu tiên lớn nhất => max-priority queue
priority queue nhỏ nhất => min-priority queue
priority queue lớn nhất => max-priority queue
priority queue tối thiểu => min-priority queue
priority queue tối đa => max-priority queue
queue ưu tiên queue => priority queue
Queue ưu tiên => Priority queue
queue ưu tiên => priority queue
"""

SYSTEM_PROMPT = """You are a professional technical translator. Translate programming books from English to natural, fluent Vietnamese for Vietnamese software developers.

STRICT RULES:
1. The input contains segments, each starting with a marker line like @@1@@. Output EVERY segment in the same order, each starting with its exact marker line. Do not merge, split, skip or add segments.
2. Anything inside double square brackets is kept in English: [[c1]], [[c2]] are hidden code and [[array]], [[linked list]] are technical keywords. Copy every [[...]] exactly as it is (brackets and the English text inside), each exactly once. Never add new [[...]]. Vietnamese words may go around them, e.g. "các [[array]]", "một [[protocol]]".
3. Keep Markdown markers: **bold**, *italic*. Translate the words inside them unless they are keywords.
4. Keep programming keywords, type names, function names and product names (Swift, Xcode, iOS, GitHub...) in English. {glossary_rule}
5. Translate the meaning naturally, do not translate word by word. Use "bạn" for "you".
6. Headings: use Vietnamese sentence case (only the first word and proper nouns capitalized).
7. Output ONLY the translated segments. No notes, no explanations, no original text."""


# Optional style guide (ChapterTranslator(style=True)). Examples come from reviewed mistakes in this
# project; none is taken from the benchmark pages, so bench scores are not inflated.
STYLE_GUIDE = """

STYLE (the Vietnamese must read as if a Vietnamese engineer wrote it):
- Vietnamese noun before the name: "phương thức [[c1]]", "node [[c2]]", "array [[c3]]", never "[[c1]] phương thức".
- Vietnamese has no plural -s: "các node", "hai array", "các protocol", never "các nodes".
- Natural order for adverbs: "Trước tiên, bạn kiểm tra...", not "Bạn trước tiên kiểm tra...".
- Keep **bold** / *italic* on the SAME word as the source: "The **heap** is..." -> "**Heap** là...".
- Translate meaning, not words. Examples of good choices:
  "zero-based integer index" -> "chỉ số nguyên bắt đầu từ 0"
  "LIFO (last-in first-out)" -> "LIFO (vào sau, ra trước)"
  "At first glance" -> "Thoạt nhìn"
  "Under the hood" -> "Bên dưới"
  "It is the symmetrical opposite of X" -> "Nó là phép đối xứng ngược lại của X"
  "Big O notation" -> "ký hiệu Big O"
- graph = "đồ thị", undirected graph = "đồ thị vô hướng", directed graph = "đồ thị có hướng".
- Short instructions read naturally: "Add the following:" -> "Thêm đoạn mã sau:"."""

CONTEXT_RULE = """
8. A CONTEXT block may come before the segments: the paragraphs just before them, already translated. \
Use it only to keep terms and tone consistent. Never translate or repeat it; output only the @@N@@ segments."""


# --------------------------------------------------------------------------- glossary

def load_glossary(path: Path) -> Tuple[List[str], Dict[str, str]]:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DEFAULT_GLOSSARY, encoding="utf-8")
    keep, mapped = [], {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=>" in line:
            continue  # fix rule, see load_fix_rules
        if "=" in line:
            k, v = line.split("=", 1)
            mapped[k.strip()] = v.strip()
        else:
            keep.append(line)
    return keep, mapped


def load_fix_rules(path: Path) -> List[Tuple[str, str]]:
    """'wrong => right' lines of glossary.txt, applied to translations by the polish step."""
    if not path.exists():
        return []
    rules = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if "=>" in line and not line.startswith("#"):
            a, b = line.split("=>", 1)
            rules.append((a.strip(), b.strip()))
    return rules


def term_alternatives(value: str) -> List[str]:
    """'tra cứu|tìm kiếm' -> ['tra cứu', 'tìm kiếm']; the first one is what the prompt asks for."""
    return [a.strip() for a in value.split("|") if a.strip()]


def required_terms(src: str, keep_re: Optional[re.Pattern], mapped: Dict[str, str]) -> List[Tuple[str, List[str]]]:
    """Mapped terms that occur in src as plain prose: not in `code`, not inside a keep-English term
    ("tree" in "binary search tree"), longest first ("shortest path" before "path")."""
    text = re.sub(r"`[^`]*`|https?://\S+", " ", src)
    if keep_re is not None:
        text = keep_re.sub(" ", text)
    found = []
    for en in sorted(mapped, key=len, reverse=True):
        # (?!\.\w): not a file name like Vertex.swift
        rx = re.compile(r"(?<![\w.-])" + re.escape(en) + r"(?:e?s)?(?![\w-]|\.\w)", re.IGNORECASE)
        if rx.search(text):
            found.append((en, term_alternatives(mapped[en])))
            text = rx.sub(" ", text)
    return found


def _terms_in(text: str, terms) -> List[str]:
    lower = text.lower()
    return [t for t in terms if re.search(r"(?<![\w-])" + re.escape(t.lower()) + r"(?:e?s)?(?![\w-])", lower)]


# --------------------------------------------------------------------------- protection

def build_term_regex(terms: List[str]) -> Optional[re.Pattern]:
    if not terms:
        return None
    alts = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    return re.compile(r"(?<![\w\[-])(?:" + alts + r")(?:e?s)?(?![\w\]-])", re.IGNORECASE)


def protect(text: str, term_re: Optional[re.Pattern] = None, start: int = 0) -> Tuple[str, Dict[int, str]]:
    """Hide inline code / URLs behind [[cN]] and mark keep-English terms as [[term]].

    Numbers start after `start` so placeholders are unique across a whole chunk: if the model
    writes one segment's content under another segment's marker, the placeholders give it away.
    """
    saved: Dict[int, str] = {}

    def repl(m):
        n = start + len(saved) + 1
        saved[n] = m.group(0)
        return f"[[c{n}]]"

    text = INLINE_CODE_RE.sub(repl, text)
    text = URL_RE.sub(repl, text)
    if term_re is not None:
        # Only outside code placeholders (term_re never matches inside [[...]]).
        text = term_re.sub(lambda m: f"[[{m.group(0)}]]", text)
    return text, saved


def restore(text: str, saved: Dict[int, str]) -> str:
    def repl(m):
        return saved.get(int(m.group(1)), m.group(0))
    text = PLACEHOLDER_RE.sub(repl, text)
    return TERM_MARK_RE.sub(lambda m: m.group(1), text)


def _singular(term: str) -> str:
    t = term.lower()
    if t.endswith("ies"):
        return t[:-3] + "y"
    if t.endswith(("sses", "xes", "ches", "shes")):
        return t[:-2]
    if t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def _term_marks(text: str) -> List[str]:
    return sorted({_singular(t) for t in TERM_MARK_RE.findall(text)})


def _plain_words(text: str) -> List[str]:
    text = PLACEHOLDER_RE.sub(" ", text)
    text = TERM_MARK_RE.sub(" ", text)
    text = re.sub(r"[*_#>\-\d.,:;!?()\"'\[\]]", " ", text)
    return [w for w in text.split() if w]


NUM_PREFIX_RE = re.compile(r"^\s*(\d+)[.)]")


def validate(src: str, out: str, expected: List[int], strict_terms: bool = True,
             required: Optional[List[Tuple[str, List[str]]]] = None) -> Optional[str]:
    """Return an error message, or None when the translated segment looks OK."""
    if not out.strip():
        return "empty"
    found = sorted(int(n) for n in PLACEHOLDER_RE.findall(out))
    if found != sorted(expected):
        return f"code placeholders {found} != {sorted(expected)}"
    # Misalignment guards: list numbers must match, and a long sentence can't become a short one.
    m_src, m_out = NUM_PREFIX_RE.match(src), NUM_PREFIX_RE.match(out)
    if m_src and m_out and m_src.group(1) != m_out.group(1):
        return "list number changed"
    if len(src) >= 40 and len(out) < len(src) * 0.4:
        return "output too short"
    if strict_terms and src.count("**") != out.count("**"):
        return "bold markers changed"
    if len(_plain_words(src)) >= 6 and not VI_CHARS_RE.search(out):
        return "not translated"
    if len(out) > len(src) * 3 + 80:
        return "output too long"
    if "@@" in out:
        return "segment marker leaked"
    # Every keyword in the source must survive; extra marks, plural forms and repeats are fine.
    missing = set(_term_marks(src)) - set(_term_marks(out))
    if strict_terms and missing:
        return f"keyword translated: {sorted(missing)}"
    # Glossary translations: "vertex" must come out as "đỉnh" (any listed alternative is fine).
    low = out.lower()
    for en, alts in (required or []) if strict_terms else []:
        if not any(a.lower() in low for a in alts):
            return f"glossary term '{en}' not translated as '{alts[0]}'"
    return None


def capitalize_sentences(text: str) -> str:
    """'[[array]] là ...' loses the capital of 'The array is ...': capitalize sentence starts (outside `code`)."""
    parts = text.split("`")
    for i in range(0, len(parts), 2):
        part = parts[i]
        if i == 0:
            part = re.sub(r"^(\W*)([a-z])", lambda m: m.group(1) + m.group(2).upper(), part)
        parts[i] = re.sub(r"([.!?] +)([a-z])", lambda m: m.group(1) + m.group(2).upper(), part)
    return "`".join(parts)


def sentence_case_heading(out: str, src: str) -> str:
    """'Tại Sao Nên Học Cấu Trúc' -> 'Tại sao nên học cấu trúc'; keeps words capitalized in the source."""
    words = out.split(" ")
    alpha = [w for w in words if w[:1].isalpha()]
    if len(alpha) < 3 or not all(w[0].isupper() for w in alpha):
        return out
    keep = set(re.findall(r"[A-Za-z][\w+#.-]*", src))
    res, start = [], True
    for w in words:
        if w[:1].isalpha() and not start and w.rstrip("?:!.,") not in keep:
            w = w[0].lower() + w[1:]
        if w[:1].isalpha() or w[:1].isdigit():
            start = False
        if w.endswith(":"):
            start = True
        res.append(w)
    return " ".join(res)


# --------------------------------------------------------------------------- translator

class ChapterTranslator:
    def __init__(self, client: OllamaClient, work_dir: Path, max_chars: int = 2000, max_segments: int = 12,
                 style: bool = False, context: int = 0):
        """style: add STYLE_GUIDE to the prompt. context: send this many previous translated
        paragraphs (source + translation) before each chunk, read-only."""
        self.max_segments = max_segments
        self.style = style
        self.context = context
        self.client = client
        self.work_dir = Path(work_dir)
        self.max_chars = max_chars
        self.trans_dir = self.work_dir / "translated"
        self.trans_dir.mkdir(parents=True, exist_ok=True)
        self.keep_terms, self.mapped_terms = load_glossary(self.work_dir / "glossary.txt")
        self.term_re = build_term_regex(self.keep_terms)
        self.stats = {"chunks": 0, "segments": 0, "failed": 0, "seconds": 0.0}

    # ---- storage

    def _path(self, chapter: Chapter) -> Path:
        return self.trans_dir / f"ch_{chapter.index:03d}.json"

    def load_translations(self, chapter: Chapter) -> Dict[str, dict]:
        p = self._path(chapter)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def _save(self, chapter: Chapter, data: Dict[str, dict]) -> None:
        p = self._path(chapter)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    # ---- chunking

    def _chunks(self, blocks: List[Block]) -> List[List[Block]]:
        chunks, cur, size = [], [], 0
        for b in blocks:
            n = len(b.text)
            if cur and (size + n > self.max_chars or len(cur) >= self.max_segments):
                chunks.append(cur)
                cur, size = [], 0
            cur.append(b)
            size += n
        if cur:
            chunks.append(cur)
        return chunks

    # ---- prompt

    def _system_prompt(self, text: str) -> str:
        mapped = required_terms(text, self.term_re, self.mapped_terms)
        parts = []
        if mapped:
            parts.append("Always translate these terms this way: "
                         + "; ".join(f"{en} -> {alts[0]}" for en, alts in mapped) + ".")
        prompt = SYSTEM_PROMPT.replace("{glossary_rule}", " ".join(parts))
        if self.context:
            prompt += CONTEXT_RULE
        if self.style:
            prompt += STYLE_GUIDE
        return prompt

    def _translate_segments(self, items: List[Tuple[Block, str, Dict[int, str]]], strict: bool = True,
                            context: str = "") -> Dict[str, str]:
        """items: (block, protected_text, saved). Returns {block_id: translated} for valid segments."""
        user = "\n".join(f"@@{i}@@\n{text}" for i, (_, text, _) in enumerate(items, 1))
        if context:
            user = f"CONTEXT (already translated, do not output):\n{context}\n\nSEGMENTS:\n{user}"
        system = self._system_prompt(" ".join(b.text for b, _, _ in items))
        t0 = time.time()
        raw = self.client.chat(system, user)
        self.stats["seconds"] += time.time() - t0
        self.stats["chunks"] += 1

        parts = SEGMENT_RE.split(raw)
        got: Dict[int, str] = {}
        for i in range(1, len(parts) - 1, 2):
            got[int(parts[i])] = parts[i + 1].strip()
        if len(items) == 1 and not got:
            got[1] = raw.strip()

        # The same output under two markers with different sources means the model shifted segments.
        sources_by_out: Dict[str, set] = collections.defaultdict(set)
        for i, (block, _, _) in enumerate(items, 1):
            sources_by_out[got.get(i, "").strip().lower()].add(block.text)

        result = {}
        for i, (block, text, saved) in enumerate(items, 1):
            out = got.get(i, "")
            err = validate(text, out, list(saved), strict_terms=strict,
                           required=required_terms(block.text, self.term_re, self.mapped_terms))
            if not err and len(sources_by_out[out.strip().lower()]) > 1:
                err = "duplicated output (segments shifted)"
            if err:
                logging.warning("Segment %s rejected: %s", block.id, err)
                continue
            m_num = NUM_PREFIX_RE.match(text)
            if m_num and not NUM_PREFIX_RE.match(out):
                out = m_num.group(0).strip() + " " + out.lstrip()
            if block.type == "heading":
                out = re.sub(r"^#+\s*", "", out)
                if not block.text.rstrip().endswith((".", "!", "?")):
                    out = out.rstrip().rstrip(".")
            out = restore(out, saved)
            if block.type == "heading":
                out = sentence_case_heading(out, block.text)
            elif block.text[:1].isupper():
                out = capitalize_sentences(out)
            result[block.id] = out
        return result

    def translate_chapter(self, chapter: Chapter, max_attempts: int = 2, redo: bool = False) -> Dict[str, dict]:
        """redo: translate again every segment except those marked `reviewed` (checked by a reviewer)."""
        data = self.load_translations(chapter)
        # A translation is reused only if its source text is unchanged (safe after re-extraction).
        todo = [b for b in chapter.blocks
                if b.type in TRANSLATABLE and b.text.strip()
                and (data.get(b.id, {}).get("src") != b.text or (redo and not data[b.id].get("reviewed")))]
        if not todo:
            logging.info("Chapter %d already translated.", chapter.index)
            return data
        logging.info("Chapter %d '%s': %d segments to translate", chapter.index, chapter.title, len(todo))

        order = {b.id: i for i, b in enumerate(chapter.blocks)}
        for ci, chunk in enumerate(self._chunks(todo), 1):
            ctx = self._context_for(chapter, order[chunk[0].id], data)
            pending, offset = [], 0
            for b in chunk:
                text, saved = protect(b.text, self.term_re, offset)
                offset += len(saved)
                pending.append((b, text, saved))
            for _ in range(max_attempts):
                if not pending:
                    break
                done = self._translate_segments(pending, context=ctx)
                for bid, vi in done.items():
                    data[bid] = {"vi": vi, "src": next(p[0].text for p in pending if p[0].id == bid)}
                pending = [p for p in pending if p[0].id not in done]
            # Fallback: translate remaining segments one by one.
            for item in pending:
                done = {}
                for attempt in range(max_attempts + 1):
                    # Last attempt relaxes the keyword check so a stubborn term can't block a paragraph.
                    done = self._translate_segments([item], strict=attempt < max_attempts, context=ctx)
                    if done:
                        break
                if done:
                    data[item[0].id] = {"vi": done[item[0].id], "src": item[0].text}
                else:
                    self.stats["failed"] += 1
                    logging.error("Keeping original text for %s (translation failed)", item[0].id)
                    data[item[0].id] = {"vi": item[0].text, "src": item[0].text, "failed": True}
            self.stats["segments"] += len(chunk)
            self._save(chapter, data)
            logging.info("  chunk %d: %d segments saved", ci, len(chunk))
        return data

    def _context_for(self, chapter: Chapter, first: int, data: Dict[str, dict]) -> str:
        """The last `self.context` translated text blocks before position `first`, as EN/VI pairs."""
        if not self.context:
            return ""
        prev = []
        for b in reversed(chapter.blocks[:first]):
            rec = data.get(b.id)
            if b.type in TRANSLATABLE and rec and not rec.get("failed"):
                prev.append(f"EN: {b.text}\nVI: {rec['vi']}")
                if len(prev) >= self.context:
                    break
        return "\n".join(reversed(prev))

    def retry_failed(self, chapter: Chapter) -> Dict[str, dict]:
        data = self.load_translations(chapter)
        for bid in [bid for bid, v in data.items() if v.get("failed")]:
            data.pop(bid)
        self._save(chapter, data)
        return self.translate_chapter(chapter)
