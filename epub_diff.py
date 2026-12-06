#!/usr/bin/env python3
"""Compare two versions of the same EPUB book (yesterday's and today's) and say what changed.

    python3 epub_diff.py old.epub new.epub [--pdf book.pdf] [--html report.html] [--all]
    python3 epub_diff.py [--all]

With no files given, the books are taken from Diff/ in the current folder: the older version in
Diff/Old, the newer in Diff/New (one in each, or several paired by file name), and every report
is also written to Diff/<book name>.html.

Every change is shown with the PDF page it is on, so it can be checked by eye against the
source. The page is found by the words around the change in the PDF's own text (pdftotext,
from Poppler); the PDF is looked up in Job/Sources/ by the book's file name, or given with --pdf.

Changes are sorted by kind, so the few that matter don't drown in the many small ones:
recognition garbage and loops, text missing or added, words read differently, formulas,
pictures, punctuation and markup, metadata.

Uses only the Python standard library (and pdftotext for the pages).
"""

import argparse
import difflib
import hashlib
import html
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
import xml.etree.ElementTree as ET

SCRIPT_DIR = Path(__file__).resolve().parent
DIFF_DIR = "Diff"   # run with no files: compares Diff/Old/*.epub with Diff/New/*.epub
NS = {"c": "urn:oasis:names:tc:opendocument:xmlns:container", "opf": "http://www.idpf.org/2007/opf",
      "dc": "http://purl.org/dc/elements/1.1/"}

BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "figcaption", "td", "th", "pre", "dt", "dd",
              "caption", "aside", "blockquote"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
MATH_SKIP = {"annotation", "annotation-xml"}
TOKEN = re.compile(r"\w+|[^\w\s]")
WORD = re.compile(r"\w+")
# the recognition model's own tokens left in the text: <|im_end|>, <|im_start|>, <|87|>
MODEL_TOKEN = re.compile(r"<\|(?:im_\w*|\d+)\|?>|\|im_(?:start|end)\|>")

KINDS = [  # (key, title): the order of the report
    ("garbage", "Recognition garbage (model tokens)"),
    ("repeat", "Text repeated (a recognition loop)"),
    ("missing", "Text missing in the new version"),
    ("added", "Text added in the new version"),
    ("text", "Words read differently"),
    ("formula", "Formulas"),
    ("picture", "Pictures"),
    ("markup", "Punctuation, spacing and markup"),
    ("meta", "Metadata"),
]
TITLES = dict(KINDS)
LONG_RUN = 12        # this many words in a row only one version has: text missing or added
REPEAT_MIN = 8       # a run of this many words found twice in its version: a repeat
CONTEXT = 12         # words on each side used to find the page
SHOWN = 30           # changes shown per kind without --all
SNIPPET = 70         # characters of context around a change
COMMON = 3           # a pair of words on more pages than this doesn't point to one


# ------------------------------------------------------------------ reading a book

@dataclass
class Tok:
    text: str
    math: bool
    block: int
    space: bool = True       # a space before it in the book


@dataclass
class Block:
    tag: str
    chapter: str
    heading: str
    text: str = ""
    junk: bool = False


@dataclass
class Picture:
    name: str
    chapter: str
    heading: str
    size: tuple | None
    digest: str
    before: int          # tokens of the book before it (where it stands in the text)


@dataclass
class Book:
    path: Path
    meta: dict
    blocks: list = field(default_factory=list)
    toks: list = field(default_factory=list)
    pictures: list = field(default_factory=list)


def image_size(data: bytes) -> tuple | None:
    """(width, height) of a PNG, JPEG or GIF, without Pillow."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", data[6:10])
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + length
    return None


class _Page(HTMLParser):
    """Blocks of text (formulas kept apart) and pictures of one XHTML file."""

    def __init__(self, book: Book, chapter: str, folder: str, files: dict):
        super().__init__(convert_charrefs=True)
        self.book, self.chapter, self.folder, self.files = book, chapter, folder, files
        self.depth = 0            # inside a block tag
        self.math = 0
        self.skip = 0
        self.tag = "p"
        self.buf: list[tuple[str, bool]] = []
        self.heading = book.blocks[-1].heading if book.blocks else ""
        self.ruled: int | None = None      # inside pdf2epub's lines to write on: how many so far

    def flush(self):
        text = "".join(s for s, _ in self.buf)
        if text.strip():
            n = len(self.book.blocks)
            text_one = re.sub(r"\s+", " ", text).strip()
            block = Block(self.tag, self.chapter, text_one if self.tag in HEADINGS else self.heading, text_one,
                          bool(MODEL_TOKEN.search(text)))
            in_math = [math for s, math in self.buf for _ in s]
            for m in TOKEN.finditer(text):
                self.book.toks.append(Tok(m.group(), in_math[m.start()], n,
                                          m.start() == 0 or text[m.start() - 1].isspace()))
            self.book.blocks.append(block)
            if self.tag in HEADINGS:
                self.heading = block.text
        self.buf = []

    def handle_starttag(self, tag, attrs):
        if self.ruled is not None:
            self.ruled += tag == "p"
            return
        if tag == "div" and dict(attrs).get("class") == "lines" and self.depth == 0:
            self.flush()
            self.ruled = 0
        elif tag == "math":
            self.math += 1
            self.buf.append((" ", False))
        elif tag in MATH_SKIP:
            self.skip += 1
        elif tag in BLOCK_TAGS:
            if self.depth == 0:
                self.flush()
                self.tag = tag
            self.depth += 1
        elif tag == "br":
            self.buf.append((" ", False))
        elif tag in ("img", "image"):
            src = dict(attrs).get("src") or dict(attrs).get("xlink:href") or dict(attrs).get("href")
            if src:
                name = posixpath.normpath(posixpath.join(self.folder, src.split("#")[0]))
                data = self.files.get(name, b"")
                self.book.pictures.append(Picture(posixpath.basename(name), self.chapter, self.heading,
                                                  image_size(data), hashlib.sha256(data).hexdigest(),
                                                  len(self.book.toks)))

    def handle_startendtag(self, tag, attrs):
        if tag in BLOCK_TAGS:
            return
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self.ruled is not None:
            if tag == "div":                # shown as text, so that a change in them is seen
                self.tag, self.buf = "p", [(f"[{self.ruled} lines to write on]", False)]
                self.ruled = None
                self.flush()
            return
        if tag == "math":
            self.math = max(0, self.math - 1)
            self.buf.append((" ", False))
        elif tag in MATH_SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK_TAGS and self.depth:
            self.depth -= 1
            if self.depth == 0:
                self.flush()

    def handle_data(self, data):
        if not self.skip and self.ruled is None:
            self.buf.append((data, self.math > 0))

    def close(self):
        super().close()
        self.flush()


def read_book(path: Path) -> Book:
    with zipfile.ZipFile(path) as zf:
        files = {n: zf.read(n) for n in zf.namelist()}
    container = ET.fromstring(files["META-INF/container.xml"])
    opf_name = container.find(".//c:rootfile", NS).get("full-path")
    opf = ET.fromstring(files[opf_name])
    folder = posixpath.dirname(opf_name)
    meta = {}
    for key in ("title", "creator", "language"):
        meta[key] = " / ".join((e.text or "").strip() for e in opf.findall(f".//dc:{key}", NS))
    items = {i.get("id"): i.get("href") for i in opf.findall(".//opf:manifest/opf:item", NS)}
    book = Book(path, meta)
    for ref in opf.findall(".//opf:spine/opf:itemref", NS):
        href = items.get(ref.get("idref"))
        if not href:
            continue
        name = posixpath.normpath(posixpath.join(folder, href))
        if name not in files:
            continue
        page = _Page(book, posixpath.basename(name), posixpath.dirname(name), files)
        page.feed(files[name].decode("utf-8", errors="replace"))
        page.close()
    return book


# ------------------------------------------------------------------ finding the PDF page

def norm(word: str) -> str:
    return word.lower().replace("ё", "е")


def pdf_pages(pdf: Path) -> list[str] | None:
    """The text of every page of the PDF, or None when there is none to read."""
    if not shutil.which("pdftotext"):
        return None
    try:
        res = subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf), "-"], capture_output=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    pages = res.stdout.decode("utf-8", errors="replace").split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages if any(p.strip() for p in pages) else None


class PageFinder:
    """The page whose text has the most of the word pairs around a change."""

    def __init__(self, pages: list[str]):
        self.index: dict[tuple, set[int]] = {}
        for n, text in enumerate(pages, 1):
            text = re.sub(r"[-­]\s*\n\s*", "", text)          # words broken at the line end
            words = [norm(w) for w in WORD.findall(text)]
            for pair in zip(words, words[1:]):
                self.index.setdefault(pair, set()).add(n)
        self.last = 1

    def _best(self, words: list[str], last_try: bool) -> int | None:
        score: dict[int, int] = {}
        for pair in set(zip(words, words[1:])):
            pages = self.index.get(pair, ())
            if len(pages) > COMMON and not last_try:
                continue                     # "https oreil ly", "функции потерь": on many pages, says nothing
            for n in pages:
                score[n] = score.get(n, 0) + 1
        if not score:
            return None
        best = max(score.values())
        tops = [n for n, s in score.items() if s == best]
        if best < 2 and len(words) > 3:
            return None
        if len(tops) > 1 and best < len(words) - 1 and not last_try:
            return None                                    # not sure yet: more words are needed
        return min(tops, key=lambda n: abs(n - self.last))

    def find(self, words: list[str], nearest_last: bool = False) -> int | None:
        """The page of the words; the words nearest the change decide first (they are at the
        end of the list when nearest_last), more are taken while it is not clear."""
        words = [norm(w) for w in words]
        page = None
        for k in (4, 6, 8, 12, 16, len(words)):
            part = words[-k:] if nearest_last else words[:k]
            page = self._best(part, k >= len(words))
            if page or k >= len(words):
                break
        if page:
            self.last = page
        return page


def find_pdf(*epubs: Path) -> Path | None:
    for epub in epubs:
        for folder in (Path.cwd() / "Job" / "Sources", SCRIPT_DIR / "Job" / "Sources", epub.parent):
            pdf = folder / (epub.stem + ".pdf")
            if pdf.is_file():
                return pdf
    return None


# ------------------------------------------------------------------ comparing

@dataclass
class Change:
    kind: str
    old: str
    new: str
    where: str
    heading: str
    context: tuple = ([], [])     # words before and after it, to find the page
    page: str | None = None
    what: tuple = ()              # the changed parts alone: the same change met again is folded
    times: int = 1


def _snippet(toks: list[Tok], i1: int, i2: int) -> str:
    """The changed tokens in brackets with a little of the text around them."""
    def join(ts):
        out = ""
        for t in ts:
            out += (" " if out and t.space else "") + t.text
        return out
    before = join(toks[max(0, i1 - 8):i1])[-SNIPPET:]
    after = join(toks[i2:i2 + 8])[:SNIPPET]
    mid = join(toks[i1:i2])
    if len(mid) > 160:
        mid = mid[:120] + f" … [{len(mid)} characters]"
    left = " " if i1 < len(toks) and toks[i1].space else ""
    right = " " if i2 < len(toks) and toks[i2].space else ""
    return f"…{before}{left}⟦{mid}⟧{right}{after}…"


def _context(toks: list[Tok], i1: int, i2: int) -> tuple[list[str], list[str]]:
    """The words before the change, nearest last (with its first words), and the words after it,
    nearest first (with its last ones)."""
    def words(ts):
        return [t.text for t in ts if not t.math and t.text[0].isalnum()]
    before, k = [], i1
    while len(before) < CONTEXT and k > 0 and i1 - k < 2000:       # formulas around: look further
        k = max(0, k - 4 * CONTEXT)
        before = words(toks[k:i1])
    after, k = [], i2
    while len(after) < CONTEXT and k < len(toks) and k - i2 < 2000:
        k = min(len(toks), k + 4 * CONTEXT)
        after = words(toks[i2:k])
    middle = words(toks[i1:i2])
    return before[-CONTEXT:] + middle[:4], middle[-4:] + after[:CONTEXT]


def _ngrams(words: list[str], n: int) -> dict[tuple, int]:
    out: dict[tuple, int] = {}
    for i in range(len(words) - n + 1):
        g = tuple(words[i:i + n])
        out[g] = out.get(g, 0) + 1
    return out


class _Repeats:
    """Runs of words a version has more than once (a recognition loop puts text twice)."""

    def __init__(self, toks: list[Tok]):
        self.words = [norm(t.text) for t in toks if not t.math and t.text[0].isalnum()]
        self.grams = _ngrams(self.words, REPEAT_MIN)

    def repeated(self, toks: list[Tok]) -> bool:
        words = [norm(t.text) for t in toks if not t.math and t.text[0].isalnum()]
        grams = [tuple(words[i:i + REPEAT_MIN]) for i in range(len(words) - REPEAT_MIN + 1)]
        return bool(grams) and sum(1 for g in grams if self.grams.get(g, 0) >= 2) >= 0.8 * len(grams)


def classify(a: list[Tok], b: list[Tok], old_rep: _Repeats, new_rep: _Repeats) -> str:
    if any(MODEL_TOKEN.search(" ".join(t.text for t in side)) or
           re.search(r"im_(?:start|end)", " ".join(t.text for t in side)) for side in (a, b)):
        return "garbage"
    a_words = [t for t in a if t.text[0].isalnum()]
    b_words = [t for t in b if t.text[0].isalnum()]
    if len(b_words) >= REPEAT_MIN and len(b_words) > len(a_words) and new_rep.repeated(b):
        return "repeat"
    if len(a_words) >= REPEAT_MIN and len(a_words) > len(b_words) and old_rep.repeated(a):
        return "repeat"
    if all(t.math for t in a + b):
        return "formula"
    if "".join(norm(t.text) for t in a_words) == "".join(norm(t.text) for t in b_words):
        return "markup"                     # the same letters: only spaces, punctuation, bullets
    if not a_words and len(b_words) >= LONG_RUN:
        return "added"
    if not b_words and len(a_words) >= LONG_RUN:
        return "missing"
    if len(b_words) - len(a_words) >= LONG_RUN:
        return "added"
    if len(a_words) - len(b_words) >= LONG_RUN:
        return "missing"
    return "text"


def _starts(book: Book) -> list[int]:
    """Index of the first token of every block (and the end)."""
    starts = [0] * (len(book.blocks) + 1)
    for i in range(len(book.toks) - 1, -1, -1):
        starts[book.toks[i].block] = i
    starts[len(book.blocks)] = len(book.toks)
    return starts


def _key(block: Block) -> str:
    return norm(re.sub(r"\s+", "", block.text))


def compare_text(old: Book, new: Book) -> list[Change]:
    """Paragraphs first (quick), then the words of the paragraphs that differ."""
    a, b = old.toks, new.toks
    sa, sb = _starts(old), _starts(new)
    old_rep, new_rep = _Repeats(a), _Repeats(b)
    ops = []
    blocks = difflib.SequenceMatcher(None, [_key(x) for x in old.blocks], [_key(x) for x in new.blocks],
                                     autojunk=False)
    for op, i1, i2, j1, j2 in blocks.get_opcodes():
        if op == "equal":
            continue
        t1, t2, u1, u2 = sa[i1], sa[i2], sb[j1], sb[j2]
        words = difflib.SequenceMatcher(None, [norm(t.text) for t in a[t1:t2]], [norm(t.text) for t in b[u1:u2]],
                                        autojunk=False)
        ops += [(o, p1 + t1, p2 + t1, q1 + u1, q2 + u1) for o, p1, p2, q1, q2 in words.get_opcodes()]
    return _changes(old, new, ops, old_rep, new_rep)


def _changes(old: Book, new: Book, ops: list, old_rep: _Repeats, new_rep: _Repeats) -> list[Change]:
    a, b = old.toks, new.toks
    changes = []
    k = 0
    while k < len(ops):
        op, i1, i2, j1, j2 = ops[k]
        if op == "equal":
            k += 1
            continue
        # changes a word or two apart are one change
        while k + 2 < len(ops) and ops[k + 1][0] == "equal" and ops[k + 1][2] - ops[k + 1][1] <= 2 \
                and ops[k + 2][0] != "equal" and ops[k + 2][1] == ops[k + 1][2] and ops[k + 2][3] == ops[k + 1][4]:
            _, _, i2, _, j2 = ops[k + 2]
            k += 2
        k += 1
        kind = classify(a[i1:i2], b[j1:j2], old_rep, new_rep)
        side, toks, s1, s2 = (b, new, j1, j2) if j2 > j1 else (a, old, i1, i2)
        block = toks.blocks[side[min(s1, len(side) - 1)].block] if side else None
        changes.append(Change(kind, _snippet(a, i1, i2), _snippet(b, j1, j2),
                              block.chapter if block else "", block.heading if block else "",
                              _context(side, s1, s2),
                              what=(tuple(norm(t.text) for t in a[i1:i2]), tuple(norm(t.text) for t in b[j1:j2]))))
    return changes


def compare_markup(old: Book, new: Book) -> list[Change]:
    """Blocks with the same text whose kind changed: a heading that became a paragraph."""
    ka = [norm(re.sub(r"\W+", "", x.text)) for x in old.blocks]
    kb = [norm(re.sub(r"\W+", "", x.text)) for x in new.blocks]
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ka, kb, autojunk=False).get_opcodes():
        if op != "equal":
            continue
        for x, y in zip(old.blocks[i1:i2], new.blocks[j1:j2]):
            if (x.tag in HEADINGS) != (y.tag in HEADINGS) or (x.tag in HEADINGS and x.tag != y.tag):
                out.append(Change("markup", f"<{x.tag}> {x.text[:120]}", f"<{y.tag}> {y.text[:120]}",
                                  y.chapter, y.heading, (WORD.findall(y.text)[:CONTEXT * 2],) * 2))
    return out


def compare_pictures(old: Book, new: Book) -> list[Change]:
    def text_near(book, pic):
        return [t.text for t in book.toks[pic.before:pic.before + 60]
                if not t.math and t.text[0].isalnum()][:CONTEXT * 2]

    def label(p):
        return f"{p.name} {p.size[0]}×{p.size[1]}" if p.size else p.name

    out = []
    sm = difflib.SequenceMatcher(None, [p.digest for p in old.pictures], [p.digest for p in new.pictures],
                                 autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        olds, news = old.pictures[i1:i2], new.pictures[j1:j2]
        for k in range(max(len(olds), len(news))):
            x = olds[k] if k < len(olds) else None
            y = news[k] if k < len(news) else None
            if x and y and x.size and y.size and all(abs(p - q) <= 3 for p, q in zip(x.size, y.size)):
                what = "cut 1–3 px differently"
            elif x and y:
                what = "another picture"
            elif y:
                what = "only in the new version"
            else:
                what = "only in the old version"
            p, book = (y, new) if y else (x, old)
            out.append(Change("picture", (label(x) if x else "—") + f"  ({what})", label(y) if y else "—",
                              p.chapter, p.heading, (text_near(book, p),) * 2))
    return out


def compare_meta(old: Book, new: Book) -> list[Change]:
    return [Change("meta", f"{k}: {old.meta.get(k, '')}", f"{k}: {new.meta.get(k, '')}", "", "")
            for k in ("title", "creator", "language") if old.meta.get(k, "") != new.meta.get(k, "")]


def health(book: Book) -> dict:
    junk = sum(1 for x in book.blocks if x.junk)
    # paragraphs of text (not headings, which a book may show twice, nor formulas) met again nearby
    words = [0] * len(book.blocks)
    for t in book.toks:
        if not t.math and t.text[0].isalnum():
            words[t.block] += 1
    keys = [norm(re.sub(r"\W+", "", x.text)) for x in book.blocks]
    twice = sum(1 for i, x in enumerate(book.blocks) if x.tag not in HEADINGS and words[i] >= REPEAT_MIN
                and any(keys[k] == keys[i] and book.blocks[k].chapter == x.chapter for k in range(max(0, i - 6), i)))
    return {"words": sum(1 for t in book.toks if t.text[0].isalnum()), "pictures": len(book.pictures),
            "garbage": junk, "repeats": twice}


def _page(finder: PageFinder, context: tuple) -> str | None:
    """The page of the words before the change and of those after it: "443–444" when it sits
    where one page ends and the next begins."""
    before = finder.find(context[0], nearest_last=True) if context[0] else None
    after = finder.find(context[1]) if context[1] else None
    if before and after and 0 < abs(after - before) <= 2:
        return f"{min(before, after)}–{max(before, after)}"
    page = before or after
    return str(page) if page else None


def _fold(changes: list[Change]) -> list[Change]:
    """The same change again and again in one chapter (\\Prob read as Prob in every formula) is one
    line with a count."""
    out: list[Change] = []
    for c in changes:
        last = out[-1] if out else None
        if last and c.what and last.what == c.what and last.kind == c.kind and last.where == c.where:
            last.times += 1
        else:
            out.append(c)
    return out


def compare(old: Book, new: Book, finder: PageFinder | None) -> list[Change]:
    changes = compare_meta(old, new) + _fold(compare_text(old, new)) + compare_markup(old, new) \
        + compare_pictures(old, new)
    if finder:
        for c in changes:
            if c.context[0] or c.context[1]:
                c.page = _page(finder, c.context)
    order = {k: i for i, (k, _) in enumerate(KINDS)}
    changes.sort(key=lambda c: (order[c.kind], int(re.match(r'\d*', c.page or '').group() or 0)))
    return changes


# ------------------------------------------------------------------ the report

def where(c: Change, have_pdf: bool) -> str:
    parts = []
    if have_pdf and c.kind != "meta":
        parts.append(f"PDF p. {c.page}" if c.page else "PDF p. ?")
    if c.where:
        parts.append(c.where)
    if c.heading:
        parts.append(f"«{c.heading[:60]}»")
    if c.times > 1:
        parts.append(f"×{c.times} (the first is shown)")
    return " · ".join(parts)


def compare_files(old_path: Path, new_path: Path) -> str:
    """How the two .epub files differ as files, apart from what the reader sees: a page written
    differently with the same words (e.g. &nbsp; → the character itself), the archive recompressed."""
    if old_path.read_bytes() == new_path.read_bytes():
        return "The files are identical."
    with zipfile.ZipFile(old_path) as zo, zipfile.ZipFile(new_path) as zn:
        old_infos = {i.filename: i for i in zo.infolist()}
        new_infos = {i.filename: i for i in zn.infolist()}
        both = [n for n in old_infos if n in new_infos]
        changed = [n for n in both if zo.read(n) != zn.read(n)]
        repacked = [n for n in both if n not in changed
                    and (old_infos[n].compress_type, old_infos[n].compress_size)
                    != (new_infos[n].compress_type, new_infos[n].compress_size)]
    only_old = [n for n in old_infos if n not in new_infos]
    only_new = [n for n in new_infos if n not in old_infos]

    def files(names):
        shown = ", ".join(names[:5]) + (f", … and {len(names) - 5} more" if len(names) > 5 else "")
        return f"{len(names)} file{'s' if len(names) != 1 else ''}", shown

    parts = []
    for names, what in ((changed, "inside written differently"), (only_old, "only in the old one"),
                        (only_new, "only in the new one")):
        if names:
            count, shown = files(names)
            parts.append(f"{count} {what} ({shown})")
    if repacked:
        n = len(repacked)
        parts.append(f"{n}{' more' if parts else ''} file{'s' if n != 1 else ''} recompressed (same content)")
    if not parts:
        parts.append("the archive is packed differently (file order or dates; every file has the same content)")
    return "The files are not identical: " + "; ".join(parts) + "."


def print_report(old: Book, new: Book, changes: list[Change], pdf: Path | None, show_all: bool, out=None,
                 files_note: str | None = None):
    out = out or sys.stdout
    ho, hn = health(old), health(new)
    print(f"Old: {old.path.name}", file=out)
    print(f"New: {new.path.name}", file=out)
    print(f"Pages from: {pdf}" if pdf else "Pages: no PDF with text found (give one with --pdf)", file=out)
    print("", file=out)
    print(f"{'':34}{'old':>12}{'new':>12}", file=out)
    print(f"{'file size, bytes':34}{old.path.stat().st_size:>12,}{new.path.stat().st_size:>12,}", file=out)
    print(f"{'words':34}{ho['words']:>12,}{hn['words']:>12,}", file=out)
    print(f"{'pictures':34}{ho['pictures']:>12}{hn['pictures']:>12}", file=out)
    print(f"{'blocks with model tokens':34}{ho['garbage']:>12}{hn['garbage']:>12}"
          + ("   ⚠️" if hn["garbage"] > ho["garbage"] else ""), file=out)
    print(f"{'paragraphs repeated nearby':34}{ho['repeats']:>12}{hn['repeats']:>12}"
          + ("   ⚠️" if hn["repeats"] > ho["repeats"] else ""), file=out)
    print("", file=out)
    if not changes:
        print("No differences in the text, pictures and metadata.", file=out)
        if files_note:
            print(files_note, file=out)
        return
    if files_note:
        print(files_note, file=out)
    print("Differences:", file=out)
    for key, title in KINDS:
        n = sum(1 for c in changes if c.kind == key)
        if n:
            print(f"  {title:44}{n:>6}", file=out)
    for key, title in KINDS:
        items = [c for c in changes if c.kind == key]
        if not items:
            continue
        print(f"\n=== {title} ({len(items)})", file=out)
        for c in items if show_all else items[:SHOWN]:
            print(f"\n{where(c, pdf is not None)}", file=out)
            print(f"   old: {c.old}", file=out)
            print(f"   new: {c.new}", file=out)
        if not show_all and len(items) > SHOWN:
            print(f"\n   … and {len(items) - SHOWN} more (--all shows every one, --html makes a report)", file=out)


def _mark(s: str) -> str:
    s = html.escape(s)
    return s.replace("⟦", "<mark>").replace("⟧", "</mark>")


def write_html(path: Path, old: Book, new: Book, changes: list[Change], pdf: Path | None,
               files_note: str | None = None):
    ho, hn = health(old), health(new)
    rows = []
    for key, title in KINDS:
        items = [c for c in changes if c.kind == key]
        if not items:
            continue
        rows.append(f'<h2 id="{key}">{html.escape(title)} <span>{len(items)}</span></h2><table>'
                    "<col class=w><col><col><thead><tr><th class=w>Where</th><th class=o>Old</th>"
                    "<th class=n>New</th></tr></thead>")
        for c in items:
            rows.append(f"<tr><td class=w>{html.escape(where(c, pdf is not None))}</td>"
                        f"<td class=o>{_mark(c.old)}</td><td class=n>{_mark(c.new)}</td></tr>")
        rows.append("</table>")
    toc = " · ".join(f'<a href="#{k}">{html.escape(t)} ({sum(1 for c in changes if c.kind == k)})</a>'
                     for k, t in KINDS if any(c.kind == k for c in changes))
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>EPUB diff</title>
<style>
:root{{--bg:#fff;--fg:#1d1d1f;--muted:#6e6e73;--line:#e5e5ea;--old:#fdecea;--new:#e8f5e9;--mark:#ffe08a}}
@media (prefers-color-scheme: dark){{:root{{--bg:#1c1c1e;--fg:#f2f2f7;--muted:#98989d;--line:#38383a;
--old:#3b2424;--new:#1f3324;--mark:#7a5c00}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;margin:0 auto;max-width:1200px;
padding:16px}}
h1{{font-size:20px}} h2{{font-size:17px;margin-top:32px}} h2 span{{color:var(--muted);font-weight:400}}
.meta{{color:var(--muted)}} table{{border-collapse:collapse;width:100%;table-layout:fixed}} col.w{{width:22%}}
td{{border-top:1px solid var(--line);padding:8px;vertical-align:top;overflow-wrap:anywhere}}
th{{position:sticky;top:0;padding:6px 8px;text-align:left;font-size:13px;text-transform:uppercase;
letter-spacing:.04em;border-bottom:2px solid var(--line)}}
th.w{{background:var(--bg);color:var(--muted)}} th.o{{background:var(--old);color:#c62828}}
th.n{{background:var(--new);color:#2e7d32}}
@media (prefers-color-scheme: dark){{th.o{{color:#ff8a80}} th.n{{color:#81c784}}}}
td.w{{color:var(--muted);font-size:13px}} td.o{{background:var(--old)}} td.n{{background:var(--new)}}
mark{{background:var(--mark);color:inherit}}
@media (max-width:700px){{table{{table-layout:auto}} thead{{display:none}} td{{display:block}}
td.o::before,td.n::before{{display:block;font-size:12px;text-transform:uppercase;color:var(--muted)}}
td.o::before{{content:"Old"}} td.n::before{{content:"New"}}}}
</style></head><body>
<h1>{html.escape(old.path.name)} → {html.escape(new.path.name)}</h1>
<p class=meta>File size {old.path.stat().st_size:,} → {new.path.stat().st_size:,} bytes ·
words {ho['words']:,} → {hn['words']:,} · pictures {ho['pictures']} → {hn['pictures']} ·
blocks with model tokens {ho['garbage']} → {hn['garbage']} · paragraphs repeated nearby {ho['repeats']} →
{hn['repeats']}<br>{html.escape(f"Pages from {pdf}" if pdf else "No PDF pages")}
{"<br>" + html.escape(files_note) if files_note else ""}</p>
<p>{toc or "No differences in the text, pictures and metadata."}</p>
{"".join(rows)}
</body></html>"""
    path.write_text(page, encoding="utf-8")


def diff_pair(old_path: Path, new_path: Path, pdf_arg: Path | None, html_path: Path | None,
              show_all: bool) -> None:
    old, new = read_book(old_path), read_book(new_path)
    pdf = pdf_arg or find_pdf(old_path, new_path)
    pages = pdf_pages(pdf) if pdf else None
    if pdf_arg and pages is None:
        print(f"⚠️  No text could be read from {pdf_arg} (is pdftotext installed?): no page numbers", file=sys.stderr)
    changes = compare(old, new, PageFinder(pages) if pages else None)
    files_note = compare_files(old_path, new_path)
    print_report(old, new, changes, pdf if pages else None, show_all, files_note=files_note)
    if html_path:
        write_html(html_path, old, new, changes, pdf if pages else None, files_note)
        print(f"\nReport: {html_path}")


def pairs_in_folder(folder: Path) -> tuple[list[tuple[Path, Path]], list[Path], list[Path]]:
    """The books in folder/Old and folder/New, paired: one in each is a pair whatever the names,
    several are paired by file name. Also returns the ones left without a pair."""
    olds = sorted((folder / "Old").glob("*.epub"))
    news = sorted((folder / "New").glob("*.epub"))
    if len(olds) == 1 and len(news) == 1:
        return [(olds[0], news[0])], [], []
    by_name = {p.name: p for p in news}
    pairs = [(o, by_name[o.name]) for o in olds if o.name in by_name]
    paired = {o.name for o, _ in pairs}
    return pairs, [o for o in olds if o.name not in paired], [n for n in news if n.name not in paired]


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Compare two versions of an EPUB book; every change with its PDF page.",
        epilog=f"With no files given, compares the books in {DIFF_DIR}/Old with those in {DIFF_DIR}/New "
               f"and writes each report to {DIFF_DIR}/<book name>.html.")
    ap.add_argument("old", type=Path, nargs="?", help="the older EPUB")
    ap.add_argument("new", type=Path, nargs="?", help="the newer EPUB")
    ap.add_argument("--pdf", type=Path, help="the source PDF, for page numbers (default: Job/Sources/<book name>.pdf)")
    ap.add_argument("--html", type=Path, help="also write the report as a web page")
    ap.add_argument("--all", action="store_true", help="show every change, not the first few of each kind")
    args = ap.parse_args(argv)
    if args.old is None:
        return diff_folder(Path(DIFF_DIR), args, ap)
    if args.new is None:
        ap.error("give both the older and the newer EPUB, or none to compare the books in "
                 f"{DIFF_DIR}/Old and {DIFF_DIR}/New")
    for p in (args.old, args.new):
        if not p.is_file():
            ap.error(f"no such file: {p}")
    diff_pair(args.old, args.new, args.pdf, args.html, args.all)
    return 0


def diff_folder(folder: Path, args, ap) -> int:
    if args.html:
        ap.error(f"--html is for two files given by name: the reports from {folder} go to {folder}/")
    for sub in ("Old", "New"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    pairs, only_old, only_new = pairs_in_folder(folder)
    for side, books, other in (("Old", only_old, "New"), ("New", only_new, "Old")):
        if books:
            print(f"⚠️  only in {side} (no book with the same name in {other}):")
            for b in books:
                print(f"   {b.name}")
    if not pairs:
        print(f"Put the older version of a book in {folder / 'Old'} and the newer one in {folder / 'New'}"
              " (several books: the same file name in both), then run this again.")
        return 1
    for i, (old_path, new_path) in enumerate(pairs):
        if only_old or only_new or i:
            print()
        if len(pairs) > 1:
            print(f"########## {new_path.name}\n")
        diff_pair(old_path, new_path, args.pdf, folder / (new_path.stem + ".html"), args.all)
    return 0


if __name__ == "__main__":
    sys.exit(main())
