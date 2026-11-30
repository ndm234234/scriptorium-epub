"""The marks over letters on a scanned page: arrow, bar or tilde, read from the pixels.

Runs in the recognition engine's Python (it has numpy and Pillow), started by vectors.py:

    python vector_marks.py job.json      ->  {"<block id>": ["arrow", "bar", ...], ...} on stdout

job.json: {"pdf": path, "dpi": 300, "pages": {"<0-based page>": {"size": [w, h] in PDF points,
"blocks": [{"id": ..., "bbox": [x0, y0, x1, y1] in PDF points}]}}}. The marks of a block come in
reading order (lines top to bottom, each left to right), so the k-th one belongs to the k-th
accent of the block's formulas.

The recognition model often reads the small arrow over a vector (ω⃗) as a bar or a tilde; the
arrow's head on the right tells them apart on the scan.
"""
import json
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image

INK = 140            # darker than this is ink
LINE_GAP = 25        # marks this many pixels apart in height are on different lines (at 300 dpi)


def components(ink):
    """(y0, y1, x0, x1, mask) of every 8-connected piece of ink."""
    H, W = ink.shape
    seen = np.zeros((H, W), dtype=bool)
    out = []
    ys, xs = np.nonzero(ink)
    for y, x in zip(ys.tolist(), xs.tolist()):
        if seen[y, x]:
            continue
        seen[y, x] = True
        q = deque([(y, x)])
        pts = []
        while q:
            cy, cx = q.popleft()
            pts.append((cy, cx))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = cy + dy, cx + dx
                    if 0 <= ny < H and 0 <= nx < W and ink[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        q.append((ny, nx))
        py = [p[0] for p in pts]
        px = [p[1] for p in pts]
        y0, y1, x0, x1 = min(py), max(py) + 1, min(px), max(px) + 1
        m = np.zeros((y1 - y0, x1 - x0), dtype=bool)
        for cy, cx in pts:
            m[cy - y0, cx - x0] = True
        out.append((y0, y1, x0, x1, m))
    return out


def kind(m):
    """arrow | bar | tilde | None for the mask of one mark."""
    h, w = m.shape
    rows = m.sum(1)
    shaft = [r for r in range(h) if rows[r] >= 0.75 * w]
    cols = [(x, np.nonzero(m[:, x])[0].mean()) for x in range(w) if m[:, x].any()]
    if not shaft:
        if len(cols) < 0.8 * w or h > 9:
            return None
        ends = (np.mean([c for _, c in cols[:max(2, w // 5)]]), np.mean([c for _, c in cols[-max(2, w // 5):]]))
        mid = np.mean([c for x, c in cols if w // 3 <= x < w - w // 3] or [0])
        if mid > max(ends) + 0.8:          # a cup: the breve of й
            return None
        if abs(ends[0] - ends[1]) >= 1.5 or max(c for _, c in cols) - min(c for _, c in cols) >= 2:
            return "tilde"
        return None
    # an arrow's head stands above and below its shaft at the right end; a bar is as thick all along
    tops = [int(np.nonzero(m[:, x])[0][0]) if m[:, x].any() else h for x in range(w)]
    bottoms = [int(np.nonzero(m[:, x])[0][-1]) if m[:, x].any() else -1 for x in range(w)]
    body = range(0, max(2, w // 2))                 # the shaft: the left half
    head = range(w - max(3, int(w * 0.4)), w)       # the head: the right 40%
    shaft_top = float(np.median([tops[x] for x in body]))
    shaft_bottom = float(np.median([bottoms[x] for x in body]))
    above = shaft_top - min(tops[x] for x in head)
    below = max(bottoms[x] for x in head) - shaft_bottom
    left_out = max(shaft_top - min(tops[x] for x in body), max(bottoms[x] for x in body) - shaft_bottom)
    # the breve of й: both ends up, the middle down (an arrow is up at the right end only)
    q = max(2, w // 4)
    middle = float(np.median([tops[x] for x in range(w // 3, w - w // 3)] or [shaft_top]))
    if min(tops[:q]) <= middle - 2 and min(tops[-q:]) <= middle - 2:
        return None
    if above >= 1 and below >= 1 and above + below >= 2 and left_out < min(above, below) + 1:
        return "arrow"
    if above <= 0.5 and below <= 0.5 and left_out <= 0.5:
        return "bar"
    return None


def marks(gray, box):
    """The marks over letters inside box (x0, y0, x1, y1 in pixels), in reading order."""
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    x0, y0 = max(0, x0 - 4), max(0, y0 - 4)
    region = gray[y0:y1 + 4, x0:x1 + 4] < INK
    comps = components(region)
    found = []
    for i, (cy0, cy1, cx0, cx1, m) in enumerate(comps):
        w, h = cx1 - cx0, cy1 - cy0
        if not (10 <= w <= 60 and h <= 14 and w >= 1.8 * h):
            continue
        below = [c for j, c in enumerate(comps) if j != i and 0 <= c[0] - cy1 <= 10
                 and c[2] < cx1 and c[3] > cx0 and 0.5 * w <= c[3] - c[2] <= 2.2 * w]
        if not below:
            continue
        # the top stroke of "=": what is under it is just as thin and as wide
        if all(b[1] - b[0] <= 1.6 * h and abs((b[3] - b[2]) - w) <= 0.3 * w for b in below):
            continue
        if not any(b[1] - b[0] > h for b in below):
            continue
        k = kind(m)
        if k:
            found.append((x0 + cx0, y0 + cy0, k))
    found.sort(key=lambda t: t[1])
    lines, cur = [], []
    for f in found:
        if cur and f[1] - cur[-1][1] > LINE_GAP:
            lines.append(cur)
            cur = []
        cur.append(f)
    if cur:
        lines.append(cur)
    return [f[2] for line in lines for f in sorted(line, key=lambda t: t[0])]


def render(pdf: str, page: int, dpi: int, tmp: Path):
    """Page (0-based) of the PDF as a grey numpy array."""
    out = tmp / f"p{page}"
    subprocess.run(["pdftoppm", "-f", str(page + 1), "-l", str(page + 1), "-r", str(dpi), "-gray",
                    pdf, str(out)], check=True, capture_output=True, timeout=300)
    made = sorted(tmp.glob(f"p{page}*.pgm"))
    with Image.open(made[0]) as im:
        gray = np.asarray(im.convert("L"))
    for f in made:
        f.unlink()
    return gray


def run(job: dict) -> dict:
    out = {}
    dpi = job.get("dpi", 300)
    with tempfile.TemporaryDirectory(prefix="pdf2epub-marks-") as tmp_name:
        for page, info in job["pages"].items():
            gray = render(job["pdf"], int(page), dpi, Path(tmp_name))
            sx, sy = gray.shape[1] / info["size"][0], gray.shape[0] / info["size"][1]
            for b in info["blocks"]:
                x0, y0, x1, y1 = b["bbox"]
                out[b["id"]] = marks(gray, (x0 * sx, y0 * sy, x1 * sx, y1 * sy))
    return out


if __name__ == "__main__":
    print(json.dumps(run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))))
