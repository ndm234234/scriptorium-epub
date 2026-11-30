"""Lines to write on: a page "for notes", room for an answer in a workbook.

They are drawn, not text, so the recognition drops them. They are found on the page's picture:
three or more thin horizontal lines of one length, one under another at even steps, with
nothing at all between them. That rules out a table (its frame and words are between its
lines), crossed-out text and the rule over footnotes. In the book they come back as as many
empty lines, at their place on the page.
"""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pdf2epub as base

DPI = 100
DARK = bytes(1 if i < 160 else 0 for i in range(256))
MIN_LINES = 3
MIN_LENGTH = 0.4     # of the page's width
THIN = 4             # px: thicker is a bar or a band of colour, not a line to write on
STEP = (8, 60)       # pt between two lines


def find(pdf: Path, number: int, tmp: Path) -> list[tuple[float, float, int]]:
    """(top, bottom in pt, how many lines) of every group of lines to write on, top to bottom."""
    out = tmp / f"ruled{number}"
    res = base.run(["pdftoppm", "-gray", "-r", str(DPI), "-f", str(number), "-l", str(number), "-singlefile",
                    str(pdf), str(out)])
    path = out.with_suffix(".pgm")
    if res.returncode != 0 or not path.is_file():
        return []
    data = path.read_bytes()
    path.unlink()
    m = re.match(rb"P5\s+(\d+)\s+(\d+)\s+(\d+)\s", data)
    if not m:
        return []
    w, h = int(m.group(1)), int(m.group(2))
    rows = [data[m.end() + y * w:m.end() + (y + 1) * w].translate(DARK) for y in range(h)]
    return [(top * 72 / DPI, bottom * 72 / DPI, n) for top, bottom, n in groups(rows, w)]


GAP = re.compile(rb"(?<=\x01)\x00{1,4}(?=\x01)")


def find_all(pdf: Path, numbers: list[int], tmp: Path) -> dict[int, list[tuple[float, float, int]]]:
    """find() for many pages at once, several drawn side by side (drawing a scan is the slow part)."""
    with ThreadPoolExecutor(max_workers=max(1, min(8, os.cpu_count() or 1))) as pool:
        return dict(zip(numbers, pool.map(lambda n: find(pdf, n, tmp), numbers)))


def _span(row: bytes) -> tuple[int, int] | None:
    """The longest dark run of a pixel row (a scanned line is faint: gaps of a few pixels bridged)."""
    row = GAP.sub(lambda m: b"\x01" * len(m.group(0)), row)
    longest = max(row.split(b"\x00"), key=len)
    return (row.find(longest), row.find(longest) + len(longest)) if longest else None


def groups(rows: list[bytes], width: int) -> list[tuple[int, int, int]]:
    """(top, bottom pixel row, how many lines) of the groups of lines to write on."""
    lines = []          # [top, bottom, x0, x1]
    for y, row in enumerate(rows):
        # a scanned line may wander from one pixel row to the next: each row is taken with the one below
        if y + 1 < len(rows):
            row = (int.from_bytes(row, "big") | int.from_bytes(rows[y + 1], "big")).to_bytes(len(row), "big")
        span = _span(row)
        if span and span[1] - span[0] >= MIN_LENGTH * width:
            if lines and lines[-1][1] == y - 1:
                last = lines[-1]
                last[1], last[2], last[3] = y, min(last[2], span[0]), max(last[3], span[1])
            else:
                lines.append([y, y, *span])
    for l in lines:
        l[0] += 1       # a row taken with the one below: the line starts a row lower
    lines = [l for l in lines if l[1] - l[0] < THIN]
    step_px = (STEP[0] * DPI / 72, STEP[1] * DPI / 72)

    def empty_between(a, b) -> bool:
        x0, x1 = min(a[2], b[2]), max(a[3], b[3])
        return not any(1 in rows[y][x0:x1] for y in range(a[1] + 2, b[0] - 1))

    def fits(run, nxt) -> bool:
        last, first = run[-1], run[0]
        step = nxt[0] - last[0]
        length = first[3] - first[2]
        return (step_px[0] <= step <= step_px[1]
                and (len(run) < 2 or abs(step - (run[1][0] - run[0][0])) <= 0.2 * (run[1][0] - run[0][0]) + 1)
                and abs((nxt[3] - nxt[2]) - length) <= 0.2 * length
                and abs(nxt[2] - first[2]) <= 0.1 * length
                and empty_between(last, nxt))

    found, run = [], []
    for line in lines:
        if run and fits(run, line):
            run.append(line)
            continue
        if len(run) >= MIN_LINES:
            found.append((run[0][0], run[-1][1], len(run)))
        run = [line]
    if len(run) >= MIN_LINES:
        found.append((run[0][0], run[-1][1], len(run)))
    return found


def place(blocks: list, found: list[tuple[float, float, int]], owners: dict[int, list], page_height: float,
          page: int) -> list:
    """The page's blocks with a "lines" block for every group, after the text above it.

    owners: {index of a block: its text-layer lines}. Without them (no text layer) a group
    goes before the text when it is in the upper half of the page, else after it."""
    out = list(blocks)
    for top, bottom, n in sorted(found, reverse=True):     # from the bottom: the places above stay put
        if owners:
            above = [i for i, own in owners.items() if max(l.bottom for l in own) <= top + 2]
            at = max(above) + 1 if above else min(owners)
        else:
            at = 0 if bottom < page_height / 2 else len(blocks)
        out.insert(at, base.Block("lines", level=n, page=page))
    return out
