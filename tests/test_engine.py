"""Tests for pdf2epub_parts.engine: installing and running the recognition engine."""

import hashlib
import io
import re
import subprocess
import sys
import tarfile
import tempfile
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pdf2epub_parts.engine as eng  # noqa: E402


def fake_tarball(name: str = "llama-b12681/llama-server") -> bytes:
    """A llama.cpp-like archive with a llama-server (or another file) inside."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        data = b"#!/bin/sh\necho llama\n"
        info = tarfile.TarInfo(name)
        info.size, info.mode = len(data), 0o755
        tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeRunner:
    """Records commands and creates the files a real install would leave behind."""

    def __init__(self, root: Path, fail_on: str | None = None, devices: bytes = b"CUDA0: NVIDIA card",
                 missing: str | None = None):
        self.root, self.fail_on, self.calls, self.devices, self.missing = root, fail_on, [], devices, missing

    def __call__(self, args, **kw):
        args = [str(a) for a in args]
        self.calls.append((args, kw.get("env")))
        joined = " ".join(args)
        if self.fail_on and self.fail_on in joined:
            self.fail_on = None                       # fails only once
            return subprocess.CompletedProcess(args, 1, b"", b"network error")
        if "-m venv" in joined:
            (self.root / "bootstrap/bin").mkdir(parents=True, exist_ok=True)
            (self.root / "bootstrap/bin/uv").write_text("")
        if " venv " in joined and "--python" in args:
            (self.root / "venv/bin").mkdir(parents=True, exist_ok=True)
            (self.root / "venv/bin/python").write_text("")
        if "marker-pdf==" in joined:
            (self.root / "venv/bin/marker_single").write_text("")
        if "--version" in args:
            if self.missing and self.missing[0] in args[0]:
                return subprocess.CompletedProcess(args, 127, b"", (
                    f"{args[0]}: error while loading shared libraries: {self.missing[1]}: "
                    "cannot open shared object file: No such file or directory").encode())
            return subprocess.CompletedProcess(args, 0, b"version: 12681", b"")
        if "--list-devices" in args:
            return subprocess.CompletedProcess(args, 0, self.devices, b"")
        return subprocess.CompletedProcess(args, 0, b"", b"")


class FakeFetch:
    def __init__(self, data: bytes, by_url: dict[str, bytes] | None = None):
        self.data, self.by_url, self.urls = data, by_url or {}, []

    def __call__(self, url, filename):
        self.urls.append(url)
        Path(filename).write_bytes(self.by_url.get(url, self.data))
        return filename, None


GTX_1050_TI = eng.Gpu("NVIDIA GeForce GTX 1050 Ti", (6, 1), (12, 8), 4096)
RTX_3060 = eng.Gpu("NVIDIA GeForce RTX 3060", (8, 6), (13, 0), 12288)


class EngineInstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "engine"
        self.tar = fake_tarball()
        for name, value in (("LLAMA_SHA256", hashlib.sha256(self.tar).hexdigest()),
                            ("FONT_FILE", Path(self.tmp.name) / "cache" / "fonts" / "font.ttf"),
                            ("FONT_SHA256", hashlib.sha256(self.tar).hexdigest())):
            patcher = mock.patch.object(eng, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.log = []

    def install(self, runner=None, fetch=None, gpu=None):
        runner = runner or FakeRunner(self.root)
        fetch = fetch or self.fetch()
        return eng.ensure_engine(self.log.append, root=self.root, runner=runner, fetch=fetch,
                                 detect=lambda: gpu), runner, fetch

    def fetch(self) -> FakeFetch:
        """The CPU llama.cpp, and the CUDA one in two archives (the program, the CUDA libraries)."""
        cuda = [fake_tarball(), fake_tarball("cudart-llama-b12681-bin-ubuntu-cuda-12.8-x64/libcudart.so.12")]
        urls = [url for url, _ in eng.LLAMA_CUDA]
        patcher = mock.patch.object(eng, "LLAMA_CUDA", tuple(
            (url, hashlib.sha256(data).hexdigest()) for url, data in zip(urls, cuda)))
        patcher.start()
        self.addCleanup(patcher.stop)
        return FakeFetch(self.tar, dict(zip(urls, cuda)))

    def test_find_engine_none_without_complete_marker(self):
        self.assertIsNone(eng.find_engine(self.root))

    def test_ensure_engine_installs_pinned_versions(self):
        engine, runner, fetch = self.install()
        commands = " ".join(" ".join(args) for args, _ in runner.calls)
        for pinned in ("marker-pdf==2.2.0", "surya-ocr==0.23.0", "torch==2.15.0",
                       "https://download.pytorch.org/whl/cpu", "--python 3.12", "uv==0.13.9", "latex2mathml==3.77.0"):
            self.assertIn(pinned, commands)
        self.assertTrue(fetch.urls[0].endswith("llama-b12681-bin-ubuntu-x64.tar.gz"))
        self.assertIsInstance(engine, eng.Engine)
        self.assertTrue((self.root / ".complete").exists())
        self.assertTrue(engine.llama_server.is_file())
        self.assertEqual(eng.find_engine(self.root), engine)

    def test_ensure_engine_rejects_bad_checksum(self):
        engine, _, _ = self.install(fetch=FakeFetch(b"not the archive"))
        self.assertIsNone(engine)
        self.assertTrue(any("checksum" in line for line in self.log))
        self.assertFalse((self.root / ".complete").exists())

    def test_ensure_engine_is_idempotent(self):
        self.install()
        runner, fetch = FakeRunner(self.root), FakeFetch(self.tar)
        engine, _, _ = self.install(runner, fetch)
        self.assertIsNotNone(engine)
        self.assertEqual([a for a, _ in runner.calls if "--version" not in a], [])
        self.assertEqual(fetch.urls, [])

    def test_installed_engine_gets_formulas(self):
        """An engine installed before formulas were converted gets the converter on its next run."""
        self.install()
        (self.root / ".step-mathml").unlink()
        runner = FakeRunner(self.root)
        engine, _, _ = self.install(runner)
        self.assertIsNotNone(engine)
        self.assertEqual([" ".join(a) for a, _ in runner.calls if "latex2mathml" in " ".join(a)].__len__(), 1)
        self.assertFalse(any("marker-pdf" in " ".join(a) for a, _ in runner.calls))
        self.assertTrue((self.root / ".step-mathml").exists())

    def test_formulas_failing_to_install_do_not_stop_the_engine(self):
        engine, _, _ = self.install(runner=FakeRunner(self.root, fail_on="latex2mathml"))
        self.assertIsNotNone(engine, "the books are still read; formulas stay as LaTeX")
        self.assertIn("LaTeX", "\n".join(self.log))
        self.assertFalse((self.root / ".step-mathml").exists(), "tried again next time")

    def test_latex_to_mathml(self):
        import json as _json
        seen = {}

        def runner(args, **kw):
            seen["formulas"] = _json.loads(kw["input"])
            return subprocess.CompletedProcess(args, 0, _json.dumps(["<math>a</math>", None]).encode(), b"")
        engine = eng.Engine(Path("/e/python"), Path("/e/marker"), Path("/e/llama"))
        out = eng.latex_to_mathml(engine, [("a", False), ("\\frac{", True)], runner=runner)
        self.assertEqual(out, ["<math>a</math>", None])
        self.assertEqual(seen["formulas"], [["a", False], ["\\frac{", True]])
        broken = lambda args, **kw: subprocess.CompletedProcess(args, 1, b"", b"No module named latex2mathml")
        self.assertEqual(eng.latex_to_mathml(engine, [("a", False)], runner=broken), [None])
        self.assertEqual(eng.latex_to_mathml(engine, [], runner=broken), [])

    def test_mathml_is_made_well_formed(self):
        """latex2mathml writes LaTeX's alignment mark as a bare <mi>&</mi>: a book of 594 pages
        failed its check at the end because of it."""
        import json as _json
        aligned = ('<math xmlns="http://www.w3.org/1998/Math/MathML" display="block"><mrow><mi>y</mi>'
                   '<mi>&</mi><mo>&#x0003D;</mo><mn>1</mn></mrow></math>')
        written = '<math xmlns="http://www.w3.org/1998/Math/MathML"><mi>a</mi><mi>&#x00026;</mi></math>'
        broken = '<math><mi>a & b</mi></math>'
        runner = lambda args, **kw: subprocess.CompletedProcess(
            args, 0, _json.dumps([aligned, written, broken]).encode(), b"")
        engine = eng.Engine(Path("/e/python"), Path("/e/marker"), Path("/e/llama"))
        out = eng.latex_to_mathml(engine, [("y &= 1", True), ("a \\&", False), ("?", False)], runner=runner)
        self.assertEqual(out[0], aligned.replace("<mi>&</mi>", ""))
        self.assertEqual(out[1], written, "a written & stays")
        self.assertIsNone(out[2], "not XML: the formula stays LaTeX text")

    def test_formulas_are_rewritten_for_the_converter(self):
        """latex2mathml put a bracketed matrix with an index into an <msub> of four parts (the
        numbers came out small, the brackets short) and failed on f''' (the formula stayed LaTeX)."""
        rewrite = eng._for_converter
        self.assertEqual(rewrite(r"\begin{pmatrix} 1 & 2 \end{pmatrix}_{2}"),
                         r"\left(\begin{matrix} 1 & 2 \end{matrix}\right)_{2}")
        self.assertEqual(rewrite(r"\begin{bmatrix} 1 \end{bmatrix}^T"),
                         r"\left[\begin{matrix} 1 \end{matrix}\right]^T")
        self.assertEqual(rewrite(r"\begin{Bmatrix}1\end{Bmatrix}"), r"\left\{\begin{matrix}1\end{matrix}\right\}")
        self.assertEqual(rewrite(r"\begin{vmatrix}1\end{vmatrix}"), r"\left|\begin{matrix}1\end{matrix}\right|")
        self.assertEqual(rewrite(r"\begin{Vmatrix}1\end{Vmatrix}"), r"\left\|\begin{matrix}1\end{matrix}\right\|")
        self.assertEqual(rewrite(r"\begin{pmatrix}\begin{bmatrix}1\end{bmatrix}\end{pmatrix}"),
                         r"\left(\begin{matrix}\left[\begin{matrix}1\end{matrix}\right]\end{matrix}\right)", "nested")
        self.assertEqual(rewrite("f'''(x) + g''''"), r"f^{\prime\prime\prime}(x) + g^{\prime\prime\prime\prime}")
        for same in ["f'(x) + f''(x)", r"\begin{matrix} 1 \end{matrix}", r"\begin{cases} 1 \end{cases}"]:
            self.assertEqual(rewrite(same), same, "the converter reads these right")

    def test_converter_gets_the_rewritten_formula(self):
        import json as _json
        seen = {}

        def runner(args, **kw):
            seen["formulas"] = _json.loads(kw["input"])
            return subprocess.CompletedProcess(args, 0, _json.dumps(["<math>a</math>"]).encode(), b"")
        engine = eng.Engine(Path("/e/python"), Path("/e/marker"), Path("/e/llama"))
        self.assertEqual(eng.latex_to_mathml(engine, [("f'''", True)], runner=runner), ["<math>a</math>"])
        self.assertEqual(seen["formulas"], [[r"f^{\prime\prime\prime}", True]])

    def test_failed_venv_suggests_package(self):
        engine, _, _ = self.install(runner=FakeRunner(self.root, fail_on="-m venv"))
        self.assertIsNone(engine)
        self.assertIn("python3-venv", "\n".join(self.log))

    def test_other_system_uses_quick_mode(self):
        runner = FakeRunner(self.root)
        with mock.patch("platform.system", return_value="Windows"):
            engine, _, _ = self.install(runner=runner)
        self.assertIsNone(engine)
        self.assertEqual(runner.calls, [], "nothing is installed")
        self.assertIn("Linux", "\n".join(self.log))

    def test_failed_step_resumes(self):
        engine, runner, _ = self.install(runner=FakeRunner(self.root, fail_on="marker-pdf=="))
        self.assertIsNone(engine)
        runner2 = FakeRunner(self.root)
        engine, _, _ = self.install(runner=runner2)
        self.assertIsNotNone(engine)
        joined = [" ".join(a) for a, _ in runner2.calls]
        self.assertFalse(any("-m venv" in c for c in joined), "bootstrap must not repeat")
        self.assertFalse(any("torch==" in c for c in joined), "torch must not repeat")
        self.assertTrue(any("marker-pdf==" in c for c in joined))

    # ---------------------------------------------------------------- the graphics card

    def test_no_card_installs_nothing_for_it(self):
        engine, runner, fetch = self.install()
        self.assertIsNone(engine.gpu)
        self.assertFalse(any("cuda" in url for url in fetch.urls))
        self.assertFalse(any("--list-devices" in a for a, _ in runner.calls))
        self.assertIn("runs on the processor: no NVIDIA graphics card", "\n".join(self.log))

    def test_gtx_1050_ti_reads_on_the_card(self):
        """llama.cpp for CUDA 12.8 runs on a Pascal card; PyTorch 2.15 (CUDA 13) does not."""
        engine, runner, fetch = self.install(gpu=GTX_1050_TI)
        self.assertEqual(engine.gpu, GTX_1050_TI.name)
        self.assertEqual(engine.llama_server.parent.parent, self.root / "llama-cuda")
        self.assertTrue((engine.llama_server.parent / "libcudart.so.12").is_file(),
                        "the CUDA libraries lie next to llama-server, where it looks for them")
        self.assertEqual(sum("cuda-12.8" in url for url in fetch.urls), 2)
        self.assertFalse(any("--reinstall-package" in a for a, _ in runner.calls), "PyTorch stays on the CPU")
        self.assertIn("graphics card: NVIDIA GeForce GTX 1050 Ti", "\n".join(self.log))
        runner2, fetch2 = FakeRunner(self.root), FakeFetch(self.tar)
        again, _, _ = self.install(runner2, fetch2, gpu=GTX_1050_TI)
        self.assertEqual(again, engine)
        self.assertEqual(([a for a, _ in runner2.calls if "--version" not in a], fetch2.urls), ([], []),
                         "installed once")

    def test_card_gone_reads_on_the_processor(self):
        """The same engine folder in a virtual machine (no card): the CPU llama.cpp."""
        self.install(gpu=GTX_1050_TI)
        engine, _, _ = self.install(gpu=None)
        self.assertIsNone(engine.gpu)
        self.assertEqual(engine.llama_server.parent.parent, self.root / "llama")

    def test_old_driver_asks_for_a_new_one(self):
        old = eng.Gpu(GTX_1050_TI.name, (6, 1), (12, 6), 4096)
        engine, _, fetch = self.install(gpu=old)
        self.assertIsNone(engine.gpu)
        self.assertFalse(any("cuda" in url for url in fetch.urls))
        self.assertIn("570", "\n".join(self.log))

    def test_card_llama_cannot_use_is_left_until_the_driver_changes(self):
        engine, _, _ = self.install(runner=FakeRunner(self.root, devices=b"no usable devices"), gpu=GTX_1050_TI)
        self.assertIsNone(engine.gpu, "books are read on the processor")
        self.assertFalse((self.root / "llama-cuda").exists())
        self.assertIn("does not see the card", "\n".join(self.log))
        self.assertIn("runs on the processor: NVIDIA GeForce GTX 1050 Ti could not be used", "\n".join(self.log))
        fetch = FakeFetch(self.tar)
        self.install(fetch=fetch, gpu=GTX_1050_TI)
        self.assertEqual(fetch.urls, [], "not tried again with the same driver")
        newer = eng.Gpu(GTX_1050_TI.name, (6, 1), (13, 0), 4096)
        engine, _, _ = self.install(gpu=newer)
        self.assertEqual(engine.gpu, newer.name, "tried again after a driver update")

    def test_rtx_gets_pytorch_for_the_card(self):
        engine, runner, _ = self.install(gpu=RTX_3060)
        self.assertEqual(engine.gpu, RTX_3060.name)
        cuda = [a for a, _ in runner.calls if "--reinstall-package" in a]
        self.assertEqual(len(cuda), 1)
        self.assertNotIn("--index-url", cuda[0], "PyTorch from PyPI is the CUDA build")
        self.assertEqual((self.root / ".step-torch-cuda").read_text(), "ok")

    def test_pytorch_that_cannot_use_the_card_goes_back_to_cpu(self):
        engine, runner, _ = self.install(runner=FakeRunner(self.root, fail_on="device='cuda'"), gpu=RTX_3060)
        self.assertEqual(engine.gpu, RTX_3060.name, "llama.cpp still reads on the card")
        back = [a for a, _ in runner.calls if "--reinstall-package" in a][-1]
        self.assertIn(eng.TORCH_INDEX, back)
        self.assertEqual((self.root / ".step-torch-cuda").read_text(), "failed driver 13.0")

    def test_font_is_downloaded_beforehand(self):
        """Marker gives the font server 15 s; in WSL2 that failed every page."""
        _, _, fetch = self.install()
        self.assertIn(eng.FONT_URL, fetch.urls)
        self.assertTrue(eng.FONT_FILE.is_file())
        fetch2 = FakeFetch(self.tar)
        self.install(fetch=fetch2)
        self.assertNotIn(eng.FONT_URL, fetch2.urls, "once")

    def test_font_that_cannot_be_downloaded_does_not_stop_the_engine(self):
        def fetch(url, filename):
            if url == eng.FONT_URL:
                raise OSError("Read timed out")
            return self.fetch()(url, filename)
        engine, _, _ = self.install(fetch=fetch)
        self.assertIsNotNone(engine)
        self.assertIn("Marker will try itself", "\n".join(self.log))
        self.assertFalse(eng.FONT_FILE.exists())

    def test_missing_library_stops_recognition_with_a_hint(self):
        """A fresh WSL2 Ubuntu has no libgomp1: llama.cpp can't start, so Marker would fail on every page."""
        engine, _, _ = self.install(runner=FakeRunner(self.root, missing=("/llama/", "libgomp.so.1")))
        self.assertIsNone(engine, "quick mode instead of failing on every page")
        self.assertIn("sudo apt install libgomp1", "\n".join(self.log))
        engine, _, _ = self.install()
        self.assertIsNotNone(engine, "works once the package is installed")

    def test_missing_library_for_the_card_is_not_the_drivers_fault(self):
        runner = FakeRunner(self.root, missing=("/llama-cuda/", "libgomp.so.1"))
        engine, _, fetch = self.install(runner=runner, gpu=GTX_1050_TI)
        self.assertIsNone(engine.gpu)
        log = "\n".join(self.log)
        self.assertIn("sudo apt install libgomp1", log)
        self.assertNotIn("driver update", log)
        self.assertFalse((self.root / ".step-llama-cuda").exists(), "tried again next time")
        fetch2 = FakeFetch(self.tar)
        engine, _, _ = self.install(fetch=fetch2, gpu=GTX_1050_TI)
        self.assertEqual(engine.gpu, GTX_1050_TI.name)
        self.assertEqual(fetch2.urls, [], "not downloaded again, only checked")


class DetectGpuTest(unittest.TestCase):
    HEADER = "| NVIDIA-SMI 560.35.02   Driver Version: 560.94   CUDA Version: 12.6 |\n"

    def runner(self, table, header=HEADER, code=0):
        def run(args, **kw):
            if args[0] != "nvidia-smi":
                raise AssertionError(args)
            return subprocess.CompletedProcess(args, code, table if len(args) > 1 else header, "")
        return run

    def test_gtx_1050_ti_in_wsl(self):
        gpu = eng.detect_gpu(self.runner("NVIDIA GeForce GTX 1050 Ti, 6.1, 4096\n"))
        self.assertEqual(gpu, eng.Gpu("NVIDIA GeForce GTX 1050 Ti", (6, 1), (12, 6), 4096))

    def test_no_nvidia_smi(self):
        def missing(args, **kw):
            raise FileNotFoundError(args[0])
        self.assertIsNone(eng.detect_gpu(missing))

    def test_driver_not_loaded(self):
        self.assertIsNone(eng.detect_gpu(self.runner("", code=9)))

    def test_unexpected_answer(self):
        self.assertIsNone(eng.detect_gpu(self.runner("[N/A]\n")))


FIXTURES = Path(__file__).resolve().parent / "fixtures"


class StopServerTest(unittest.TestCase):
    def test_only_servers_nobody_uses_are_stopped(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        server = tmp / "llama-server"
        shutil.copy(os.path.realpath(sys.executable), server)      # a real program under that name
        nap = ["-c", "import time; time.sleep(60)"]
        # a server another book's Marker is talking to: its parent is a running marker_single
        busy_parent = subprocess.Popen([sys.executable, "-c",
                                        "import subprocess,sys,time; p=subprocess.Popen([sys.argv[1],'-c','import time; time.sleep(60)']); "
                                        "print(p.pid, flush=True); time.sleep(60)", str(server), "marker_single"],
                                       stdout=subprocess.PIPE, text=True)
        self.addCleanup(busy_parent.kill)
        busy = int(busy_parent.stdout.readline())
        self.addCleanup(lambda: os.kill(busy, 9) if Path(f"/proc/{busy}").exists() else None)
        # a server left behind by a Marker that has finished
        left = subprocess.Popen([str(server), *nap])
        self.addCleanup(left.kill)
        eng.stop_llama_server(eng.Engine(tmp / "py", tmp / "marker", server))
        left.wait(timeout=10)
        self.assertIsNotNone(left.returncode, "a server nobody uses is stopped")
        state = Path(f"/proc/{busy}/stat").read_text().rsplit(")", 1)[1].split()[0]
        self.assertNotEqual(state, "Z", "a server a running Marker uses stays")
        os.kill(busy, 9)


class MarkerRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.engine = eng.Engine(self.dir / "py", self.dir / "marker_single", self.dir / "llama-server")
        self.pdf = self.dir / "Книга \"тест\" 1.pdf"
        self.pdf.write_bytes(b"%PDF-1.4")

    def fake_marker(self, code=0):
        calls = []

        def runner(args, **kw):
            args = [str(a) for a in args]
            calls.append((args, kw.get("env")))
            self.read = Path(args[1]).read_bytes()
            if code == 0:
                stem = Path(args[1]).stem                    # Marker names its output after the PDF
                out = Path(args[args.index("--output_dir") + 1]) / stem
                out.mkdir(parents=True, exist_ok=True)
                (out / (stem + ".html")).write_text((FIXTURES / "paginated.html").read_text(encoding="utf-8"))
                (out / "_page_5_Figure_1.jpeg").write_bytes(b"\xff\xd8jpeg")
            return subprocess.CompletedProcess(args, code, b"", b"boom")
        return runner, calls

    def test_split_pages(self):
        pages = eng.split_pages((FIXTURES / "paginated.html").read_text(encoding="utf-8"))
        self.assertEqual(set(pages), {4, 5})
        self.assertIn("Крепкие ветки", pages[4])
        self.assertIn("Вложенный блок", pages[4])
        self.assertNotIn("пятой", pages[4])
        self.assertIn("<b>жирным</b>", pages[5])
        self.assertNotIn("Крепкие", pages[5])

    def test_llama_threads_half_of_the_processor(self):
        with mock.patch.object(eng.os, "cpu_count", return_value=16):
            self.assertEqual(eng.llama_threads(), 8)
        with mock.patch.object(eng.os, "cpu_count", return_value=None):
            self.assertEqual(eng.llama_threads(), 1)

    def test_run_marker_command(self):
        runner, calls = self.fake_marker()
        pages = eng.run_marker(self.engine, self.pdf, "accurate", [3, 4], self.dir / "work", runner=runner)
        args, env = calls[0]
        for flag in ("--mode", "accurate", "--force_ocr", "--strip_existing_ocr", "--paginate_output",
                     "--page_range", "3,4"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--output_format") + 1], "html")
        self.assertEqual(env["LLAMA_CPP_BINARY"], str(self.engine.llama_server))
        self.assertEqual(env["SURYA_INFERENCE_BACKEND"], "llamacpp", "not vLLM in Docker on an NVIDIA card")
        self.assertEqual(env["SURYA_STOP_STRINGS"], "<|im_end|>", "a loop stops at the model's end mark")
        self.assertEqual(env["SURYA_INFERENCE_KEEP_ALIVE"], "true", "the model is loaded once for the book")
        self.assertEqual(env["LLAMA_CPP_EXTRA_ARGS"], f"-t {eng.llama_threads()}")
        self.assertEqual(env["SURYA_INFERENCE_TIMEOUT_SECONDS"], str(eng.TIMEOUT_REQUEST),
                         "a busy processor must not cut a page off and have it read again hotter")
        self.assertEqual(set(pages), {4, 5})
        img = re.search(r'src="([^"]+)"', pages[5]).group(1)
        self.assertTrue(Path(img).is_file(), img)
        self.assertEqual(Path(img).parent, self.dir / "work" / "images")
        self.assertTrue(Path(img).name.startswith("accurate-"), "fast and accurate pictures must not mix")

    def test_marker_gets_short_paths(self):
        """Marker writes <out>/<pdf name>/<pdf name>.html: with a long book name on a Windows shared
        folder (260 characters for a path) every page failed with "File name too long"."""
        self.pdf = self.dir / ("Очень длинное имя книги " * 4 + ".pdf")
        self.pdf.write_bytes(b"%PDF-1.4")
        runner, calls = self.fake_marker()
        pages = eng.run_marker(self.engine, self.pdf, "fast", [4], self.dir / "work", runner=runner)
        self.assertEqual(set(pages), {4, 5})
        args, _ = calls[0]
        given = Path(args[1])
        self.assertLess(len(given.name), 20)
        self.assertEqual(self.read, b"%PDF-1.4", "Marker reads the same PDF")
        out = Path(args[args.index("--output_dir") + 1])
        self.assertNotIn(str(self.dir / "work"), str(out), "Marker's scratch is off the shared folder")
        self.assertLess(len(str(out / given.stem / given.stem)) + 5, 200)
        self.assertFalse(out.exists(), "Marker's scratch is removed")
        self.assertTrue(self.pdf.exists())

    def test_run_marker_timeout(self):
        def runner(args, **kw):
            self.assertGreater(kw.get("timeout") or 0, 0)
            raise subprocess.TimeoutExpired(args, kw["timeout"])
        with self.assertRaises(eng.MarkerError):
            eng.run_marker(self.engine, self.pdf, "accurate", [0], self.dir / "work", runner=runner)

    def test_marker_outlasts_one_request(self):
        """A run Marker is stopped in before Surya's request ends loses its pages for nothing."""
        for n in (1, 8):
            self.assertGreater(eng.marker_timeout(n), eng.TIMEOUT_REQUEST + eng.TIMEOUT_START)
        self.assertGreaterEqual(eng.TIMEOUT_REQUEST, 1800, "Surya's 600 s was reached on a busy machine")

    def test_run_marker_error(self):
        runner, _ = self.fake_marker(code=1)
        with self.assertRaises(eng.MarkerError):
            eng.run_marker(self.engine, self.pdf, "fast", [0], self.dir / "work", runner=runner)


if __name__ == "__main__":
    unittest.main()
