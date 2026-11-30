"""Vector arrows the recognition model read as bars or tildes, put back from the scan.

The model often writes \\bar{\\omega} or \\tilde{\\omega} for ω⃗: the small arrow over a letter
looks like a bar or a wave to it. Marker is asked to mark every block of its HTML with its id
(--add_block_ids) and to write where every block is on the page (--debug_json, blocks.json).
vector_marks.py, run in the engine's Python, reads the marks over the letters of those blocks
from the pixels. Where a block has as many marks on the scan as accents in its formulas, an
accent the scan shows as an arrow becomes \\vec. Nothing else changes: a block whose counts
differ is left as it is, and an arrow is never made into anything else.
"""
import json
import re
import subprocess
import tempfile
from pathlib import Path

MARKS_SCRIPT = Path(__file__).resolve().parent / "vector_marks.py"
DPI = 300
TIMEOUT = 600
# accents over one symbol, the way the model writes them: \bar{\omega}, \tilde x, \vec{v}
ACCENT = re.compile(r"\\(vec|overrightarrow|bar|overline|tilde|widetilde|hat|widehat)\b\s*"
                    r"(\{\s*(?:\\[A-Za-z]+|\\mathbf\s*\{\s*[A-Za-z]\s*\}|[A-Za-z0-9])\s*\}|\\[A-Za-z]+|[A-Za-z0-9])?")
TO_ARROW = {"bar", "overline", "tilde", "widetilde"}
TAG = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9]*)\b([^>]*?)(/?)>")
BLOCK_ID = re.compile(r"""\sdata-block-id=(['"])([^'"]*)\1""")
VOID = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "source", "wbr"}
NOTE = "<!-- pdf2epub vectors: {} -->"
NOTE_RE = re.compile(r"<!-- pdf2epub vectors: (\d+) -->")
FAILED = "<!-- pdf2epub vectors failed: {} -->"
FAILED_RE = re.compile(r"<!-- pdf2epub vectors failed: (.*?) -->", re.S)


def accents(html_text: str) -> dict[str, list[tuple[int, int, str, bool]]]:
    """For every block id: the accents in its formulas, in order, as (start, end, name, single).

    single: over one symbol (only those are changed). An accent belongs to the innermost
    element with a block id around it."""
    found: dict[str, list] = {}
    stack: list[tuple[str, str | None]] = []
    pos, math = 0, 0
    for m in TAG.finditer(html_text):
        if math:
            owner = next((b for _, b in reversed(stack) if b), None)
            for a in ACCENT.finditer(html_text, pos, m.start()):
                if owner:
                    found.setdefault(owner, []).append((a.start(), a.end(), a.group(1), a.group(2) is not None))
        pos = m.end()
        closing, tag, attrs, selfclosing = m.group(1), m.group(2).lower(), m.group(3), m.group(4)
        if closing:
            for k in range(len(stack) - 1, -1, -1):
                if stack[k][0] == tag:
                    del stack[k:]
                    break
            if tag == "math":
                math = max(0, math - 1)
        elif tag not in VOID and not selfclosing:
            bid = BLOCK_ID.search(attrs)
            stack.append((tag, bid.group(2) if bid else None))
            if tag == "math":
                math += 1
    return found


def _key(block_id: str) -> tuple[int, int] | None:
    m = re.fullmatch(r"/page/(\d+)/[A-Za-z]+/(\d+)", block_id)
    return (int(m.group(1)), int(m.group(2))) if m else None


def boxes(blocks_json: list) -> tuple[dict, dict]:
    """Marker's blocks.json -> ({(page, block): bbox}, {page: (width, height)})."""
    where, sizes = {}, {}
    for page in blocks_json:
        p = page["page_id"]
        x0, y0, x1, y1 = page["polygon"]["bbox"]
        sizes[p] = (x1 - x0, y1 - y0)
        for b in page.get("children") or []:
            if isinstance(b.get("polygon"), dict):
                where[(p, b["block_id"])] = b["polygon"]["bbox"]
    return where, sizes


def job_for(found: dict, where: dict, sizes: dict, pdf: Path) -> dict:
    """What vector_marks.py should look at: blocks with an accent it may change."""
    pages: dict[str, dict] = {}
    for bid, acc in found.items():
        key = _key(bid)
        if not key or key not in where or not any(name in TO_ARROW and single for _, _, name, single in acc):
            continue
        page = pages.setdefault(str(key[0]), {"size": list(sizes[key[0]]), "blocks": []})
        page["blocks"].append({"id": bid, "bbox": where[key]})
    return {"pdf": str(pdf), "dpi": DPI, "pages": pages}


def apply(html_text: str, found: dict, seen: dict) -> tuple[str, dict[str, int]]:
    """\\bar or \\tilde -> \\vec where the scan shows an arrow, in blocks whose counts agree.
    Returns the HTML and the number of changes per block id."""
    edits, made = [], {}
    for bid, acc in found.items():
        kinds = seen.get(bid)
        if kinds is None or len(kinds) != len(acc):
            continue
        for (start, end, name, single), k in zip(acc, kinds):
            if k == "arrow" and name in TO_ARROW and single:
                edits.append((start, start + 1 + len(name), "\\vec"))
                made[bid] = made.get(bid, 0) + 1
    for start, end, text in sorted(edits, reverse=True):
        html_text = html_text[:start] + text + html_text[end:]
    return html_text, made


def strip_ids(html_text: str) -> str:
    return BLOCK_ID.sub("", html_text)


def page_of(block_id: str) -> int | None:
    key = _key(block_id)
    return key[0] if key else None


def fix(html_text: str, blocks_file: Path, pdf: Path, python: Path,
        runner=subprocess.run) -> tuple[str, dict, str | None]:
    """Marker's HTML with arrows put back; {0-based page: accents changed}; what went wrong.

    Anything going wrong leaves the HTML as Marker wrote it (the ids are taken out either way)."""
    try:
        found = accents(html_text)
        where, sizes = boxes(json.loads(blocks_file.read_text(encoding="utf-8")))
        job = job_for(found, where, sizes, pdf)
        if not job["pages"]:
            return strip_ids(html_text), {}, None
        with tempfile.TemporaryDirectory(prefix="pdf2epub-vectors-") as tmp:
            job_file = Path(tmp) / "job.json"
            job_file.write_text(json.dumps(job), encoding="utf-8")
            res = runner([str(python), str(MARKS_SCRIPT), str(job_file)], capture_output=True, timeout=TIMEOUT)
        if res.returncode != 0:
            tail = (res.stderr or b"").decode(errors="replace").strip().splitlines()
            raise RuntimeError(tail[-1] if tail else f"exit code {res.returncode}")
        seen = json.loads(res.stdout)
        fixed, made = apply(html_text, found, seen)
        per_page: dict[int, int] = {}
        for bid, n in made.items():
            per_page[page_of(bid)] = per_page.get(page_of(bid), 0) + n
        return strip_ids(fixed), per_page, None
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as e:
        return strip_ids(html_text), {}, f"{type(e).__name__}: {e}"


def note(page_html: str, n: int) -> str:
    """The count rides along with the page (the cache keeps it); merging ignores comments."""
    return page_html + NOTE.format(n) if n else page_html


def noted(page_html: str) -> int:
    m = NOTE_RE.search(page_html or "")
    return int(m.group(1)) if m else 0


def failure(page_html: str) -> str | None:
    m = FAILED_RE.search(page_html or "")
    return m.group(1) if m else None
