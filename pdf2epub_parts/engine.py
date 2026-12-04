"""The recognition engine of pdf2epub: Marker (with Surya) and llama.cpp.

They need Python 3.12, PyTorch and a few GB of models, so they live in their own
folder (ENGINE_DIR), never in the project and never in the system Python. This
module installs them on first use and runs them; it uses only the standard library.
"""

import hashlib
import html
import json
import os
import platform
import re
import signal
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from pdf2epub_parts import figures, vectors

ENGINE_DIR = Path.home() / ".local" / "share" / "pdf2epub"

# Exact versions: a newer Marker may change the HTML the rest of pdf2epub reads
UV_VERSION = "0.13.9"
PYTHON_VERSION = "3.12"
TORCH = "torch==2.15.0"
TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
MARKER = ("marker-pdf==2.2.0", "surya-ocr==0.23.0")
MATHML = "latex2mathml==3.77.0"      # Marker writes formulas in LaTeX; EPUB shows MathML
LLAMA_RELEASE = "b12681"
LLAMA_URL = (f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_RELEASE}/"
             f"llama-{LLAMA_RELEASE}-bin-ubuntu-x64.tar.gz")
LLAMA_SHA256 = "61f04060b691efc99708ff9ca59564a24de3073543f35b1c084e1b8cb73e6da0"

# The same llama.cpp built for NVIDIA cards (CUDA 12.8), and the CUDA libraries it needs.
# It carries code for every card from the GTX 900 series on (older ones as PTX that the
# driver compiles on first use, which needs a driver that knows CUDA 12.8: 570 or newer).
_LLAMA_BASE = f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_RELEASE}/"
LLAMA_CUDA = (
    (_LLAMA_BASE + f"llama-{LLAMA_RELEASE}-bin-ubuntu-cuda-12.8-x64.tar.gz",
     "371ccfd65fce0679c636bf92a506c7cbbabd6b7e73434d06ddd97070991b7aae"),
    (_LLAMA_BASE + f"cudart-llama-{LLAMA_RELEASE}-bin-ubuntu-cuda-12.8-x64.tar.gz",
     "24306aba41f8aa4e15456b4c2c977ec5a88b9d3be2e249defa9a70c020705de2"),
)
# Marker downloads this font on its first run and gives the server only 15 s: on a slow line
# (seen in WSL2) every page failed with "Read timed out". So the engine fetches it beforehand.
FONT_URL = "https://models.datalab.to/artifacts/GoNotoCurrent-Regular.ttf"
FONT_SHA256 = "882afbab965608c2d2bc627fd8016b962aa5a6be2d358f9de24a7b5967c5632e"
FONT_FILE = (Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
             / "datalab" / "marker" / "fonts" / "GoNotoCurrent-Regular.ttf")
LLAMA_CUDA_NEEDS = (12, 8)       # CUDA version the driver must support
TORCH_CUDA_NEEDS = (13, 0)       # PyTorch 2.15 from PyPI is built for CUDA 13
TORCH_CUDA_CARDS = (7, 5)        # ... which supports cards from the RTX 20 series on


@dataclass(frozen=True)
class Gpu:
    """An NVIDIA card as nvidia-smi reports it."""
    name: str
    compute: tuple[int, int]     # compute capability: 6.1 for a GTX 1050 Ti, 8.6 for an RTX 3060
    cuda: tuple[int, int]        # the newest CUDA the driver supports
    memory_mb: int


def _version(text: str) -> tuple[int, int] | None:
    m = re.fullmatch(r"\s*(\d+)\.(\d+)\s*", text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def detect_gpu(runner=subprocess.run) -> Gpu | None:
    """The first NVIDIA card, or None when there is none (or no driver, as in a virtual machine).

    Works the same in WSL2, where the Windows driver provides nvidia-smi."""
    def ask(args):
        try:
            res = runner(["nvidia-smi", *args], capture_output=True, text=True, check=False, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return res.stdout if res.returncode == 0 else None

    table = ask(["--query-gpu=name,compute_cap,memory.total", "--format=csv,noheader,nounits"])
    header = ask([])
    if not table or not header:
        return None
    parts = [p.strip() for p in table.strip().splitlines()[0].split(",")]
    cuda = re.search(r"CUDA Version:\s*(\d+\.\d+)", header)
    if len(parts) != 3 or cuda is None or _version(parts[1]) is None or not parts[2].isdigit():
        return None
    return Gpu(parts[0], _version(parts[1]), _version(cuda.group(1)), int(parts[2]))


@dataclass(frozen=True)
class Engine:
    python: Path
    marker_single: Path
    llama_server: Path
    gpu: str | None = None       # the card llama.cpp reads on; None: the processor


def _server(folder: Path) -> Path | None:
    return next((p for p in sorted(folder.glob("**/llama-server")) if p.is_file()), None)


def _stamp(root: Path, name: str) -> str | None:
    try:
        return (root / f".step-{name}").read_text().strip()
    except OSError:
        return None


def _paths(root: Path, gpu: Gpu | None = None) -> Engine | None:
    server = _server(root / "llama")
    if server is None:
        return None
    python, marker = root / "venv" / "bin" / "python", root / "venv" / "bin" / "marker_single"
    if gpu is not None and _stamp(root, "llama-cuda") == "ok":
        cuda_server = _server(root / "llama-cuda")
        if cuda_server is not None:
            return Engine(python, marker, cuda_server, gpu.name)
    return Engine(python, marker, server)


def find_engine(root: Path = ENGINE_DIR, gpu: Gpu | None = None) -> Engine | None:
    """The installed engine, or None when it is missing or not fully installed.

    With a card, llama.cpp is the CUDA one when it is installed and works."""
    if not (root / ".complete").exists():
        return None
    engine = _paths(root, gpu)
    if engine is None or not all(p.exists() for p in (engine.python, engine.marker_single, engine.llama_server)):
        return None
    return engine


class _StepFailed(Exception):
    pass


class _MissingLibrary(Exception):
    """A system library llama.cpp needs is not installed (a fresh WSL2 Ubuntu has no libgomp1)."""


_PACKAGES = {"libgomp.so.1": "libgomp1"}      # library -> the Debian/Ubuntu package with it


def missing_library(server: Path, runner=subprocess.run) -> str | None:
    """The system library llama-server can't start without, or None when it starts."""
    try:
        res = runner([str(server), "--version"], capture_output=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(rb"error while loading shared libraries: ([^:\s]+)", (res.stdout or b"") + (res.stderr or b""))
    return m.group(1).decode(errors="replace") if m else None


def install_hint(library: str) -> str:
    package = _PACKAGES.get(library)
    return f"run `sudo apt install {package}`" if package else f"install the system package with {library}"


def ensure_engine(log: Callable[[str], None], root: Path = ENGINE_DIR,
                  runner=subprocess.run, fetch=urllib.request.urlretrieve,
                  detect: Callable[[], Gpu | None] = detect_gpu) -> Engine | None:
    """Install the engine if needed (one time, ~3 GB) and return it; None if that fails.

    Every finished step leaves a stamp, so an interrupted or failed install continues
    where it stopped the next time. With an NVIDIA card, llama.cpp (and, on cards from the
    RTX 20 series on, PyTorch) is also installed for it; when that fails, books are read
    on the processor as before.
    """
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "AMD64"):
        log(f"   The recognition engine works on Linux (x86-64) only for now, not on "
            f"{platform.system()} {platform.machine()}")
        return None
    env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(root / "python"), UV_CACHE_DIR=str(root / "uv-cache"))
    uv = root / "bootstrap" / "bin" / "uv"
    python = root / "venv" / "bin" / "python"

    def run(args):
        res = runner([str(a) for a in args], env=env, capture_output=True, check=False)
        if res.returncode != 0:
            tail = (res.stderr or b"").decode(errors="replace").strip().splitlines()[-3:]
            raise _StepFailed(" ".join(tail) or f"exit code {res.returncode}")

    def unpack(url: str, sha256: str, target: Path) -> None:
        part = root / "llama.tar.gz.part"
        fetch(url, str(part))
        h = hashlib.sha256()
        with open(part, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != sha256:
            part.unlink(missing_ok=True)
            raise _StepFailed(f"llama.cpp download has a wrong checksum ({h.hexdigest()[:12]}…)")
        with tarfile.open(part) as tf:
            tf.extractall(target, filter="data")
        part.unlink()

    def get_llama():
        target = root / "llama"
        shutil.rmtree(target, ignore_errors=True)
        unpack(LLAMA_URL, LLAMA_SHA256, target)
        if _paths(root) is None:
            raise _StepFailed("llama-server not found in the llama.cpp archive")

    def get_llama_cuda():
        target = root / "llama-cuda"
        if not (target / ".unpacked").exists():          # downloaded once, checked on every try
            shutil.rmtree(target, ignore_errors=True)
            for url, sha256 in LLAMA_CUDA:
                unpack(url, sha256, target)
            server = _server(target)
            if server is None:
                raise _StepFailed("llama-server not found in the llama.cpp archive")
            # the CUDA libraries come in a folder of their own; llama-server looks next to itself
            for lib in target.glob("*/*.so*"):
                if lib.parent != server.parent:
                    shutil.move(str(lib), server.parent / lib.name)
            (target / ".unpacked").write_text("")
        server = _server(target)
        if (lib := missing_library(server, runner)) is not None:
            raise _MissingLibrary(lib)
        try:
            res = runner([str(server), "--list-devices"], capture_output=True, check=False, timeout=120)
        except subprocess.TimeoutExpired:
            raise _StepFailed("llama.cpp did not answer") from None
        seen = (res.stdout or b"") + (res.stderr or b"")
        if b"CUDA0" not in seen:
            tail = seen.decode(errors="replace").strip().splitlines()[-2:]
            raise _StepFailed(f"llama.cpp does not see the card ({' '.join(tail) or res.returncode})")

    def torch_cuda():
        run([uv, "pip", "install", "-q", "--python", python, "--reinstall-package", "torch", TORCH])
        try:
            run([python, "-c", "import torch; print(torch.ones(2, device='cuda').sum().item())"])
        except _StepFailed:
            run([uv, "pip", "install", "-q", "--python", python, "--reinstall-package", "torch",
                 TORCH, "--index-url", TORCH_INDEX])
            raise

    def add_gpu(gpu: Gpu | None) -> None:
        """llama.cpp (and PyTorch) for the card. A step that failed is tried again only with
        another driver, so a card that can't be used costs nothing on the next runs; a missing
        system library is not the card's fault, so then it is tried again every time."""
        if gpu is None:
            return
        driver = f"{gpu.cuda[0]}.{gpu.cuda[1]}"
        if gpu.cuda < LLAMA_CUDA_NEEDS:
            log(f"   🎮 {gpu.name}: its driver knows CUDA {driver}, recognition on the card needs "
                f"{LLAMA_CUDA_NEEDS[0]}.{LLAMA_CUDA_NEEDS[1]} (an NVIDIA driver 570 or newer): "
                "reading on the processor")
            return
        wanted = [("llama-cuda", "llama.cpp for the graphics card (~800 MB)", get_llama_cuda)]
        if gpu.compute >= TORCH_CUDA_CARDS and gpu.cuda >= TORCH_CUDA_NEEDS:
            wanted.append(("torch-cuda", "PyTorch for the graphics card (~3 GB)", torch_cuda))
        for name, what, action in wanted:
            if _stamp(root, name) in ("ok", f"failed driver {driver}"):
                continue
            log(f"   • {what} …")
            try:
                action()
            except _MissingLibrary as e:
                log(f"⚠️  The {what} can't start, {e} is missing: {install_hint(str(e))}, "
                    "then start again. Reading on the processor this time")
                continue
            except (_StepFailed, OSError, tarfile.TarError) as e:
                log(f"⚠️  Could not set up {what} ({e}): reading on the processor")
                (root / f".step-{name}").write_text(f"failed driver {driver}")
                if name == "llama-cuda":
                    shutil.rmtree(root / "llama-cuda", ignore_errors=True)
                continue
            (root / f".step-{name}").write_text("ok")

    def get_font() -> None:
        if FONT_FILE.is_file():
            return
        log("   • a font for Marker (15 MB) …")
        FONT_FILE.parent.mkdir(parents=True, exist_ok=True)
        part = FONT_FILE.with_name(FONT_FILE.name + ".part")
        error = None
        for _ in range(3):
            try:
                fetch(FONT_URL, str(part))
                if hashlib.sha256(part.read_bytes()).hexdigest() == FONT_SHA256:
                    os.replace(part, FONT_FILE)
                    return
                error = "a wrong checksum"
            except OSError as e:
                error = e
        part.unlink(missing_ok=True)
        log(f"⚠️  Could not download the font for Marker ({error}): Marker will try itself")

    def ready(gpu: Gpu | None) -> Engine | None:
        add_extras()
        get_font()
        engine = find_engine(root)
        if engine is None:
            return None
        if (lib := missing_library(engine.llama_server, runner)) is not None:
            log(f"❌ The recognition engine can't start, {lib} is missing: {install_hint(lib)}, "
                "then start again")
            return None
        add_gpu(gpu)
        engine = find_engine(root, gpu)
        if engine is None:
            return None
        if engine.gpu:
            log(f"🎮 Recognition runs on the graphics card: {engine.gpu} ({gpu.memory_mb} MB)")
        elif gpu is None:
            log("💻 Recognition runs on the processor: no NVIDIA graphics card is seen "
                "(nvidia-smi is missing or does not answer; a virtual machine has none)")
        elif (_stamp(root, "llama-cuda") or "").startswith("failed driver"):
            log(f"💻 Recognition runs on the processor: {gpu.name} could not be used with this "
                "driver, it is tried again after a driver update")
        elif gpu.cuda >= LLAMA_CUDA_NEEDS:
            log(f"💻 Recognition runs on the processor this time, not on {gpu.name} (see above)")
        return engine

    steps = [
        ("bootstrap", "a helper for installing Python", lambda: (
            run([sys.executable, "-m", "venv", root / "bootstrap"]),
            run([root / "bootstrap" / "bin" / "pip", "install", "-q", f"uv=={UV_VERSION}"]))),
        ("python", f"Python {PYTHON_VERSION}", lambda: run(
            [uv, "venv", "-q", "--python", PYTHON_VERSION, root / "venv"])),
        ("torch", "PyTorch (CPU)", lambda: run(
            [uv, "pip", "install", "-q", "--python", python, TORCH, "--index-url", TORCH_INDEX])),
        ("marker", "Marker and Surya", lambda: run(
            [uv, "pip", "install", "-q", "--python", python, *MARKER])),
        ("llama", f"llama.cpp {LLAMA_RELEASE}", get_llama),
    ]
    # steps a book can do without: one that fails is tried again next time, the books are read anyway
    extras = [
        ("mathml", "formula converter", lambda: run([uv, "pip", "install", "-q", "--python", python, MATHML])),
    ]

    def add_extras() -> None:
        for name, what, action in extras:
            if (root / f".step-{name}").exists():
                continue
            log(f"   • {what} …")
            try:
                action()
            except (_StepFailed, OSError) as e:
                log(f"⚠️  Could not install the {what} ({e}): formulas stay as LaTeX this time")
                continue
            (root / f".step-{name}").write_text("")

    gpu = detect()
    if find_engine(root) is not None:
        return ready(gpu)
    root.mkdir(parents=True, exist_ok=True)
    todo = [s for s in steps if not (root / f".step-{s[0]}").exists()]
    if todo:
        log("⬇️  Installing the recognition engine (one time, ~3 GB; models are downloaded on first use)")
    for name, what, action in todo:
        log(f"   • {what} …")
        try:
            action()
        except (_StepFailed, OSError, tarfile.TarError) as e:
            log(f"❌ Could not install {what}: {e}")
            if name == "bootstrap":
                log("   Python can't make virtual environments here: on Debian/Ubuntu run "
                    "`sudo apt install python3-venv`, then start again")
            return None
        (root / f".step-{name}").write_text("")
    engine = _paths(root)
    if engine is None:
        log("❌ The engine is incomplete after installing")
        return None
    (root / ".complete").write_text("")
    return ready(gpu)


_TO_MATHML = """\
import json, sys
from latex2mathml.converter import convert
out = []
for latex, block in json.load(sys.stdin):
    try:
        out.append(convert(latex, display="block" if block else "inline"))
    except Exception:
        out.append(None)
json.dump(out, sys.stdout)
"""


# the brackets of LaTeX's matrices in brackets: pmatrix is ( ), bmatrix [ ] and so on
_BRACKETS = {"p": ("(", ")"), "b": ("[", "]"), "B": (r"\{", r"\}"), "v": ("|", "|"), "V": (r"\|", r"\|")}
_MATRIX = re.compile(r"\\(begin|end)\{([pbBvV])matrix\}")
_PRIMES = re.compile(r"'{3,}")


def _for_converter(latex: str) -> str:
    """The formula written so latex2mathml reads it right; what it means stays the same.

    A matrix in brackets with a subscript (A = \\begin{pmatrix}…\\end{pmatrix}_{3\\times5}) came
    out as an <msub> of four parts, the bracket, the table, the bracket and the index: readers
    showed the numbers small and the brackets short. Written as \\left( \\begin{matrix} … \\right)
    it is one part. Three or more primes (f''') made the converter fail with "double
    superscripts" and the formula stayed LaTeX: written as ^{\\prime\\prime\\prime} they don't."""
    def matrix(m):
        left, right = _BRACKETS[m.group(2)]
        return rf"\left{left}\begin{{matrix}}" if m.group(1) == "begin" else rf"\end{{matrix}}\right{right}"
    latex = _MATRIX.sub(matrix, latex)
    return _PRIMES.sub(lambda m: "^{" + r"\prime" * len(m.group(0)) + "}", latex)


def _clean_mathml(mathml) -> str | None:
    """The converter's MathML made fit for a book, or None when it can't be.

    latex2mathml copies LaTeX's alignment mark (the & of "y &= 1") as a bare <mi>&</mi>, which
    is not XML: one such formula made the whole book fail its check after hours of reading.
    It marks a place, not a character to show (a written & comes as &#x00026;), so it goes.
    Anything else that is not well-formed leaves the formula as LaTeX text."""
    if not isinstance(mathml, str):
        return None
    mathml = mathml.replace("<mi>&</mi>", "")
    try:
        ET.fromstring(mathml)
    except ET.ParseError:
        return None
    return mathml


def latex_to_mathml(engine: Engine, formulas: list[tuple[str, bool]], runner=subprocess.run) -> list[str | None]:
    """MathML of each (LaTeX, is a block formula); None for one that can't be converted
    (or for all, when the converter is not installed)."""
    if not formulas:
        return []
    try:
        sent = [(_for_converter(latex), block) for latex, block in formulas]
        res = runner([str(engine.python), "-c", _TO_MATHML], input=json.dumps(sent).encode(),
                     capture_output=True, check=False, timeout=600)
        out = json.loads(res.stdout) if res.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        out = None
    if not isinstance(out, list) or len(out) != len(formulas):
        return [None] * len(formulas)
    return [_clean_mathml(m) for m in out]


# ---------------------------------------------------------------- running Marker

TIMEOUT_START = 1800    # s: loading (on the first run also downloading) the models
TIMEOUT_PAGE = 1800     # s per page; accurate normally needs about 120
# s one request to llama.cpp may take. Surya's own 600 was reached on a processor busy with
# other work, and Surya then asked again at a higher temperature: a different, worse reading.
# A slow machine only reads slower; this is there for a server that hangs.
TIMEOUT_REQUEST = 3600


def marker_timeout(pages: int) -> int:
    """Seconds one Marker run on that many pages may take: always more than one request."""
    return TIMEOUT_START + TIMEOUT_REQUEST + TIMEOUT_PAGE * pages


class MarkerError(Exception):
    """Marker failed or produced nothing."""


def split_pages(html_text: str) -> dict[int, str]:
    """Marker's paginated HTML -> {page index (0-based): inner HTML of that page}."""
    pages: dict[int, str] = {}
    # <div class="page" data-page-id="7">, maybe with more attributes (data-block-id)
    opener = re.compile(r"<div\s+class=['\"]page['\"][^>]*?\sdata-page-id=['\"](\d+)['\"][^>]*>")
    tag = re.compile(r"<(/?)div\b[^>]*>", re.I)
    pos = 0
    while (m := opener.search(html_text, pos)):
        depth, i = 1, m.end()
        while depth and (t := tag.search(html_text, i)):
            depth += -1 if t.group(1) else 1
            i = t.end()
        end = t.start() if depth == 0 else len(html_text)
        pages[int(m.group(1))] = html_text[m.end():end].strip()
        pos = i
    return pages


def llama_threads() -> int:
    """Threads for llama.cpp: half of the processor's."""
    return max(1, (os.cpu_count() or 2) // 2)


def run_marker(engine: Engine, pdf: Path, mode: str, pages: list[int], out_dir: Path,
               runner=subprocess.run) -> dict[int, str]:
    """Recognise the given pages (0-based) of the PDF in "fast" or "accurate" mode.

    Pictures Marker cuts out are moved to out_dir/images and the pages point to them.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    # Marker writes <output_dir>/<pdf name>/<pdf name>.html: a long book name in the work folder
    # passed the 260 characters a Windows shared folder allows for a path. So Marker works in
    # the system temp folder on a short link to the PDF.
    tmp = Path(tempfile.mkdtemp(prefix=f"marker-{mode}-"))
    try:
        short = tmp / "book.pdf"
        try:
            short.symlink_to(pdf.resolve())
        except OSError:
            shutil.copyfile(pdf, short)
        args = [engine.marker_single, short, "--mode", mode, "--force_ocr", "--strip_existing_ocr",
                "--paginate_output", "--output_format", "html",
                "--page_range", ",".join(str(p) for p in pages), "--output_dir", tmp / "out"]
        if mode == "accurate":
            # where every block is, to put back the vector arrows the model read as bars (vectors.py)
            args += ["--add_block_ids", "--debug_json", "--debug_data_folder", tmp / "debug"]
        env = dict(os.environ, LLAMA_CPP_BINARY=str(engine.llama_server))
        # Surya picks vLLM (a Docker image) by itself when it sees an NVIDIA card
        env.setdefault("SURYA_INFERENCE_BACKEND", "llamacpp")
        # the model may write its end mark as text ("<|im_end|>") and then go on until the token cap:
        # minutes of a loop that is cut out anyway (merge.cut_loop). It stops there instead.
        env.setdefault("SURYA_STOP_STRINGS", "<|im_end|>")
        # the model is loaded once for the book, not for every few pages: the next Marker run
        # finds the server; stop_llama_server ends it when the book is done
        env.setdefault("SURYA_INFERENCE_KEEP_ALIVE", "true")
        # llama.cpp takes every processor thread by default, while Marker works on the same ones
        # and some cores may be slow ones: half of them read twice as fast (same text)
        env.setdefault("LLAMA_CPP_EXTRA_ARGS", f"-t {llama_threads()}")
        env.setdefault("SURYA_INFERENCE_TIMEOUT_SECONDS", str(TIMEOUT_REQUEST))
        try:
            res = runner([str(a) for a in args], env=env, capture_output=True, check=False,
                         timeout=marker_timeout(len(pages)))
        except subprocess.TimeoutExpired:
            raise MarkerError(f"Marker {mode} took too long on pages {pages}") from None
        found = sorted((tmp / "out").glob("*/*.html"))
        if res.returncode != 0 or not found:
            tail = (res.stderr or b"").decode(errors="replace").strip().splitlines()[-3:]
            raise MarkerError(f"Marker {mode} failed on pages {pages}: {' '.join(tail) or res.returncode}")
        html_text = found[0].read_text(encoding="utf-8")
        images = out_dir / "images"
        for f in found[0].parent.iterdir():
            if f.suffix.lower() in (".jpeg", ".jpg", ".png", ".gif", ".webp"):
                images.mkdir(exist_ok=True)
                target = images / f"{mode}-{f.name}"
                shutil.move(str(f), target)
                html_text = re.sub(r"""src=(['"])""" + re.escape(f.name) + r"\1",
                                   lambda _: f'src="{html.escape(str(target))}"', html_text)
        if mode != "accurate":
            return split_pages(html_text)
        blocks = next(iter(sorted((tmp / "debug").glob("*/blocks.json"))), tmp / "debug" / "blocks.json")
        html_text, figure_problem = figures.fix(html_text, blocks, short, runner=runner)
        html_text, changed, problem = vectors.fix(html_text, blocks, short, engine.python, runner=runner)
        problem = problem or figure_problem
        result = split_pages(html_text)
        for n in result:
            result[n] = vectors.note(result[n], changed.get(n, 0))
        if problem and result:
            first = min(result)
            result[first] += vectors.FAILED.format(html.escape(problem.replace("--", "- -"))[:300])
        return result
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _in_use(pid: int) -> bool:
    """The server's parent is a Marker that is still running (another book is being read)."""
    try:
        ppid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        return b"marker_single" in Path(f"/proc/{ppid}/cmdline").read_bytes()
    except (OSError, ValueError, IndexError):
        return False


def stop_llama_server(engine: Engine) -> None:
    """Stop the llama-servers of this engine that Marker left running; one a running Marker
    still talks to (another book converted at the same time) is left alone."""
    target = str(engine.llama_server.resolve()) if engine.llama_server.exists() else str(engine.llama_server)
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if os.readlink(proc / "exe") != target:
                continue
            pid = int(proc.name)
            if _in_use(pid):
                continue
            os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError):
            continue
        for _ in range(50):
            if not Path(f"/proc/{pid}").exists():
                break
            time.sleep(0.1)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
