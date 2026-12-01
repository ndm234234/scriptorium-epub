"""Checking one page of accurate OCR against two witnesses.

The accurate mode (a model that reads the whole page) gives the best structure but
can drop text or write a different word. The fast mode and the PDF's own text layer
are witnesses: a word two of the three agree on wins, and text that a witness has
and the accurate page lacks is put back in its place. Only text is changed; the
accurate page's markup (headings, bold, lists, tables) stays.
"""

import difflib
import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

WORD = re.compile(r"\w+")
VOID = {"br", "img", "input", "hr", "meta", "link", "col", "wbr", "source", "area"}
BULLET = re.compile(r"^\s*([•◦▪■□☐©○●‣∙·*–—-]|О\s|O\s|o\s)\s*")
RETRY_COVERAGE = 0.97      # below this the page is recognised again
RETRY_MISSING_RUN = 4      # ... or when this many words in a row were missing
WHOLE_PAGE_FAST = 0.5      # below this the fast page is used instead
LAYER_MISSING_RUN = 8      # text only the PDF layer has is put back from this length
EXTRA_RUN = 20             # this many words in a row that no witness has: recognise again
ELSEWHERE = 0.6            # a "missing" piece whose word triples are this much on the page has only moved
# the model's own tokens (<|im_end|>, <|87|>) in its text: it ran on past the page, a loop
MODEL_TOKEN = re.compile(r"<\|(?:im_\w*|\d+)\|?>|\|im_(?:start|end)\|>")
# ... and what is left of them around: <|im|>, |im_end|>, <|im_, a lone | or <| between them
MODEL_JUNK = re.compile(r"<\|(?:im_?\w*|\d+)?\|?>?|\|?im_(?:start|end)?\|?>?|\|")
LOOP_MIN_WORDS = 3         # a shorter block coming again is not taken for a loop


# ---------------------------------------------------------------- a tiny HTML tree

@dataclass
class Text:
    s: str


@dataclass
class Node:
    tag: str
    start: str = ""                     # the start tag as written
    children: list = field(default_factory=list)


class _TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, self.get_starttag_text())
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, self.get_starttag_text()))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(Text(data))


def parse(html_text: str) -> Node:
    b = _TreeBuilder()
    b.feed(html_text)
    b.close()
    return b.root


def serialize(node) -> str:
    if isinstance(node, Text):
        return html.escape(node.s, quote=False)
    inner = "".join(serialize(c) for c in node.children)
    if node.tag == "#root":
        return inner
    return node.start + ("" if node.tag in VOID else inner + f"</{node.tag}>")


def plain(node) -> str:
    if isinstance(node, Text):
        return node.s
    return " ".join(plain(c) for c in node.children)


def norm(word: str) -> str:
    return word.lower().replace("ё", "е")


# ---------------------------------------------------------------- units and tokens

@dataclass
class Unit:
    """A piece of a page that can be missing as a whole: a block, a list item or a line."""
    nodes: list            # nodes it is made of (for a line inside a <p>: the nodes between <br>s)
    parent: Node           # where it sits
    is_item: bool


@dataclass
class Tok:
    word: str
    text: Text | None      # where the word is (None for the PDF layer)
    span: tuple
    unit: int


def units_of(root: Node) -> list[Unit]:
    units = []
    for child in root.children:
        if isinstance(child, Text):
            if child.s.strip():
                units.append(Unit([child], root, False))
        elif child.tag in ("ul", "ol"):
            for li in child.children:
                if isinstance(li, Node) and li.tag == "li":
                    units.append(Unit([li], child, True))
        elif child.tag == "p" and any(isinstance(c, Node) and c.tag == "br" for c in child.children):
            line: list = []
            for c in child.children + [Node("br")]:
                if isinstance(c, Node) and c.tag == "br":
                    if line and WORD.search(" ".join(plain(n) for n in line)):
                        units.append(Unit(line, child, bool(BULLET.match(" ".join(plain(n) for n in line)))))
                    line = []
                else:
                    line.append(c)
        else:
            units.append(Unit([child], root, False))
    return units


def tokens_of(units: list[Unit]) -> list[Tok]:
    toks = []

    def walk(node, unit):
        if isinstance(node, Text):
            for m in WORD.finditer(node.s):
                toks.append(Tok(m.group(), node, m.span(), unit))
        elif node.tag != "math":            # a formula's LaTeX is not words to vote on
            for c in node.children:
                walk(c, unit)

    for i, u in enumerate(units):
        for n in u.nodes:
            walk(n, i)
    return toks


def layer_tokens(text: str) -> list[Tok]:
    return [Tok(m.group(), None, m.span(), -1) for m in WORD.finditer(text or "")]


def align(a: list[Tok], b: list[Tok]) -> dict[int, int]:
    """Index in a -> index in b for words that match or were read differently (same place)."""
    pairs = {}
    sm = difflib.SequenceMatcher(None, [norm(t.word) for t in a], [norm(t.word) for t in b], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal" or (op == "replace" and i2 - i1 == j2 - j1):
            for k in range(i2 - i1):
                pairs[i1 + k] = j1 + k
    return pairs


def _cyrillic(w: str) -> bool:
    return bool(re.search(r"[а-яё]", w, re.I))


def _similar(a: str, b: str) -> bool:
    """The same word read slightly differently (not just any word that happens to sit there)."""
    a, b = norm(a), norm(b)
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.5


def _latin_only(w: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z]+", w))


def _all_cyrillic(w: str) -> bool:
    return bool(re.fullmatch(r"[А-Яа-яЁё]+", w))


def _grams(words: list[str]) -> list[tuple]:
    n = min(3, len(words))
    return [tuple(words[i:i + n]) for i in range(len(words) - n + 1)] if n else []


def _elsewhere(words: list[str], acc_words: list[str]) -> bool:
    """The words are on the accurate page already, only somewhere else (a block in another order)."""
    grams = _grams([norm(w) for w in words])
    if not grams:
        return False
    n = len(grams[0])
    have = {tuple(acc_words[i:i + n]) for i in range(len(acc_words) - n + 1)}
    return sum(1 for g in grams if g in have) >= ELSEWHERE * len(grams)


def _chunk(toks: list[Tok]) -> str:
    """The witness's own text of a run of words (with the punctuation between and after them)."""
    first, last = toks[0], toks[-1]
    if all(t.text is first.text for t in toks):
        end = last.span[1]
        while end < len(last.text.s) and not last.text.s[end].isspace() and not last.text.s[end].isalnum():
            end += 1
        return last.text.s[first.span[0]:end]
    return " ".join(t.word for t in toks)


# ---------------------------------------------------------------- the result

@dataclass
class MergeResult:
    html: str
    source: str             # accurate | spliced | fast
    fixed_words: int
    inserted_blocks: int
    coverage: float
    max_missing_run: int = 0
    extra_run: int = 0          # longest run of accurate words no witness has
    looped: bool = False        # ... and it repeats itself (a recognition loop)
    loop_cut: bool = False      # the model's tokens and what it read again after them were cut out


def _covered(witness: list[Tok], acc: list[Tok]) -> set[int]:
    """Witness words the accurate page has, maybe read differently. Words in a stretch where
    the accurate page has at least half as many words of its own count as read differently,
    not missing (a misread line plus a stray letter must not come back as a copy)."""
    covered = set()
    sm = difflib.SequenceMatcher(None, [norm(t.word) for t in witness], [norm(t.word) for t in acc], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal" or (op == "replace" and 2 * (j2 - j1) >= i2 - i1):
            covered.update(range(i1, i2))
    return covered


def coverage(acc_html: str, witnesses: list[str]) -> float:
    """Share of the witnesses' words the accurate page has (the worst witness counts)."""
    acc = tokens_of(units_of(parse(acc_html)))
    worst = 1.0
    for w in witnesses:
        wt = tokens_of(units_of(parse(w)))
        if wt:
            worst = min(worst, len(_covered(wt, acc)) / len(wt))
    return worst


def _runs(n: int, covered: set[int]) -> list[tuple[int, int]]:
    """Runs [start, end) of indexes 0..n-1 not in covered."""
    runs, start = [], None
    for i in range(n + 1):
        if i < n and i not in covered:
            start = i if start is None else start
        elif start is not None:
            runs.append((start, i))
            start = None
    return runs


def _pictures_at(root: Node) -> list[int]:
    """Where the pictures and formulas are among the page's words: the number of words before each."""
    at, words = [], 0

    def walk(node):
        nonlocal words
        if isinstance(node, Text):
            words += len(WORD.findall(node.s))
        elif node.tag in ("img", "math"):
            at.append(words)
        else:
            for c in node.children:
                walk(c)
    walk(root)
    return at


def _on_pictures(witness: list[Tok], acc: list[Tok], pictures: list[int], covered: set[int]) -> set[int]:
    """Witness words the accurate page lacks that stand where it has a picture or a formula: the
    labels of a diagram, or a formula, which fast and the text layer read as (junk) words."""
    if not pictures or not witness:
        return set()
    # a lone digit or letter (a subscript, an index) also turns up in the junk a witness reads off a
    # formula; matched there it would put the formula's place inside the junk
    to_w = {i: j for i, j in align(acc, witness).items() if len(acc[i].word) > 1 and not acc[i].word.isdigit()}
    out = set()
    for k in pictures:
        before = next((to_w[i] for i in range(k - 1, -1, -1) if i in to_w), -1)
        after = next((to_w[i] for i in range(k, len(acc)) if i in to_w), len(witness))
        out.update(i for i in range(before + 1, after) if i not in covered)
    return out


def _times(words: list[str], run: list[str]) -> int:
    """How many times run is in words, as a whole."""
    n = len(run)
    return sum(1 for i in range(len(words) - n + 1) if words[i:i + n] == run)


def _strip_junk(node) -> None:
    if isinstance(node, Text):
        node.s = MODEL_JUNK.sub(" ", node.s)
    elif node.tag != "math":
        for c in node.children:
            _strip_junk(c)


def _has_content(node) -> bool:
    if isinstance(node, Text):
        return bool(node.s.strip())
    return node.tag in ("math", "img", "table") or any(_has_content(c) for c in node.children)


def cut_loop(acc_html: str, fast_html: str, layer_text: str) -> str:
    """The accurate page without the model's own tokens and the pieces it read again after them.

    A piece coming again stays only as many times as the fast reading or the PDF layer has it."""
    root = parse(acc_html)
    units = units_of(root)
    for u in units:
        for n in u.nodes:
            _strip_junk(n)
    witnesses = [[norm(t.word) for t in tokens_of(units_of(parse(fast_html or "")))],
                 [norm(t.word) for t in layer_tokens(layer_text)]]
    kept: list[str] = []
    for u in units:
        if not any(_has_content(n) for n in u.nodes):
            drop = True
        else:
            words = [norm(t.word) for t in tokens_of([u])]
            drop = False
            if len(words) >= LOOP_MIN_WORDS and _times(kept, words):
                allowed = max([_times(w, words) for w in witnesses if w] or [1])
                drop = _times(kept, words) >= allowed
            if not drop:
                kept += words
        if drop:
            for n in u.nodes:
                if n in u.parent.children:
                    u.parent.children.remove(n)
    return serialize(root)


def merge_page(acc_html: str, fast_html: str, layer_text: str, digital: bool) -> MergeResult:
    loop_cut = bool(MODEL_TOKEN.search(html.unescape(acc_html)))
    if loop_cut:
        acc_html = cut_loop(acc_html, fast_html, layer_text)
    acc_root = parse(acc_html)
    acc_units = units_of(acc_root)
    acc = tokens_of(acc_units)
    fast_root = parse(fast_html or "")
    fast_units = units_of(fast_root)
    fast = tokens_of(fast_units)
    layer = layer_tokens(layer_text)

    fast_cov = _covered(fast, acc)
    layer_cov = _covered(layer, acc)
    pictures = _pictures_at(acc_root)
    fast_cov |= _on_pictures(fast, acc, pictures, fast_cov)
    layer_cov |= _on_pictures(layer, acc, pictures, layer_cov)
    base = fast if fast else layer
    cov = (len(fast_cov) / len(fast) if fast else len(layer_cov) / len(layer)) if base else 1.0
    if fast and cov < WHOLE_PAGE_FAST:
        return MergeResult(fast_html, "fast", 0, 0, cov, len(fast))

    # 1. words: two witnesses out of three win; a digital PDF's own text always wins
    to_fast, to_layer = align(acc, fast), align(acc, layer)
    edits: dict[int, str] = {}
    for i, t in enumerate(acc):
        a = t.word
        f = fast[to_fast[i]].word if i in to_fast else None
        l = layer[to_layer[i]].word if i in to_layer else None
        choice = a
        if digital and l is not None and _similar(a, l):
            choice = l
        elif f is not None and l is not None and f == l:
            choice = f
        elif _latin_only(a) and f != a and l != a:
            witness = next((w for w in (f, l) if w and _all_cyrillic(w)), None)
            if witness:
                choice = witness
        if choice != a:
            edits[i] = choice
    acc_words = [norm(t.word) for t in acc]
    to_acc_fast = align(fast, acc)

    # 2a. a run of words missing inside a paragraph that is otherwise there (accurate stopped
    #     early or skipped a sentence) goes back next to its neighbours
    ops: list[tuple] = []           # (text node, start, end, new text)
    for i, new in edits.items():
        ops.append((acc[i].text, acc[i].span[0], acc[i].span[1], new))
    partial = 0
    for ui in range(len(fast_units)):
        idx = [k for k, t in enumerate(fast) if t.unit == ui]
        missing = [k for k in idx if k not in fast_cov]
        if not idx or len(missing) >= 0.6 * len(idx):
            continue                    # absent as a whole: put back below as a block
        for s_, e_ in _runs(len(fast), fast_cov):
            e_ = min(e_, idx[-1] + 1)       # the run goes on into the next block: that one is its own
            if s_ not in idx or e_ - s_ < RETRY_MISSING_RUN:
                continue
            run = fast[s_:e_]
            if _elsewhere([t.word for t in run], acc_words):
                continue
            before = next((k for k in range(s_ - 1, idx[0] - 1, -1) if k in to_acc_fast), None)
            after = next((k for k in range(e_, idx[-1] + 1) if k in to_acc_fast), None)
            if before is not None:
                tok = acc[to_acc_fast[before]]
                pos = tok.span[1]
                while pos < len(tok.text.s) and not tok.text.s[pos].isspace() and not tok.text.s[pos].isalnum():
                    pos += 1
                ops.append((tok.text, pos, pos, " " + _chunk(run)))
            elif after is not None:
                tok = acc[to_acc_fast[after]]
                ops.append((tok.text, tok.span[0], tok.span[0], _chunk(run) + " "))
            else:
                continue
            partial += 1
    by_text: dict[int, list] = {}
    for op in ops:
        by_text.setdefault(id(op[0]), []).append(op)
    for items in by_text.values():
        for node, start, end, new in sorted(items, key=lambda x: (-x[1], -x[2])):
            node.s = node.s[:start] + new + node.s[end:]

    # 2b. text a witness has and the accurate page lacks goes back where it was
    inserted = 0
    max_run = 0
    cursor: dict[int, tuple] = {}      # acc unit -> (container, index) of the last insertion after it

    def place_after(acc_unit: int | None, new_node: Node, is_item: bool):
        nonlocal inserted
        inserted += 1
        if acc_unit is None:
            key = -1
            container, index = cursor.get(key, (acc_root, -1))
            if is_item:
                new_node = Node("ul", "<ul>", [new_node])
            container.children.insert(index + 1, new_node)
            cursor[key] = (container, index + 1)
            return
        unit = acc_units[acc_unit]
        if acc_unit in cursor:
            container, index = cursor[acc_unit]
        elif unit.is_item and unit.parent.tag in ("ul", "ol"):
            container, index = unit.parent, unit.parent.children.index(unit.nodes[-1])
        else:
            top = unit.parent if unit.parent is not acc_root and unit.parent in acc_root.children else unit.nodes[-1]
            container, index = acc_root, acc_root.children.index(top)
        if is_item and container.tag not in ("ul", "ol"):
            new_node = Node("ul", "<ul>", [new_node])
        elif not is_item and container.tag in ("ul", "ol"):
            outer = acc_root.children.index(container)
            container, index = acc_root, outer
        container.children.insert(index + 1, new_node)
        cursor[acc_unit] = (container, index + 1)

    def acc_unit_before(witness_index: int, mapping: dict[int, int]) -> int | None:
        for j in range(witness_index - 1, -1, -1):
            if j in mapping:
                return acc[mapping[j]].unit
        return None

    item_marker = next((plain(u.nodes[0]).strip()[:1] for u in acc_units
                        if u.is_item and plain(u.nodes[0]).strip()[:1] in "☐■•"), "")
    for ui, unit in enumerate(fast_units):
        idx = [k for k, t in enumerate(fast) if t.unit == ui]
        if not idx:
            continue
        missing = [k for k in idx if k not in fast_cov]
        max_run = max([max_run] + [e - s for s, e in _runs(len(fast), fast_cov) if s in idx])
        if len(missing) < 0.6 * len(idx) or (len(idx) < 2 and not unit.is_item):
            continue
        if _elsewhere([fast[k].word for k in idx], acc_words):
            continue                    # the same text is on the page, in another place
        content = "".join(serialize(n) for n in unit.nodes).strip()
        if unit.is_item:
            body = BULLET.sub("", re.sub(r"^<li[^>]*>|</li>$", "", content))
            new = parse(f"<li>{item_marker + ' ' if item_marker else ''}{body}</li>").children[0]
        elif len(unit.nodes) == 1 and isinstance(unit.nodes[0], Node):
            new = unit.nodes[0]
        else:
            new = parse(f"<p>{content}</p>").children[0]
        place_after(acc_unit_before(idx[0], to_acc_fast), new, unit.is_item)

    # 3. longer runs only the PDF layer has (not in fast either): only when it is the PDF's own
    #    text; the layer of a scan is old OCR whose word order can't be trusted
    if layer and digital:
        to_acc_layer = align(layer, acc)
        in_fast = set(align(layer, fast)) if fast else set()
        for s, e in _runs(len(layer), layer_cov):
            run = range(s, e)
            if e - s < LAYER_MISSING_RUN or sum(1 for k in run if k in in_fast) > 0.5 * (e - s):
                continue
            if _elsewhere([layer[k].word for k in run], acc_words):
                continue
            max_run = max(max_run, e - s)
            chunk = layer_text[layer[s].span[0]:layer[e - 1].span[1]]
            end = layer_text[layer[e - 1].span[1]:layer[e - 1].span[1] + 1]
            if end in ".!?…":
                chunk += end
            place_after(acc_unit_before(s, to_acc_layer), parse(f"<p>{html.escape(chunk, quote=False)}</p>").children[0],
                        False)

    # 4. accurate words no witness has: a recognition loop or made-up text
    seen = set()
    for w in (fast, layer):
        if w:
            seen |= _covered(acc, w)
    extra = max([e - s for s, e in _runs(len(acc), seen)] + [0]) if (fast or layer) else 0
    looped = False
    if extra >= EXTRA_RUN:
        s, e = max(_runs(len(acc), seen), key=lambda r: r[1] - r[0])
        grams = _grams(acc_words[s:e])
        looped = len(set(grams)) < 0.5 * len(grams)
    if MODEL_TOKEN.search(html.unescape(serialize(acc_root))):     # cutting it out did not work
        looped = True

    source = "spliced" if inserted or partial else "accurate"
    return MergeResult(serialize(acc_root), source, len(edits), inserted + partial, cov, max_run, extra, looped,
                       loop_cut)


def needs_retry(result: MergeResult) -> bool:
    return result.source != "fast" and (result.coverage < RETRY_COVERAGE or result.max_missing_run >= RETRY_MISSING_RUN
                                        or result.extra_run >= EXTRA_RUN or result.looped)
