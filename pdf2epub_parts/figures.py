"""A figure Marker cut in two: one part kept as a picture, the rest read as text beside it.

A figure made of formulas and arrows (two columns of constraints joined by arrows, a grey box
of equations) may come out of Marker's layout as a picture of one part of it and formulas or a
few words for the rest. The figure is then cut out of the page again as a whole and the pieces
beside it leave the text.

A block lies beside a picture when most of its height is level with the picture. Only short
blocks are taken in (formulas, a few words): a paragraph that flows around a picture is the
book's text, not a part of the figure. Marker is asked for every block's id and place
(--add_block_ids, --debug_json, the same as for vectors.py), so this runs before the ids are
taken out of the HTML.
"""
import html
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from pdf2epub_parts import vectors

PICTURE = re.compile(r"/page/(\d+)/(?:Picture|Figure|Diagram)/(\d+)")
NEVER = re.compile(r"/(?:Page|PageHeader|PageFooter|SectionHeader|Caption|Picture|Figure|Diagram|Footnote|Table)/")
BESIDE = 0.5            # this share of a block's height level with a picture: the block is beside it
PROSE_WORDS = 12        # more words than this outside formulas: the book's text, not the figure's
MARGIN = 2              # pt around the figure
DPI = 192               # what Marker cuts its pictures at
TIMEOUT = 120
MATH = re.compile(r"<math\b.*?</math>", re.S | re.I)
SRC = re.compile(r"""<img\b[^>]*?\ssrc=(['"])(.*?)\1""", re.I)


def elements(html_text: str) -> dict[str, tuple[int, int]]:
    """Block id -> where its element is in the HTML (the outermost element with that id)."""
    spans: dict[str, tuple[int, int]] = {}
    stack: list[tuple[str, str | None, int]] = []
    for m in vectors.TAG.finditer(html_text):
        closing, tag, attrs, selfclosing = m.group(1), m.group(2).lower(), m.group(3), m.group(4)
        if closing:
            for k in range(len(stack) - 1, -1, -1):
                if stack[k][0] == tag:
                    for _, bid, start in stack[k:]:
                        if bid and bid not in spans:
                            spans[bid] = (start, m.end())
                    del stack[k:]
                    break
        else:
            bid = vectors.BLOCK_ID.search(attrs)
            if tag in vectors.VOID or selfclosing:
                if bid and bid.group(2) not in spans:
                    spans[bid.group(2)] = (m.start(), m.end())
            else:
                stack.append((tag, bid.group(2) if bid else None, m.start()))
    return spans


def prose_words(fragment: str) -> int:
    text = re.sub(r"<[^>]+>", " ", MATH.sub(" ", fragment))
    return len(re.findall(r"\w+", html.unescape(text)))


def _level(box, picture) -> float:
    """Share of the box's height that is level with the picture."""
    height = box[3] - box[1]
    if height <= 0:
        return 0.0
    return max(0.0, min(box[3], picture[3]) - max(box[1], picture[1])) / height


def plan(html_text: str, where: dict) -> list[tuple[str, list[str], list[float]]]:
    """[(picture id, ids of the blocks beside it, the box of them all)] for pictures that have any."""
    spans = elements(html_text)
    taken: set[str] = set()
    out = []
    for pid in spans:
        m = PICTURE.fullmatch(pid)
        if not m or (int(m.group(1)), int(m.group(2))) not in where:
            continue
        page, picture = int(m.group(1)), where[(int(m.group(1)), int(m.group(2)))]
        beside, box = [], list(picture)
        for bid, (s, e) in spans.items():
            key = vectors._key(bid)
            if (bid in taken or NEVER.search(bid) or not key or key[0] != page or key not in where
                    or not (spans[pid][1] <= s or e <= spans[pid][0])):      # not the picture or around it
                continue
            b = where[key]
            if _level(b, picture) >= BESIDE and prose_words(html_text[s:e]) <= PROSE_WORDS:
                beside.append(bid)
                box = [min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3])]
        # a block inside another one that is taken goes with it
        beside = [b for b in beside if not any(o != b and spans[o][0] <= spans[b][0] and spans[b][1] <= spans[o][1]
                                               for o in beside)]
        if beside:
            taken.update(beside)
            out.append((pid, beside, _clear(box, page, [pid] + beside, spans, where)))
    return out


def _clear(box: list[float], page: int, inside: list[str], spans: dict, where: dict) -> list[float]:
    """The box with the margin, its top and bottom kept off the blocks that stay text."""
    x0, y0, x1, y1 = box[0] - MARGIN, box[1] - MARGIN, box[2] + MARGIN, box[3] + MARGIN
    for bid in spans:
        key = vectors._key(bid)
        if bid in inside or "/Page/" in bid or not key or key[0] != page or key not in where:
            continue
        b = where[key]
        if b[2] <= x0 or b[0] >= x1:
            continue                    # not over or under the figure
        middle = (b[1] + b[3]) / 2
        if middle < box[1]:
            y0 = max(y0, b[3] + 1)
        elif middle > box[3]:
            y1 = min(y1, b[1] - 1)
    return [x0, y0, x1, y1]


def crop(pdf: Path, page: int, box: list[float], size: tuple[float, float], target: Path,
         runner=subprocess.run) -> bool:
    """Cut box (pt, page 0-based) out of the page into target (JPEG). False when it did not work."""
    z = DPI / 72
    x0, y0 = max(0.0, box[0]), max(0.0, box[1])
    x1, y1 = min(size[0], box[2]), min(size[1], box[3])
    with tempfile.TemporaryDirectory(prefix="pdf2epub-figure-") as tmp:
        stem = Path(tmp) / "figure"
        res = runner(["pdftoppm", "-jpeg", "-r", str(DPI), "-f", str(page + 1), "-l", str(page + 1),
                      "-x", str(int(x0 * z)), "-y", str(int(y0 * z)), "-W", str(int((x1 - x0) * z)),
                      "-H", str(int((y1 - y0) * z)), "-singlefile", str(pdf), str(stem)],
                     capture_output=True, timeout=TIMEOUT)
        made = stem.with_suffix(".jpg")
        if res.returncode != 0 or not made.is_file() or made.stat().st_size == 0:
            return False
        shutil.move(str(made), target)
    return True


def fix(html_text: str, blocks_file: Path, pdf: Path, runner=subprocess.run) -> tuple[str, str | None]:
    """Marker's HTML (ids still in) with every figure cut in two made whole again; what went wrong.

    The picture's file is cut out again in place, so the HTML keeps pointing at it. Anything
    going wrong leaves that figure as Marker made it."""
    import json
    try:
        where, sizes = vectors.boxes(json.loads(blocks_file.read_text(encoding="utf-8")))
        found = plan(html_text, where)
    except (OSError, ValueError, KeyError, TypeError) as e:
        return html_text, f"{type(e).__name__}: {e}"
    spans = elements(html_text)
    cut: list[tuple[int, int]] = []
    problem = None
    for pid, beside, box in found:
        s, e = spans[pid]
        src = SRC.search(html_text, s, e)
        page = int(PICTURE.fullmatch(pid).group(1))
        if not src or page not in sizes:
            continue
        try:
            ok = crop(pdf, page, box, sizes[page], Path(html.unescape(src.group(2))), runner=runner)
        except (OSError, subprocess.TimeoutExpired) as err:
            ok, problem = False, f"{type(err).__name__}: {err}"
        if ok:
            cut += [spans[b] for b in beside]
    for s, e in sorted(cut, reverse=True):
        html_text = html_text[:s] + html_text[e:]
    return html_text, problem
