"""The index at the end of a book ("Предметный указатель", "Index").

It is printed in two or three columns: entries with their page numbers, sub-entries indented
(often after a mark: ◊, –), long entries going on in the next line, a big letter between them.
Recognition reads such a page as tables, headings and lists in a muddled order. Here the index
is put together from where the PDF's text layer has each line; on a scanned page the words of
an entry are taken from the recognised page when they match (its letters are better than the
layer's, its order is not).
"""
from __future__ import annotations

import difflib
import html
import re
import statistics

import pdf2epub as base
from pdf2epub import Block, esc

TITLE = re.compile(r"((предметный|алфавитный|именной|тематический)\s+)?указатель(\s+(терминов|имен))?"
                   r"|(subject\s+|general\s+)?index", re.I)
MARKS = "◊◇◦○◄►•▪▫◆■□●·♦"
DASHES = "-–—"
_MARK = re.compile(rf"^\s*([{MARKS}]|[{DASHES}])(?=\s|$)\s*")
_TWO_LINES = re.compile(rf"(?<=[\d:]) +(?:[{MARKS}0oо]|[{DASHES}]) +(?=[^\d\s])")   # "узел 135 0 дочерний 135"
_GLYPHS = str.maketrans("АВСЕКМНОРТХУ", "ABCEKMHOPTXY")      # Cyrillic letters that look Latin
NEAR = 4.0              # points: lines starting this close start at the same place
SHARE = 0.5             # an index page: at least this share of its lines end with a page number
MATCH = 0.75            # an entry and a recognised line this similar are the same words


class Row:
    """A printed line of one column."""

    def __init__(self, pieces: list, col: int, page: int):
        pieces = sorted(pieces, key=lambda p: p.left)
        self.col, self.page = col, page
        self.top = min(p.top for p in pieces)
        self.left = pieces[0].left
        self.size = max(p.size for p in pieces)
        self.text = base.Line(pieces, page).text
        self.bold = all(b for p in pieces for t, b, _ in p.runs if t.strip())
        self.right = max(p.right for p in pieces)
        self.edge = self.right                  # where lines of its column end at the most; set later
        m = _MARK.match(self.text)
        self.mark = m.group(1) if m else ""
        self.body = self.text[m.end():] if m else self.text
        # where the words start: after the mark (a piece of its own, or a share of the first piece)
        if not m:
            self.start = self.left
        elif len(pieces) > 1 and _MARK.fullmatch(pieces[0].text.strip() + " "):
            self.start = pieces[1].left
        else:
            first = pieces[0]
            self.start = first.left + first.width * len(m.group(0)) / max(1, len(first.text))
        self.indent = 0.0           # from the left of its column; set later
        self.letter = False


def _ends_with_number(text: str) -> bool:
    return bool(re.search(r"\d\s*[,;]?\s*$", text))


def _title_line(page, body: float):
    for line in page.lines:
        text = line.text.strip(" .:")
        if TITLE.fullmatch(text) and max(p.size for p in line.pieces) >= 1.3 * body:
            return line, text
    return None, ""


def _columns(pieces: list) -> list[float]:
    """x where one column ends and the next begins: white strips down the page."""
    if not pieces:
        return []
    lo, hi = min(p.left for p in pieces), max(p.right for p in pieces)
    cover = [0] * (int(hi - lo) + 2)
    for p in pieces:
        for x in range(int(p.left - lo), min(len(cover), int(p.right - lo) + 1)):
            cover[x] += 1
    cuts, start = [], None
    for x in range(int(0.15 * (hi - lo)), int(0.85 * (hi - lo)) + 1):
        if cover[x] <= 1:
            start = x if start is None else start
        else:
            if start is not None and x - start >= 6:
                cuts.append(lo + (start + x) / 2)
            start = None
    return cuts


def _rows(page, skip_above: float | None) -> list[Row]:
    pieces = [p for line in page.lines for p in line.pieces
              if skip_above is None or p.top > skip_above]
    cuts = _columns(pieces)
    rows = []
    for col in range(len(cuts) + 1):
        lo = cuts[col - 1] if col else float("-inf")
        hi = cuts[col] if col < len(cuts) else float("inf")
        mine = [p for p in pieces if lo <= p.left < hi]
        for line in base.group_lines(mine, page.number):
            row = Row(line.pieces, col, page.number)
            if row.text:
                rows.append(row)
    rows.sort(key=lambda r: (r.col, r.top))
    return rows


def _wrapped(before: Row, row: Row) -> bool:
    """Did the line before end because the first word of this one would not fit in it?"""
    word = row.body.split(" ", 1)[0]
    each = (row.right - row.left) / max(1, len(row.text))            # the width of a letter
    return before.right + each * (len(word) + 1) > before.edge + each


def is_index_page(rows: list[Row]) -> bool:
    lines = [r for r in rows if not r.letter and r.body]
    return len(lines) >= 6 and sum(_ends_with_number(r.text) for r in lines) >= SHARE * len(lines)


def find_index(pages: list, body: float) -> dict[int, tuple[list[Row], str | None]]:
    """{page number: (its rows, the index title on it or None)} for the pages of the index."""
    found: dict[int, tuple[list[Row], str | None]] = {}
    half = pages[-1].number // 2 if pages else 0              # an index is in the second half of a book
    for page in pages:
        if found:
            rows = _rows(page, None)
            _letters(rows, body)
            if not is_index_page(rows):
                break
            found[page.number] = (rows, None)
            continue
        if page.number < half or not page.lines:
            continue
        line, title = _title_line(page, body)
        if line is None:
            continue
        rows = _rows(page, line.bottom)
        _letters(rows, body)
        if is_index_page(rows) or not rows:
            found[page.number] = (rows, title)
    if found and not any(is_index_page(rows) for rows, _ in found.values()):
        return {}                   # a title only: no index after it
    return found


def _letters(rows: list[Row], body: float) -> None:
    for r in rows:
        short = 0 < len(re.sub(r"[\s,]", "", r.text)) <= 4 and not re.search(r"\d", r.text)
        r.letter = short and not r.mark and (r.size >= 1.2 * body or r.bold)     # big, or bold


def _clusters(values: list[float], least: int = 3) -> list[float]:
    """Places that values gather at: a gap wider than 3 points parts them; a place needs `least` values."""
    out: list[list[float]] = []
    for v in sorted(values):
        if out and v - out[-1][-1] <= 3:
            out[-1].append(v)
        else:
            out.append([v])
    return [statistics.median(c) for c in out if len(c) >= least]


def _left(starts: list[float]) -> float | None:
    """The left of a column: where its entries start (most lines without a mark are entries)."""
    if not starts:
        return None
    starts = sorted(starts)
    low = starts[len(starts) // 5]
    return statistics.median(x for x in starts if abs(x - low) <= NEAR)


def _fragments(page_html: str) -> list[str]:
    """The lines of a recognised page, marks taken off."""
    text = re.sub(r"<(br|/p|/li|/td|/th|/h\d|/div|/tr)\b[^>]*>", "\n", page_html or "")
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    out = []
    for line in text.split("\n"):
        line = re.sub(r"\s+", " ", line).strip()
        for part in re.split(_TWO_LINES, line):      # two printed lines run together
            part = re.sub(rf"^([{MARKS}]|[{DASHES}0oо])\s+", "", part)     # a mark read as 0 or o too
            if part:
                out.append(part)
    return out


def _letters_of(text: str) -> str:
    return re.sub(r"[\W\d_]", "", text.lower())


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _similar(text: str, fragment: str) -> float:
    """How alike the words are (0..1); 0 unless the page numbers are the same.
    Letters only: the same numbers would make "выпуклой 106" look like "невыпуклой 106"."""
    if _digits(text) != _digits(fragment):
        return 0.0
    a, b = _letters_of(text), _letters_of(fragment)
    if not a or not b or abs(len(a) - len(b)) > 0.3 * max(len(a), len(b)):
        return 0.0
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    if m.real_quick_ratio() < MATCH or m.quick_ratio() < MATCH:
        return 0.0
    return m.ratio()


def _choose(layer: str, recognised: str, vocab: dict) -> str:
    """The entry from the recognition, but a word the layer has that the book uses much more
    often than the recognised one stays (the recognition makes words up too: "Мнимимизатор")."""
    a, b = layer.split(), recognised.split()
    out: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "replace" and i2 - i1 == j2 - j1:
            for x, y in zip(a[i1:i2], b[j1:j2]):
                px, py = re.findall(r"\w+", x.lower()), re.findall(r"\w+", y.lower())
                differ = [(u, v) for u, v in zip(px, py) if u != v] if len(px) == len(py) else None
                keep = differ and all(vocab.get(u, 0) >= 2 * vocab.get(v, 0) + 5 for u, v in differ)
                out.append(x if keep else y)
        elif op == "replace":       # spaces put in or taken out ("Г ауссиан"), not other words
            x, y = " ".join(a[i1:i2]), " ".join(b[j1:j2])
            alike = difflib.SequenceMatcher(None, _letters_of(x), _letters_of(y), autojunk=False).ratio()
            out += b[j1:j2] if alike >= 0.8 else a[i1:i2]
        elif op == "insert":        # a dash the layer lost, not a word (the layer loses none)
            out += [w for w in b[j1:j2] if not re.search(r"\w", w)]
        else:                       # equal, or words the recognition left out
            out += a[i1:i2]
    return " ".join(out)


def better_words(texts: list[str], fragments: list[str]) -> list[str | None]:
    """For every entry the recognised line with the same words, if there is one: the most alike
    first, and a line goes to one entry only. Two lines of the recognition in a row count too
    (an entry printed in two lines)."""
    lines = [(f, {i}) for i, f in enumerate(fragments)] + \
            [(a + " " + c, {i, i + 1}) for i, (a, c) in enumerate(zip(fragments, fragments[1:]))]
    pairs = sorted(((score, t, k) for t, text in enumerate(texts) for k, (f, _) in enumerate(lines)
                    if (score := _similar(text, f)) >= MATCH), reverse=True)
    got: list[str | None] = [None] * len(texts)
    used: set[int] = set()
    for _, t, k in pairs:
        if got[t] is None and not lines[k][1] & used:
            got[t] = lines[k][0]
            used |= lines[k][1]
    return got


def _tidy(text: str, scanned: bool) -> str:
    """Page numbers as a book has them: "4, 7" not "4,7", "47–49" not "47-49"."""
    m = re.search(r"(?:(?<=\s)|^)(\d[\d\s,;–—-]*)$", text)
    if not m:
        return text
    numbers = m.group(1)
    if scanned:
        numbers = re.sub(r"(?<=\d) (?=\d)", "", numbers)        # "4 7": one number split by the scan
    numbers = re.sub(r"\s*,\s*", ", ", numbers)
    numbers = re.sub(r"(?<=\d)\s*[-—]\s*(?=\d)", "–", numbers).rstrip(", ")
    return text[:m.start(1)] + numbers


def _html(text: str) -> str:
    out = esc(text)
    return re.sub(r"(?<!\w)(См\.( также)?|см\.( также)?|See( also)?|see( also)?)(?!\w)", r"<i>\1</i>", out)


def build_index(found: dict[int, tuple[list[Row], str | None]], pages: list, page_html: dict[int, str],
                scanned: dict[int, bool]) -> dict[int, list[Block]]:
    """The blocks of every index page: the title, letters, entries (kind "ix", level = depth)."""
    vocab: dict[str, int] = {}                  # the words of the book outside the index
    if any(scanned.values()):
        for p in pages:
            if p.number not in found:
                for line in p.lines:
                    for w in re.findall(r"\w+", line.text.lower()):
                        vocab[w] = vocab.get(w, 0) + 1
    by_number = {p.number: p for p in pages}
    rows = [r for n in sorted(found) for r in found[n][0]]
    # the left of every column, by the side of the spread (a book has other margins on the left
    # and the right pages): where most entries start
    lefts: dict[tuple[int, int], float] = {}
    for side in (0, 1):
        for col in {r.col for r in rows}:
            left = _left([r.left for r in rows if r.page % 2 == side and r.col == col
                          and not r.letter and not r.mark])
            if left is not None:
                lefts[(side, col)] = left
    for r in rows:
        left = lefts.get((r.page % 2, r.col))
        if left is None:
            left = min((x.left for x in rows if x.page == r.page and x.col == r.col), default=r.left)
        r.indent, r.start, r.edge = r.left - left, r.start - left, left     # (edge: for now the left)
    width = max((r.right - r.edge for r in rows), default=0.0)      # of the widest column line
    for r in rows:
        r.edge += width
    # the depth of a mark: the order of the places marks stand at (◊ further in than –, or the other way)
    marks = _clusters([r.indent for r in rows if r.mark and r.body], 2)
    step = marks[0] if marks else 1.1 * statistics.median(r.size for r in rows) if rows else 11.0

    def mark_level(r: Row) -> int:
        if not marks:
            return 1
        if r.indent > marks[-1] + 1.5 * NEAR:
            return len(marks) + 1                     # further in than any place marks gather at
        return 1 + min(range(len(marks)), key=lambda i: abs(marks[i] - r.indent))

    words_at: dict[int, list[float]] = {0: [0.0]}         # where the words of each depth start
    for r in rows:
        if r.mark and r.body:
            words_at.setdefault(mark_level(r), []).append(r.start)
    word_starts = {d: statistics.median(v) for d, v in words_at.items()}

    def plain_level(r: Row) -> int:
        """A sub-entry without a mark: the depth whose words start there."""
        if len(word_starts) > 1:
            return min(word_starts, key=lambda d: abs(word_starts[d] - r.indent))
        return max(1, round(r.indent / step))

    out: dict[int, list[Block]] = {n: [] for n in found}
    entries: list[Block] = []
    last: Block | None = None
    last_row: Row | None = None                 # the printed line before, in the same column
    for n in sorted(found):
        page_rows, title = found[n]
        if title:
            line, _ = _title_line(by_number[n], 0)
            above = [l for l in by_number[n].lines if l.bottom <= line.top]
            if above:                                  # the end of the chapter before it
                text = " ".join(l.text for l in above)
                out[n].append(Block("p", esc(text), text, page=n))
            if scanned.get(n):
                title = better_words([title], _fragments(page_html.get(n, "")))[0] or title
            out[n].append(Block("h", esc(title), title, 1, page=n))
            last = None
        for r in page_rows:
            before, last_row = last_row, r
            if before is not None and (before.page, before.col) != (r.page, r.col):
                before = None                   # the line before is at the foot of another column
            if not r.mark and marks and r.indent > NEAR and re.match(r"[0oо] (?=[a-zа-яё])", r.text) and (
                    r.text[0] == "0" or last is None or re.search(r"[\d:]\s*$", last.text)):
                r.mark, r.body = r.text[0], r.text[2:]      # a mark the scan read as a letter
            if r.letter:
                out[n].append(Block("ix", esc(r.text), r.text, -1, page=n))
                continue
            if not r.body:
                continue                                # a mark alone: a speck of the scan
            if last is not None and not r.mark and r.indent > NEAR and \
                    _goes_on(last.text, r.body, bool(marks), before is not None and _wrapped(before, r)):
                joined = last.text[:-1] if last.text.endswith("\xad") else last.text
                hyphen = joined.endswith("-") and joined[-2:-1].isalpha() and r.body[:1].islower()
                last.text = joined + ("" if hyphen or joined.endswith("\xad") else " ") + r.body
                continue
            level = mark_level(r) if r.mark else plain_level(r) if r.indent > NEAR else 0
            # the scan's text layer ran two printed lines together: "узел 135 0 дочерний 135"
            parts = re.split(_TWO_LINES, r.body)
            for i, part in enumerate(parts):
                last = Block("ix", "", part, level + (i > 0), page=n)
                entries.append(last)
                out[n].append(last)
    # the words: from the recognised page (this one or the next: an entry may go over the page)
    for n in found:
        known = re.findall(r"<h\d[^>]*>(.*?)</h\d>", page_html.get(n, ""), re.S) if scanned.get(n) else []
        known = [html.unescape(re.sub(r"<[^>]+>", "", h)).strip() for h in known]
        for b in out[n]:
            if b.kind == "ix" and b.level < 0:
                b.text = _letter(b.text, known)
                b.html = esc(b.text)
    for b in entries:
        b.text = b.text.replace("\xad", "")
    for n in found:
        if scanned.get(n):
            mine = [b for b in entries if b.page == n]
            # an entry at the foot of a page may go on at the top of the next one
            fragments = _fragments(page_html.get(n, "")) + _fragments(page_html.get(n + 1, ""))[:6]
            for b, fixed in zip(mine, better_words([b.text for b in mine], fragments)):
                b.text = _choose(b.text, fixed, vocab) if fixed else b.text
    for b in entries:
        b.text = _tidy(b.text, bool(scanned.get(b.page)))
        b.html = _html(b.text)
    return out


def _goes_on(before: str, line: str, marked: bool, wrapped: bool) -> bool:
    """Is this indented line the rest of the entry before it (not a sub-entry of its own)?"""
    if re.match(r"\d|\(|См\.|см\.|See\b|see\b", line):
        return True
    if re.search(r"[,;\-–—\xad]\s*$", before):
        return True
    if before.rstrip().endswith(":") or _ends_with_number(before):
        return False
    if re.search(r"\b(См|см|See|see)\.?\s+\S", before):
        return line[:1].islower()                  # "См. Распространение" / "ошибки, обратное"
    if re.search(r"\b(См|см|See|see)\.?\s*$", before):
        return True                                # what it refers to comes next
    # an entry without page numbers: where sub-entries have marks, a line without one goes on;
    # where they are only indented (as far as a line that goes on), it is a sub-entry, unless
    # the line before was full
    return marked or wrapped


def _letter(text: str, headings: list[str]) -> str:
    """The letter as the recognised page has it ("B, C", not the layer's "в,с")."""
    fold = lambda s: re.sub(r"[\s,]", "", s.upper().translate(_GLYPHS))
    for h in headings:
        if h and len(h) <= 8 and fold(h) == fold(text):
            return h
    return re.sub(r"\s*,\s*", ", ", text.upper())
