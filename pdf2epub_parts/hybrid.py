"""One book through the hybrid recognition: Marker fast + accurate, checked page by page.

Everything a page needs is cached in a work folder next to the output, so a run that
is stopped (Ctrl+C, power off) goes on from the first unfinished page next time.
"""

import hashlib
import html
import json
import os
import re
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

import pdf2epub as base
from pdf2epub import Block
from pdf2epub_parts.engine import Engine, MarkerError, latex_to_mathml, run_marker, stop_llama_server
from pdf2epub_parts.markup import (fix_drop_cap, join_pages, link_endnotes, merge_heading_runs, page_blocks,
                                   place_footnotes, text_of, _toc_rows,
                                   running_head_offset, strip_running_heads, take_footnotes, tocs_from_blocks)
from pdf2epub_parts.index import build_index, find_index
from pdf2epub_parts.merge import merge_page, needs_retry
from pdf2epub_parts import ruled, vectors

ACC_BATCH = 8          # pages per accurate run: as many as llama.cpp reads at once (Surya gives it 8 slots)
FAIL_LIMIT = 8         # accurate failing on this many pages in a row: something is broken, stop the book
BLANK_SUSPECT = 8          # accurate empty while fast has this many words: the reading failed
CHECK_COVERAGE = 0.9   # pages checked less well than this are named in the summary


class Stopped(KeyboardInterrupt):
    """Ctrl+C while the pages were checked; draft: the book made of what is there (None: none made)."""

    def __init__(self, draft: Path | None = None):
        super().__init__()
        self.draft = draft


def draft_path(out: Path) -> Path:
    """A stopped book's draft: in a folder of its own, so epub_rename.py (the files right in Job/Books/) leaves it."""
    return out.parent / "Drafts" / f"{out.stem} (draft).epub"


def _write(path: Path, text: str) -> None:
    """Write so that a file is either complete or absent (never half-written)."""
    part = path.with_name(path.name + ".part")
    with part.open("w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)
    base.durable(path.parent)


# ---- pages that survive a power cut
# A page read (fast, accurate, merged) ends with the checksum of its text. The work folder may be
# on a shared folder (VMware, WSL2's /mnt/c), where writing to the disk is only as sure as the
# layers under it: after a power cut a page could come back cut short and its text be lost
# without a word. A page whose checksum does not match is read again.
_SEAL = re.compile(r"\n<!-- pdf2epub sha256 ([0-9a-f]{64}) -->\n\Z")


def _seal(text: str) -> str:
    return f"{text}\n<!-- pdf2epub sha256 {hashlib.sha256(text.encode('utf-8')).hexdigest()} -->\n"


def _unseal(data: str) -> str:
    m = _SEAL.search(data)
    return data[:m.start()] if m else data


def _sealed_ok(path: Path) -> bool:
    try:
        data = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    m = _SEAL.search(data)
    return bool(m) and hashlib.sha256(data[:m.start()].encode("utf-8")).hexdigest() == m.group(1)


def check_pages(work: Path, log) -> None:
    """Remove the pages that came back damaged, so they are read again. A work folder started
    before pages had checksums keeps its pages as they are (they can't be checked)."""
    marker = work / "sealed"
    files = [f for sub in ("fast", "acc", "merged") for f in (work / sub).glob("page-*.html")]
    if not marker.exists():
        if any(not _SEAL.search(f.read_text(encoding="utf-8", errors="replace")) for f in files):
            return                                   # an older work folder
        _write(marker, "")
    for f in files:
        if not _sealed_ok(f):
            log(f"{f.parent.name}/{f.name}: damaged (cut short by a power cut?), it is made again")
            f.unlink()


def _fmt(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def time_left(elapsed: float, recognised: int, remaining: int) -> float | None:
    """Seconds left, from the pages recognised in this run (pages from the cache took no time)."""
    return elapsed / recognised * remaining if recognised else None


COVER_WORDS = 40       # a first page with more recognised words is a page of the book, not a cover
FRONT_PAGES = 12       # title pages, imprint: a short page here that accurate can't read goes in as a picture


def first_page_is_cover(page_html: str, big_picture: bool) -> bool:
    """In a scan every page is a picture: the first one is a cover only if it has little text."""
    return big_picture and len(re.sub(r"<[^>]+>", " ", page_html).split()) <= COVER_WORDS


def _words(text: str) -> list[str]:
    return [w.lower() for w in re.findall(r"\w+", text)]


def _marker_titles(blocks: list[Block], pages: set[int]) -> dict[int, list[str]]:
    """Contents lines as Marker read them: {page number: [title html]}."""
    found: dict[int, list[str]] = {}
    for b in blocks:
        if b.page not in pages:
            continue
        lines = [" ".join(r) for r in b.rows] if b.kind == "table" else [b.html] if b.kind in ("h", "p") else []
        for line in lines:
            m = re.fullmatch(r"(.*?)[\s.…·_]*(?:<b>)?\s*(\d{1,4})\s*(?:</b>)?\s*", line)
            if m:
                title = re.sub(r"</?b>", "", m.group(1)).strip()
                title = re.sub(r"\s*[.…·_]{3,}\s*$", "", title)
                found.setdefault(int(m.group(2)), []).append(title)
    return found


def _use_marker_titles(toc, found: dict[int, list[str]]) -> None:
    """Where the PDF text layer fails: a formula (old OCR in its place) or a letter it lost ("\ufffd"),
    the title is taken from Marker's reading."""
    for e in toc.entries:
        mine = set(_words(e.title))
        for title in found.get(e.number, []):
            if "<math" not in title and "\ufffd" not in e.title:
                continue
            words = _words(re.sub(r"<math[^>]*>.*?</math>", " ", title))
            if words and sum(1 for w in words if w in mine) >= 0.7 * len(words):
                if "<math" in title:
                    e.html = title
                else:
                    e.title = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", title))).strip()
                break


def place_tocs(blocks: list[Block], layer_tocs: list) -> list:
    """The printed contents: from the PDF text layer when it has one (it sees every page of the
    contents, with nesting from the indent), else from the tables Marker made of it."""
    if not layer_tocs:
        return tocs_from_blocks(blocks)
    for toc in layer_tocs:
        _use_marker_titles(toc, _marker_titles(blocks, set(toc.pages)))
    for i, toc in enumerate(layer_tocs):
        on = set(toc.pages)
        kept = [b for b in blocks if not (b.page in on and b.kind != "page")]
        at = next((k for k, b in enumerate(kept) if b.kind == "page" and b.page == toc.pages[0]), None)
        if at is None:
            continue
        kept[at + 1:at + 1] = [Block("h", base.esc(toc.title), toc.title, 1, page=toc.pages[0]),
                               Block("toc", level=i, page=toc.pages[0])]
        blocks[:] = kept
    return layer_tocs


RIGHT_INDENT = 0.2     # a paragraph or heading whose lines end at the column's right edge, one of them
                       # starting this far in, is set right
CENTRE_SLACK = 0.6     # body sizes: how far a centred line's middle may be from the text's middle
CENTRE_SHORT = 2       # body sizes: one line of a centred paragraph is this far in from both sides,
CENTRE_STEP = 0.7      # or two of its lines differ this much on both sides


def _words(text: str) -> list[str]:
    return [w.lower() for w in re.findall(r"\w+", text)]


def _owners(lines: list, blocks: list[Block]) -> dict[int, list]:
    """{index of a block: the text-layer lines that are its text}."""
    sets = [set(_words(b.text)) for b in blocks]
    letters = [base._compact(b.text) for b in blocks]
    mine: dict[int, list] = {}
    for line in lines:
        lw, lc = _words(line.text), base._compact(line.text)
        if not lw or not blocks:
            continue
        # its words in the block, or its letters (the text layer may glue words: "HalaNelson")
        share = [1.0 if len(lc) >= 4 and lc in letters[i] else sum(1 for w in lw if w in s) / len(lw)
                 for i, s in enumerate(sets)]
        best = max(range(len(blocks)), key=lambda i: share[i])
        if share[best] >= 0.6:
            mine.setdefault(best, []).append(line)
    return mine


DRAWN_EMPTY = 0.5      # a table with more empty cells than this is a form to fill in, drawn
DRAWN_REACH = 40       # pt: how far above and below its text a drawn table's frame is looked for
SHORT_TEXT = 15        # words: a paragraph this short next to a drawn table may be part of the drawing
CROP_DPI = 200
CAPTION = re.compile(r"(рис\.?|рисунок|схема|fig\.?|figure)\s*\d", re.I)   # a figure's caption, not a table's


def _shape(t: Block) -> tuple[int, int]:
    return len(t.rows), max(len(r) for r in t.rows)


def _dark_rows(pdf: Path, number: int, page, tmp: Path) -> tuple[float, list[tuple[int, int] | None]] | None:
    """(pixels per pt, for each pixel row of the page: (first, last) dark column or None)."""
    out = tmp / f"gray{number}"
    res = base.run(["pdftoppm", "-gray", "-r", "144", "-f", str(number), "-l", str(number), "-singlefile",
                    str(pdf), str(out)])
    path = out.with_suffix(".pgm")
    if res.returncode != 0 or not path.is_file():
        return None
    data = path.read_bytes()
    m = re.match(rb"P5\s+(\d+)\s+(\d+)\s+(\d+)\s", data)
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    pixels = data[m.end():]
    rows = []
    for y in range(h):
        row = pixels[y * w:(y + 1) * w]
        dark = [x for x in range(0, w) if row[x] < 160]
        rows.append((dark[0], dark[-1]) if dark else None)
    return w / page.width, rows


def drawn_tables(blocks: list[Block], fast_blocks: list[Block], page, pdf: Path, out_dir: Path,
                 log: Callable[[str], None] = lambda s: None) -> list[Block]:
    """Tables that are drawings (a chart with labels outside its grid, a form to fill in) as pictures.

    Marker makes a table of them, and makes it differently each time: fast and accurate disagree on
    its rows and columns. Such a table, or one mostly made of empty cells, is cut out of the page
    with its frame; the short pieces of text inside the frame (its title) go with it."""
    tables = [b for b in blocks if b.kind == "table"]
    lines = [l for l in page.lines if l.kind in ("text", "heading") and _words(l.text)]
    if not tables or not lines:
        return blocks
    fast_tables = [b for b in fast_blocks if b.kind == "table"]

    def near(t: Block, step: int) -> tuple[list[Block], Block | None]:
        """The pictures next to the table on that side, and the first text block after them."""
        at, pics = next(i for i, b in enumerate(blocks) if b is t) + step, []
        while 0 <= at < len(blocks) and blocks[at].kind == "img":
            pics.append(blocks[at])
            at += step
        return pics, blocks[at] if 0 <= at < len(blocks) else None

    drawn, figure = [], {}
    for i, t in enumerate(tables):
        if _toc_rows(t) is not None:
            continue                            # printed contents: read as contents
        cells = [c for r in t.rows for c in r]
        empty = sum(1 for c in cells if not text_of(c).strip()) / len(cells)
        disputed = len(fast_tables) == len(tables) and _shape(fast_tables[i]) != _shape(t)
        # the labels of a drawing Marker read as a table, the rest of it as a picture beside it,
        # or with a figure's caption under it
        before, _ = near(t, -1)
        after, caption = near(t, 1)
        captioned = caption is not None and caption.kind == "p" and CAPTION.match(caption.text.strip())
        if before or after or captioned:
            figure[id(t)] = (before, after)
        if disputed or id(t) in figure or (len(cells) >= 6 and empty > DRAWN_EMPTY):
            drawn.append(t)
    if not drawn:
        return blocks
    texts = [b for b in blocks if b.kind in ("p", "h", "list", "table")]
    owners = _owners(lines, texts)
    owner_of = {id(l): texts[i] for i, own in owners.items() for l in own}
    body_top = min(l.top for own in owners.values() for l in own)
    body_bottom = max(l.bottom for own in owners.values() for l in own)

    def swallowable(b: Block | None) -> bool:
        return b is not None and (b.kind == "h" or b.kind in ("p", "list") and len(_words(b.text)) < SHORT_TEXT
                                  and not CAPTION.match(b.text.strip()))

    out = list(blocks)
    with tempfile.TemporaryDirectory(prefix="pdf2epub-") as tmp_name:
        dark = None
        for k, t in enumerate(drawn):
            core = owners.get(next(i for i, b in enumerate(texts) if b is t), [])
            if not core:
                continue                        # not found in the text layer (a scan)
            top, bottom = min(l.top for l in core), max(l.bottom for l in core)
            # the drawing reaches to the nearest text that is not part of it
            before, after = figure.get(id(t), ([], []))

            def stops(l) -> bool:
                if any(l is c for c in core):
                    return False
                o = owner_of.get(id(l))
                if o is t or swallowable(o):
                    return False
                # the words in a drawing's picture are read by no block (running heads and page
                # numbers neither, but they are outside the text)
                return not (o is None and id(t) in figure and body_top <= l.top and l.bottom <= body_bottom)

            others = [l for l in lines if stops(l)]
            reach_up = top if before else DRAWN_REACH
            reach_down = page.height if id(t) in figure and not before else DRAWN_REACH
            upper = max([l.bottom for l in others if l.bottom <= top + 2] + [top - reach_up, 0])
            lower = min([l.top for l in others if l.top >= bottom - 2] + [bottom + reach_down, page.height])
            dark = dark or _dark_rows(pdf, page.number, page, Path(tmp_name))
            if dark is None:
                return blocks
            scale, rows = dark
            band = [(y, r) for y, r in enumerate(rows) if r and upper * scale + 1 < y < lower * scale - 1]
            if not band:
                continue
            y0, y1 = band[0][0] / scale - 3, band[-1][0] / scale + 3
            x0, x1 = min(r[0] for _, r in band) / scale - 3, max(r[1] for _, r in band) / scale + 3
            y0, y1, x0, x1 = max(y0, upper), min(y1, lower), max(x0, 0), min(x1, page.width)
            # cut out at CROP_DPI (the text layer is in pt: 72 to the inch)
            z = CROP_DPI / 72
            target = out_dir / f"page-{page.number:04d}-table{k + 1}"
            out_dir.mkdir(parents=True, exist_ok=True)
            res = base.run(["pdftoppm", "-png", "-r", str(CROP_DPI), "-f", str(page.number), "-l", str(page.number),
                            "-x", str(int(x0 * z)), "-y", str(int(y0 * z)), "-W", str(int((x1 - x0) * z)),
                            "-H", str(int((y1 - y0) * z)), "-singlefile", str(pdf), str(target)])
            picture = target.with_suffix(".png")
            if res.returncode != 0 or not picture.is_file():
                continue
            inside = {id(b) for i, b in enumerate(texts) if b is not t and swallowable(b) and owners.get(i)
                      and all(l.top >= y0 - 1 and l.bottom <= y1 + 1 for l in owners[i])}
            inside |= {id(b) for b in before + after}       # Marker's own cut of the drawing
            out = [Block("img", src=str(picture), page=t.page) if b is t else b
                   for b in out if id(b) not in inside]
            log(f"page {page.number}: a drawn table kept as a picture")
    return out


def writing_lines(here: list[Block], page, pdf: Path, tmp: Path, cache: dict, log: Callable[[str], None]) -> list[Block]:
    """The page's blocks with the lines to write on it has (a page for notes, room for an answer).

    cache: {page number as text: what ruled.find gave}, kept in the work folder."""
    key = str(page.number)
    if key not in cache:
        cache[key] = ruled.find(pdf, page.number, tmp)
    found = cache[key]
    if not found:
        return here
    lines = [l for l in page.lines if l.kind in ("text", "heading") and _words(l.text)]
    texts = [i for i, b in enumerate(here) if b.kind in ("p", "h", "list", "table")]
    owners = {texts[k]: own for k, own in _owners(lines, [here[i] for i in texts]).items()}
    log(f"page {page.number}: {sum(n for _, _, n in found)} lines to write on kept")
    return ruled.place(here, found, owners, page.height, page.number)


def align_paragraphs(blocks: list[Block], pages: list, body: float) -> None:
    """Paragraphs the book prints at the right (a signature under a quote, a date under a letter) or
    in the middle (a title page, a dedication, an imprint): Marker gives them as ordinary paragraphs,
    the PDF text layer still knows where their lines are."""
    words = _words
    by_page = {p.number: p for p in pages}
    for number, page in by_page.items():
        lines = [l for l in page.lines if l.kind == "text" and words(l.text)]
        paras = [b for b in blocks if b.kind in ("p", "h") and b.page == number]
        if not lines or not paras:
            continue
        low, high = min(l.left for l in lines), max(l.right for l in lines)
        middle = (low + high) / 2
        left, right = base.column_edges(page, (low, high))
        width = right - left
        if width <= 0:
            continue
        letters = [base._compact(b.text) for b in paras]
        for i, own in _owners(lines, paras).items():
            if sum(len(base._compact(l.text)) for l in own) < 0.6 * len(letters[i]):
                continue                        # most of the paragraph is not found: don't guess
            # every line has its middle at the page's, and one of them is well short of both sides or two
            # differ on both sides alike (a justified paragraph's lines are full: only its first line
            # starts further in, only its last one ends sooner)
            if all(abs((l.left + l.right) / 2 - middle) <= CENTRE_SLACK * body for l in own) \
                    and (any(l.left - low >= CENTRE_SHORT * body and high - l.right >= CENTRE_SHORT * body
                             for l in own)
                         or any(abs(a.left - b.left) >= CENTRE_STEP * body and abs(a.right - b.right) >= CENTRE_STEP * body
                                and (a.left - b.left) * (a.right - b.right) < 0 for a, b in zip(own, own[1:]))):
                paras[i].align = "center"
            # every line ends at the right edge and one starts well in (a justified paragraph's lines
            # start at the left edge; a centred one's short lines don't reach the right edge)
            elif all(abs(l.right - right) <= body for l in own) and any(l.left - left >= RIGHT_INDENT * width for l in own):
                paras[i].align = "right"
            # a signature under centred lines: past the middle, ending at the widest of them (the
            # column's edge, taken from the full lines, is not the text's edge on such a page)
            elif all(l.left > middle and high - l.right <= body for l in own):
                paras[i].align = "right"


BOX_GAP = 0.6          # sizes: a gap this wide inside a line, between two sizes of type, is the edge of a box


def _parts(line) -> list:
    """A line of the text layer cut where a box set beside the text begins: the text layer runs the
    column's line and the box's line at the same height into one."""
    pieces = sorted(line.pieces, key=lambda p: p.left)
    parts = [[pieces[0]]]
    for p in pieces[1:]:
        prev = parts[-1][-1]
        if p.left - prev.right > BOX_GAP * min(p.size, prev.size) and abs(p.size - prev.size) >= 1:
            parts.append([p])
        else:
            parts[-1].append(p)
    return [base.Line(part, line.page) for part in parts]


def layer_text(page) -> str:
    """The page's text layer in reading order: a box beside a narrow column after the column, as the
    recognised page has it, not woven into it line by line."""
    out, box, edge = [], [], None
    for line in page.lines:
        parts = _parts(line)
        if len(parts) > 1:
            out.append(parts[0].text)
            box += [x.text for x in parts[1:]]
            edge = parts[1].left
        elif edge is not None and line.left >= edge - line.size:
            box.append(line.text)           # a line of the box below the column's last
        elif edge is not None and line.right < edge:
            out.append(line.text)           # a line of the column below the box's last
        else:
            out += box
            box, edge = [], None
            out.append(line.text)
    return " ".join(t for t in out + box if t)


def front_page_breaks(blocks: list[Block]) -> None:
    """A title page, a dedication, an imprint each start a page of their own, as in the book: among the
    first pages, a page all of whose text is set in the middle or at the right (or is headings), and the
    page after it."""
    by_page: dict[int, list[Block]] = {}
    for b in blocks:
        if b.kind in ("p", "h") and 0 < b.page <= FRONT_PAGES:
            by_page.setdefault(b.page, []).append(b)
    shown = {n for n, here in by_page.items()
             if all(b.kind == "h" or b.align for b in here) and any(b.align for b in here)}
    for n, here in by_page.items():
        if n in shown or n - 1 in shown:
            here[0].new_page = True


MATH = re.compile(r'<math( display="block")?>(.*?)</math>', re.S)


def apply_math(blocks: list[Block], tocs: list, convert: Callable[[list], list]) -> None:
    """Formulas (LaTeX from Marker) become MathML; one that can't be converted stays as LaTeX."""
    def fragments():
        for b in blocks:
            yield b, "html", None
            for k in range(len(b.items)):
                yield b, "items", k
            for r, row in enumerate(b.rows):
                for c in range(len(row)):
                    yield b, "rows", (r, c)
        for toc in tocs:
            for e in toc.entries:
                yield e, "html", None

    def get(obj, field, at):
        if field == "html":
            return obj.html
        return obj.items[at] if field == "items" else obj.rows[at[0]][at[1]]

    def put(obj, field, at, value):
        if field == "html":
            obj.html = value
        elif field == "items":
            obj.items[at] = value
        else:
            obj.rows[at[0]][at[1]] = value

    places = [p for p in fragments() if "<math" in get(*p)]
    formulas = sorted({(html.unescape(m.group(2)), bool(m.group(1))) for p in places for m in MATH.finditer(get(*p))})
    if not formulas:
        return
    made = dict(zip(formulas, convert(formulas)))

    def swap(m):
        latex = html.unescape(m.group(2))
        mathml = made.get((latex, bool(m.group(1))))
        return mathml or f'<span class="tex">{html.escape(latex, quote=False)}</span>'

    for obj, field, at in places:
        put(obj, field, at, MATH.sub(swap, get(obj, field, at)))
        if field == "html" and not (isinstance(obj, Block) and obj.kind != "h"):
            # the plain title of a heading or a contents line (the reader's navigation): the formula's characters
            plain = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", obj.html))).strip()
            if isinstance(obj, Block):
                obj.text = plain
            else:
                obj.title = plain


def _short(seconds: float) -> str:
    """0:57, 1:52, 1:02:05: the time one page took."""
    s = int(round(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def page_span(pages: list[int]) -> str:
    """5–8, or 164–165, 443–444 when the pages are not in a row."""
    runs: list[list[int]] = []
    for n in pages:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(f"{a}–{b}" if a != b else f"{a}" for a, b in runs)


def page_note(source: str, info: dict, retried: bool) -> str:
    """What the check did on a page, for its progress line."""
    if source == "empty":
        return "empty page"
    if source == "picture":
        return "kept as a picture"
    if source == "layer":
        return "⚠️ only the PDF's own text"
    if source == "fast":
        return f"⚠️ fast reading used ({info.get('reason', 'accurate failed')})"
    parts = ["read twice"] if retried else []
    if info.get("loop_cut"):
        parts.append("a recognition loop cut out")
    if info.get("vectors"):
        parts.append(f"{info['vectors']} vector arrow{'s' if info['vectors'] > 1 else ''} put back")
    fixed, put_back = info.get("fixed_words", 0), info.get("inserted_blocks", 0)
    if fixed:
        parts.append(f"{fixed} word{'s' if fixed > 1 else ''} fixed")
    if put_back:
        parts.append(f"{put_back} missing piece{'s' if put_back > 1 else ''} put back")
    if info.get("coverage", 1.0) < CHECK_COVERAGE:
        parts.append(f"⚠️ {info['coverage']:.0%} read, check it")
    return ", ".join(parts) or "ok"


@contextmanager
def _reading(status, label: str):
    """A live line with a clock while Marker reads (it says nothing for minutes)."""
    if status is None:
        yield
        return
    started, stop = time.time(), threading.Event()

    def tick():
        while not stop.wait(1):
            status(f"{label} · {_fmt(time.time() - started)}…")

    status(f"{label} · {_fmt(0)}…")
    clock = threading.Thread(target=tick, daemon=True)
    clock.start()
    try:
        yield
    finally:
        stop.set()
        clock.join()
        status("")


def work_dir(pdf: Path, root: Path) -> Path:
    """Where the pages of a book being read are kept until the book is made."""
    work = root / ".pdf2epub-work" / base.safe_name(pdf.stem)
    older = root / ".pdf2epub-work" / base._older_safe_name(pdf.stem)
    return older if not work.exists() and older.exists() else work


def save_meta(work: Path, sha256: str, title: str, author: str) -> None:
    """The title and author given at the start, so that going on doesn't ask them again."""
    _write(work / "meta.json", json.dumps({"sha256": sha256, "title": title, "author": author}, ensure_ascii=False))


def saved_meta(pdf: Path, root: Path) -> tuple[str, str] | None:
    """(title, author) of a book whose reading was stopped, None for a book not started (or
    another PDF under the same name)."""
    try:
        meta = json.loads((work_dir(pdf, root) / "meta.json").read_text(encoding="utf-8"))
        if meta["sha256"] == _sha256(pdf):
            return meta["title"], meta["author"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def to_check(report: dict) -> list[str]:
    """Pages worth a look: not from the accurate reading, or checked less well."""
    out = []
    for n, p in sorted(report["pages"].items(), key=lambda x: int(x[0])):
        if p.get("reason") in ("title page", "blank", "cover"):
            continue                            # on purpose: a picture, a blank page, the cover
        if p["source"] not in ("accurate", "spliced"):
            out.append(f"{n} ({p['source']})")
        elif p.get("coverage", 1) < CHECK_COVERAGE:
            out.append(f"{n} ({p['coverage']:.0%})")
    return out


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def convert_hybrid(pdf: Path, out: Path, title: str, author: str, lang: str | None, engine: Engine,
                   keep_work: bool, progress: Callable[[str], None],
                   run=run_marker, stop=stop_llama_server, status: Callable[[str], None] | None = None,
                   only: set[int] | None = None, work_root: Path | None = None,
                   mathml: Callable[[list], list] | None = None) -> str:
    """progress: lines that stay; status: the live line under them (None: no live line).
    mathml: [(LaTeX, block?)] -> [MathML or None] (default: the engine's converter).

    only: a trial of only these pages (1-based); the pages it reads stay in the work folder
    (under work_root, default: next to out), so the whole book goes on from them.
    """
    work = work_dir(pdf, work_root or out.parent)
    for sub in ("fast", "acc", "merged", "images"):
        (work / sub).mkdir(parents=True, exist_ok=True)
    log_file = (work / "log.txt").open("a", encoding="utf-8")

    def log(line: str) -> None:
        log_file.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
        log_file.flush()

    try:
        return _convert(pdf, out, title, author, lang, engine, keep_work, progress, run, stop, work, log, status,
                        only, mathml or (lambda formulas: latex_to_mathml(engine, formulas)))
    finally:
        log_file.close()
        if not keep_work and not only and out.exists() and (work / "done").exists():
            shutil.rmtree(work, ignore_errors=True)
            parent = work.parent
            if parent.exists() and not any(parent.iterdir()):
                parent.rmdir()


def _convert(pdf, out, title, author, lang, engine, keep_work, progress, run, stop, work, log, status,
             only=None, mathml=None) -> str:
    log(f"start {pdf}" + (f" (pages {', '.join(map(str, sorted(only)))})" if only else ""))
    # the PDF's own text layer: a witness, printed page numbers, and "is this page a scan?"
    with tempfile.TemporaryDirectory(prefix="pdf2epub-") as tmp_name:
        tmp = Path(tmp_name)
        pages = base.read_text(pdf, tmp)
        # Marker fails on a blank page, and one in a batch costs the whole batch: blank pages are not read.
        # A page with pictures is blank only when they are white too (a scanned empty page).
        pictured = base.read_images(pdf)
        blank_pages = {p.number for p in pages if not p.lines and (not only or p.number in only)
                       and (base.page_is_white if pictured.get(p.number) else base.page_is_blank)(
                           pdf, p.number, tmp)}
    if not pages:
        raise RuntimeError("no pages found")
    sizes = base.Counter()
    for line in (l for p in pages for l in p.lines):
        sizes[line.size] += len(line.text)
    body = base.weighted_median(sizes) if sizes else 10.0
    base.drop_headers_footers(pages, body)
    layer = {p.number: layer_text(p) for p in pages}
    pictures = base.read_images(pdf)
    total = len(pages)
    if only:
        pages[:] = [p for p in pages if p.number in only]    # headers and footers were found on the whole book
        if not pages:
            raise RuntimeError(f"the book has only {total} page(s)")


    numbers = [p.number for p in pages]            # 1-based; Marker counts from 0
    fast_file = lambda n: work / "fast" / f"page-{n:04d}.html"
    acc_file = lambda n: work / "acc" / f"page-{n:04d}.html"
    merged_file = lambda n: work / "merged" / f"page-{n:04d}.html"
    report_path = work / "report.json"

    # the cache belongs to one PDF: another file under the same name starts over
    stamp = {"sha256": _sha256(pdf), "pages": total}
    stamp_path = work / "source.json"
    try:
        same = json.loads(stamp_path.read_text()) == stamp if stamp_path.exists() else True
    except (OSError, ValueError):
        # damaged: the title and author file knows the PDF too
        same = saved_meta(pdf, work.parent.parent) is not None
        log("source.json is damaged: " + ("the same PDF, going on" if same else "starting over"))
    if not same:
        log("another PDF under the same name: starting over")
        for sub in ("fast", "acc", "merged", "images"):
            shutil.rmtree(work / sub, ignore_errors=True)
            (work / sub).mkdir()
        report_path.unlink(missing_ok=True)
    _write(stamp_path, json.dumps(stamp))
    save_meta(work, stamp["sha256"], title, author)
    try:
        report = json.loads(report_path.read_text()) if report_path.exists() else {"pages": {}}
        if not isinstance(report.get("pages"), dict):
            raise ValueError("no pages")
    except (OSError, ValueError, AttributeError):
        # damaged: every page is put together again from its readings, which are kept apart
        log("report.json is damaged: the pages are put together again from their readings")
        report = {"pages": {}}
    check_pages(work, log)

    def recognise(mode: str, wanted: list[int], keep) -> None:
        """keep(page number, html) for every page recognised; a failing run is tried again in
        halves, so one bad page costs a few runs, and a page that fails alone is left out."""
        span = page_span(wanted)
        label = f"⚡ fast reading of pages {span}" if mode == "fast" else f"🔍 reading pages {span}"
        try:
            with _reading(status, label):
                got = run(engine, pdf, mode, [n - 1 for n in wanted], work)
        except MarkerError as e:
            log(f"{mode} {wanted[0]}-{wanted[-1]} failed: {e}")
            if len(wanted) > 1:
                half = len(wanted) // 2
                recognise(mode, wanted[:half], keep)
                recognise(mode, wanted[half:], keep)
            return
        for n in wanted:
            keep(n, got.get(n - 1, ""))

    def read(path: Path) -> str:
        return _unseal(path.read_text(encoding="utf-8")) if path.exists() else ""

    def heads_offset() -> int | None:
        for files in (fast_file, acc_file):
            offset = running_head_offset({n: read(files(n)) for n in numbers if files(n).exists()})
            if offset is not None:
                return offset
        return None

    def done(n: int) -> bool:
        return merged_file(n).exists() and str(n) in report["pages"]

    checking = stopped = False                  # Ctrl+C while checking: a draft of the whole book
    try:
        # 1. fast for the whole book (minutes), cached per page
        missing = [n for n in numbers if not fast_file(n).exists() and n not in blank_pages]
        if missing:
            progress(f"⚡ fast recognition of {len(missing)} page(s)…")
            recognise("fast", missing, lambda n, h: _write(fast_file(n), _seal(h)))

        # running heads ("22 INTRODUCTION") are not text: the page numbers in them tell them apart
        offset = heads_offset()

        # 2. accurate page by page (hours), checked against fast and the text layer
        checking = True
        todo = [n for n in numbers if not done(n)]
        started, done_now, recognised = time.time(), 0, 0
        failing: list[int] = []                    # pages in a row accurate failed on
        blank: set[int] = set()                    # pages accurate read as blank (not kept)
        spent: dict[int, float] = {}               # seconds Marker spent on each page

        def timed(pages: list[int], action) -> None:
            """Run action and share its time between the pages it read."""
            t = time.monotonic()
            action()
            for n in pages:
                spent[n] = spent.get(n, 0.0) + (time.monotonic() - t) / len(pages)

        for i in range(0, len(todo), ACC_BATCH):
            batch = todo[i:i + ACC_BATCH]
            need = [n for n in batch if not acc_file(n).exists() and n not in blank_pages]
            if need:
                timed(need, lambda: recognise("accurate", need, lambda n, h: _write(acc_file(n), _seal(h))))
                recognised += len(need)
                # a blank page where fast read text: the reading failed (e.g. its server died);
                # read it once more, and if it is still blank, don't keep it
                for n in need:
                    if acc_file(n).exists() and not read(acc_file(n)).strip() and \
                            len(re.findall(r"\w+", text_of(read(fast_file(n))))) >= BLANK_SUSPECT:
                        log(f"page {n}: accurate came back blank, reading it again")
                        timed([n], lambda: recognise("accurate", [n], lambda k, h: _write(acc_file(k), _seal(h))))
                        if not read(acc_file(n)).strip():
                            acc_file(n).unlink()
                            blank.add(n)
            for n in batch:
                if n in blank_pages:
                    report["pages"][str(n)] = {"source": "empty", "retried": False, "reason": "blank", "seconds": 0}
                    _write(report_path, json.dumps(report, ensure_ascii=False, indent=1))
                    _write(merged_file(n), _seal(""))
                    log(f"page {n}: empty (blank, not read)")
                    done_now += 1
                    progress(f"📄 page {n}/{numbers[-1]} · {page_note('empty', {}, False)} · ⏱ {_short(0)}"
                             f" · {_fmt(time.time() - started)} elapsed")
                    continue
                fast_html = strip_running_heads(read(fast_file(n)), n, offset)
                acc_html = strip_running_heads(read(acc_file(n)), n, offset) if acc_file(n).exists() else None
                if acc_html is None:
                    failing.append(n)
                    if len(failing) >= FAIL_LIMIT:
                        for k in failing:
                            merged_file(k).unlink(missing_ok=True)
                            report["pages"].pop(str(k), None)
                        _write(report_path, json.dumps(report, ensure_ascii=False, indent=1))
                        raise RuntimeError(f"accurate recognition failed on {len(failing)} pages in a row "
                                           f"(see {work / 'log.txt'}); the work so far is kept: run it again")
                else:
                    failing = []
                page = pages[numbers.index(n)]
                digital = _digital(page, pictures)
                retried, info = False, {}
                if acc_html and acc_html.strip():
                    result = merge_page(acc_html, fast_html, layer[n], digital)
                    used = read(acc_file(n))                 # the reading the page is made from (as kept)
                    if needs_retry(result):
                        retried = True
                        again: dict[int, str] = {}
                        timed([n], lambda: recognise("accurate", [n], again.__setitem__))
                        if again.get(n, "").strip():
                            second = merge_page(strip_running_heads(again[n], n, offset), fast_html, layer[n], digital)
                            if (second.looped, -second.coverage, second.extra_run) < \
                                    (result.looped, -result.coverage, result.extra_run):
                                result, used = second, again[n]
                    merged, source = result.html, result.source
                    info = {"fixed_words": result.fixed_words, "inserted_blocks": result.inserted_blocks,
                            "coverage": round(result.coverage, 3)}
                    if result.loop_cut:
                        info["loop_cut"] = True
                    if vectors.noted(used) and source != "fast":
                        info["vectors"] = vectors.noted(used)
                    if vectors.failure(used):
                        log(f"page {n}: vector arrows not checked ({vectors.failure(used)})")
                    if source == "fast":
                        info["reason"] = "accurate read too little"     # less than half of what fast read
                    if result.looped and fast_html.strip():
                        merged, source, info["reason"] = fast_html, "fast", "accurate repeated itself"
                elif fast_html.strip():
                    merged, source = fast_html, "fast"
                    info["reason"] = "accurate failed" if acc_html is None and n not in blank else "accurate found nothing"
                elif layer[n].strip():
                    merged, source = f"<p>{_escape(layer[n])}</p>", "layer"
                else:
                    merged, source = "", "empty"
                if not merged.strip() and pictures.get(n):
                    picture = base.render_page(pdf, n, work / "images" / f"page-{n:04d}", base.PAGE_IMAGE_HEIGHT)
                    if picture:
                        merged, source = f'<p><img src="{_escape(str(picture))}" alt="page {n}"/></p>', "picture"
                seconds = round(spent.get(n, 0.0))
                report["pages"][str(n)] = {"source": source, "retried": retried, **info, "seconds": seconds}
                _write(report_path, json.dumps(report, ensure_ascii=False, indent=1))
                _write(merged_file(n), _seal(merged))
                log(f"page {n}: {source} {info} {seconds} s")
                done_now += 1
                elapsed = time.time() - started
                left = time_left(elapsed, recognised, len(todo) - done_now)
                progress(f"📄 page {n}/{numbers[-1]} · {page_note(source, info, retried)} · ⏱ {_short(seconds)}"
                         f" · {_fmt(elapsed)} elapsed"
                         + (f" · ~{_fmt(left)} left" if left is not None else ""))
    except KeyboardInterrupt:
        if not checking or only:
            raise
        stopped = True
    finally:
        stop(engine)

    # 3. the book (pages merged by an earlier version may still have their running heads)
    offset = heads_offset()

    def assemble(target: Path, book_title: str, html_of: Callable[[int], str]):
        """The book from html_of(page number) into target: (chapters, blocks)."""
        return _assemble(pdf, target, book_title, author, lang, numbers, pages, pictures, body, offset, report,
                         report_path, merged_file, work, html_of, log, mathml, done)

    if stopped:
        # a page not checked yet: its fast reading, else the PDF's own text
        unchecked = lambda n: read(fast_file(n)) or (f"<p>{_escape(layer[n])}</p>" if layer[n].strip() else "")
        raise Stopped(_draft(out, title, numbers, done, log,
                             lambda target, name: assemble(target, name, lambda n: read(merged_file(n))
                                                           if done(n) else unchecked(n))))

    chapters, blocks = assemble(out, title, lambda n: read(merged_file(n)))
    if not only:
        (work / "done").write_text("")
        draft = draft_path(out)
        draft.unlink(missing_ok=True)
        if draft.parent.exists() and not any(draft.parent.iterdir()):
            draft.parent.rmdir()
    log(f"done {out}")

    report = {"pages": {k: v for k, v in report["pages"].items() if int(k) in numbers}}   # a trial: its pages
    sources = base.Counter(p["source"] for p in report["pages"].values())
    fixed = sum(p.get("fixed_words", 0) for p in report["pages"].values())
    words = sum(len(b.text.split()) for b in blocks if b.kind in ("p", "list"))
    parts = ", ".join(f"{k} {v}" for k, v in sorted(sources.items()))
    check = to_check(report)
    return (f"{len(chapters)} chapter(s), {words} words; pages: {parts}; {fixed} word(s) corrected"
            + (f"; check: {', '.join(check)}" if check else "") + f" — «{title}»"
            + (f", {author}" if author else ""))


def _draft(out: Path, title: str, numbers: list[int], done, log, assemble) -> Path | None:
    """The whole book as it is now: the pages checked as they are kept, the others from the
    fast reading (the PDF's own text where fast has none). None if it could not be made
    (stopped again, or it failed): the work so far is kept either way."""
    target = draft_path(out)
    checked = sum(1 for n in numbers if done(n))
    target.parent.mkdir(exist_ok=True)
    try:
        assemble(target, f"{title} (draft: {checked} of {len(numbers)} pages checked)")
        log(f"stopped: draft {target} ({checked} of {len(numbers)} pages checked)")
        return target
    except (Exception, KeyboardInterrupt) as e:
        log(f"stopped: no draft ({type(e).__name__}: {e})")
        target.with_name(target.name + ".part").unlink(missing_ok=True)
        if not any(target.parent.iterdir()):
            target.parent.rmdir()
        return None


def _digital(page, pictures: dict) -> bool:
    """Text made by the computer, not a scan with a recognised layer under it (a picture of the page)."""
    return bool(page.lines) and not any(w >= base.FULL_PAGE * page.width and h >= base.FULL_PAGE * page.height
                                        for w, h in pictures.get(page.number, []))


def _assemble(pdf, out, title, author, lang, numbers, pages, pictures, body, offset, report, report_path,
              merged_file, work, html_of, log, mathml, done):
    with tempfile.TemporaryDirectory(prefix="pdf2epub-") as tmp_name:
        tmp = Path(tmp_name)
        cover = base.render_page(pdf, 1, tmp / "cover", base.COVER_HEIGHT) if numbers[0] == 1 else None
        big = any(w * h >= 0.5 * pages[0].width * pages[0].height for w, h in pictures.get(1, []))
        skip_first = cover is not None and first_page_is_cover(html_of(1), big)
        blocks: list[Block] = []
        by_number = {p.number: p for p in pages}
        # the index at the end: put together from where its lines stand, words from the recognition
        ruled_file = work / "ruled.json"
        try:
            ruled_cache = json.loads(ruled_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            ruled_cache = {}
        ruled_known = len(ruled_cache)
        missing = [n for n in numbers if n in by_number and str(n) not in ruled_cache]
        ruled_cache.update({str(n): f for n, f in ruled.find_all(pdf, missing, tmp).items()})
        found = find_index(pages, body)
        index = build_index(found, pages, {n: html_of(n) for n in found},
                            {n: not _digital(by_number[n], pictures) for n in found}) if found else {}
        for n in numbers:
            if skip_first and n == 1:
                if "1" in report["pages"] and report["pages"]["1"].get("reason") != "cover":
                    report["pages"]["1"]["reason"] = "cover"       # not in the text: nothing to check
                    _write(report_path, json.dumps(report, ensure_ascii=False, indent=1))
                continue
            page_html = html_of(n)
            entry = report["pages"].get(str(n), {}) if done(n) else {}   # (a draft: a page not checked yet)
            # a title page set as a design: accurate takes it for a picture (reads nothing or too little),
            # fast loses letters and the layout; not a page where Marker failed (its fast text is fine)
            title_page = n <= FRONT_PAGES and entry.get("source") == "fast" \
                and entry.get("reason") in ("accurate found nothing", "accurate read too little") \
                and len(text_of(page_html).split()) <= COVER_WORDS
            if n == 1 and cover is not None and (title_page or entry.get("reason") == "title page"):
                if title_page:
                    entry.update(source="picture", reason="title page")
                    _write(report_path, json.dumps(report, ensure_ascii=False, indent=1))
                continue                        # it is the cover already
            blocks.append(Block("page", level=n, page=n))
            if title_page:
                picture = base.render_page(pdf, n, work / "images" / f"page-{n:04d}", base.PAGE_IMAGE_HEIGHT)
                if picture:
                    page_html = f'<p><img src="{_escape(str(picture))}" alt="page {n}"/></p>'
                    entry.update(source="picture", reason="title page")
                    _write(merged_file(n), _seal(page_html))
                    _write(report_path, json.dumps(report, ensure_ascii=False, indent=1))
                    log(f"page {n}: title page kept as a picture")
            if n in index:
                blocks += index[n]
                continue
            here = page_blocks(strip_running_heads(page_html, n, offset), n)
            if any(b.kind == "table" for b in here) and n in by_number:
                fast = work / "fast" / f"page-{n:04d}.html"
                fast_here = page_blocks(strip_running_heads(_unseal(fast.read_text(encoding="utf-8")), n, offset), n) \
                    if fast.is_file() else []
                here = drawn_tables(here, fast_here, by_number[n], pdf, work / "images", log)
            if n in by_number:
                here = writing_lines(here, by_number[n], pdf, tmp, ruled_cache, log)
            blocks += here
        if len(ruled_cache) != ruled_known:
            _write(ruled_file, json.dumps(ruled_cache))
        align_paragraphs(blocks, pages, body)
        front_page_breaks(blocks)
        blocks, notes = take_footnotes(blocks)
        blocks = join_pages(blocks)
        place_footnotes(blocks, notes)
        link_endnotes(blocks)
        fix_drop_cap(blocks)
        blocks = merge_heading_runs(blocks)
        tocs = place_tocs(blocks, base.find_tocs(pages, body))
        main = max(tocs, key=lambda t: len(t.entries)) if tocs else None
        if tocs:
            base.anchor_tocs(blocks, tocs, base.page_offset(pages, tocs, blocks))
            if sum(1 for e in main.entries if e.anchor) < 0.5 * len(main.entries):
                main = None
        for b in blocks:
            if b.kind == "img" and not Path(b.src).is_absolute():
                b.src = str(work / "images" / b.src)
        img_names: dict[str, str] = {}
        for b in blocks:
            if b.kind == "img" and b.src not in img_names and Path(b.src).is_file():
                img_names[b.src] = f"images/img{len(img_names) + 1:04d}{Path(b.src).suffix.lower() or '.jpg'}"
        blocks = [b for b in blocks if b.kind != "img" or b.src in img_names]
        lang = lang or base.detect_lang(" ".join(b.text for b in blocks[:400]))
        apply_math(blocks, tocs, mathml)
        chapters = base.split_chapters(blocks, title, main)
        if not chapters:
            raise RuntimeError("no text or pictures found")
        base.write_epub(out, title, author, lang, chapters, cover, img_names, tocs, main,
                        generator="pdf2epub hybrid")
    return chapters, blocks

