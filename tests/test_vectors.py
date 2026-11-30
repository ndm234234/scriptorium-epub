"""Tests for putting back the vector arrows the model read as bars or tildes."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pdf2epub_parts import vectors as v  # noqa: E402
from pdf2epub_parts.engine import split_pages  # noqa: E402

PAGE = ('<div class="page" data-block-id="/page/4/Page/9" data-page-id="4">'
        '<p data-block-id="/page/4/Text/1">Вектор <math>\\bar{\\omega}</math> и <math>L(\\tilde{\\omega}, \\vec{x})</math>.</p>'
        '<ul data-block-id="/page/4/ListGroup/2"><li data-block-id="/page/4/ListItem/3">'
        'Среднее <math>\\overline{xy}</math> и <math>\\bar x</math></li></ul>'
        '<p data-block-id="/page/4/Text/4">Без формул.</p></div>')
BLOCKS = [{"page_id": 4, "polygon": {"bbox": [0, 0, 400, 600]},
           "children": [{"block_id": 1, "polygon": {"bbox": [10, 20, 390, 60]}},
                        {"block_id": 2, "polygon": {"bbox": [10, 70, 390, 120]}},
                        {"block_id": 3, "polygon": {"bbox": [12, 72, 388, 118]}},
                        {"block_id": 4, "polygon": {"bbox": [10, 130, 390, 150]}}]}]


class AccentsTest(unittest.TestCase):
    def test_accents_belong_to_the_innermost_block(self):
        found = v.accents(PAGE)
        self.assertEqual(sorted(found), ["/page/4/ListItem/3", "/page/4/Text/1"])
        self.assertEqual([(a.name, a.single) for a in found["/page/4/Text/1"]], [("bar", True), ("tilde", True), ("vec", True)])
        # \overline{xy} is over two letters: it counts (the scan has its mark) but is not changed
        self.assertEqual([(a.name, a.single) for a in found["/page/4/ListItem/3"]], [("overline", False), ("bar", True)])

    def test_symbol_and_script(self):
        found = v.accents('<p data-block-id="/page/1/Text/2"><math>\\min_{\\bar{\\omega}} L(\\bar \\omega) + x^\\tilde y</math></p>')
        self.assertEqual([(a.symbol, a.script) for a in found["/page/1/Text/2"]],
                         [("\\omega", True), ("\\omega", False), ("y", True)])

    def test_in_script(self):
        self.assertTrue(v.in_script("\\min_{x + "))
        self.assertTrue(v.in_script("a^"))
        self.assertFalse(v.in_script("\\min_{x} L("))
        self.assertFalse(v.in_script("\\frac{a}{"))

    def test_page_as_the_owner_needs_no_job(self):
        page = '<div data-block-id="/page/4/Page/9"><math>\\bar x</math></div>'
        where, sizes = v.boxes(BLOCKS)
        where[(4, 9)] = [0, 0, 400, 600]
        self.assertEqual(v.job_for(v.accents(page), where, sizes, Path("b.pdf"))["pages"], {})

    def test_only_inside_formulas(self):
        self.assertEqual(v.accents('<p data-block-id="/page/1/Text/1">команда \\bar в тексте</p>'), {})

    def test_job_only_for_what_can_change(self):
        where, sizes = v.boxes(BLOCKS)
        job = v.job_for(v.accents(PAGE), where, sizes, Path("book.pdf"))
        self.assertEqual(job["pages"]["4"]["size"], [400, 600])
        self.assertEqual([b["id"] for b in job["pages"]["4"]["blocks"]], ["/page/4/Text/1", "/page/4/ListItem/3"])
        self.assertEqual(job["pages"]["4"]["blocks"][0]["bbox"], [10, 20, 390, 60])

    def test_only_vec_blocks_need_no_job(self):
        page = '<p data-block-id="/page/4/Text/1"><math>\\vec{x}</math></p>'
        where, sizes = v.boxes(BLOCKS)
        self.assertEqual(v.job_for(v.accents(page), where, sizes, Path("b.pdf"))["pages"], {})


class ApplyTest(unittest.TestCase):
    def test_arrows_put_back(self):
        found = v.accents(PAGE)
        seen = {"/page/4/Text/1": ["arrow", "arrow", "arrow"], "/page/4/ListItem/3": ["bar", "arrow"]}
        out, made = v.apply(PAGE, found, seen)
        self.assertIn("\\vec{\\omega}</math> и <math>L(\\vec{\\omega}, \\vec{x})", out)
        self.assertIn("\\overline{xy}", out)          # over two letters: left alone
        self.assertIn("\\vec x", out)
        self.assertEqual(made, {"/page/4/Text/1": 2, "/page/4/ListItem/3": 1})

    def test_counts_differ_nothing_changes(self):
        out, made = v.apply(PAGE, v.accents(PAGE), {"/page/4/Text/1": ["arrow", "arrow"]})
        self.assertEqual(out, PAGE)
        self.assertEqual(made, {})

    def test_a_bar_on_the_scan_stays_a_bar(self):
        out, made = v.apply(PAGE, v.accents(PAGE), {"/page/4/Text/1": ["bar", "tilde", "arrow"]})
        self.assertEqual(out, PAGE)
        self.assertEqual(made, {})


class ScriptTest(unittest.TestCase):
    BLOCK = '<p data-block-id="/page/1/Text/2"><math>\\min_{\\bar{\\omega}} L(\\bar{\\omega}, \\bar{b})</math></p>'

    def test_script_follows_the_same_symbol(self):
        out, made = v.apply(self.BLOCK, v.accents(self.BLOCK), {"/page/1/Text/2": ["arrow", "bar"]})
        self.assertIn("\\min_{\\vec{\\omega}} L(\\vec{\\omega}, \\bar{b})", out)
        self.assertEqual(made, {"/page/1/Text/2": 2})

    def test_script_alone_stays(self):
        block = '<p data-block-id="/page/1/Text/2"><math>\\min_{\\bar{\\omega}} L(\\bar{x})</math></p>'
        out, made = v.apply(block, v.accents(block), {"/page/1/Text/2": ["arrow"]})
        self.assertIn("\\min_{\\bar{\\omega}} L(\\vec{x})", out)
        self.assertEqual(made, {"/page/1/Text/2": 1})

    def test_symbol_seen_as_bar_somewhere_stays(self):
        block = '<p data-block-id="/page/1/Text/2"><math>\\min_{\\bar{\\omega}} \\bar{\\omega} \\bar{\\omega}</math></p>'
        out, made = v.apply(block, v.accents(block), {"/page/1/Text/2": ["arrow", "bar"]})
        self.assertIn("\\min_{\\bar{\\omega}} \\vec{\\omega} \\bar{\\omega}", out)

    def test_other_counts_nothing_changes(self):
        out, made = v.apply(self.BLOCK, v.accents(self.BLOCK), {"/page/1/Text/2": ["arrow"]})
        self.assertEqual((out, made), (self.BLOCK, {}))


class FixTest(unittest.TestCase):
    def run_fix(self, runner):
        with TemporaryDirectory() as tmp:
            blocks = Path(tmp) / "blocks.json"
            blocks.write_text(json.dumps(BLOCKS))
            return v.fix(PAGE, blocks, Path("book.pdf"), Path("python"), runner=runner)

    def test_fixed_and_ids_taken_out(self):
        calls = []

        def runner(args, **kw):
            calls.append(args)
            job = json.loads(Path(args[2]).read_text())
            self.assertEqual(sorted(job["pages"]), ["4"])
            out = {"/page/4/Text/1": ["arrow", "arrow", "arrow"], "/page/4/ListItem/3": ["bar", "bar"]}
            return subprocess.CompletedProcess(args, 0, json.dumps(out).encode(), b"")

        html_text, changed, problem = self.run_fix(runner)
        self.assertIsNone(problem)
        self.assertEqual(changed, {4: 2})
        self.assertNotIn("data-block-id", html_text)
        self.assertIn("\\vec{\\omega}", html_text)
        self.assertEqual(calls[0][1], str(v.MARKS_SCRIPT))
        self.assertEqual(split_pages(html_text)[4].count("\\vec"), 3)

    def test_failure_leaves_the_page_as_it_was(self):
        def runner(args, **kw):
            return subprocess.CompletedProcess(args, 1, b"", b"Traceback ...\nModuleNotFoundError: numpy")

        html_text, changed, problem = self.run_fix(runner)
        self.assertEqual(html_text, v.strip_ids(PAGE))
        self.assertEqual(changed, {})
        self.assertIn("numpy", problem)

    def test_no_blocks_file(self):
        html_text, changed, problem = v.fix(PAGE, Path("/nonexistent/blocks.json"), Path("b.pdf"), Path("python"))
        self.assertEqual((html_text, changed), (v.strip_ids(PAGE), {}))
        self.assertTrue(problem)

    def test_note_rides_along(self):
        page = v.note("<p>x</p>", 3)
        self.assertEqual(v.noted(page), 3)
        self.assertEqual(v.note("<p>x</p>", 0), "<p>x</p>")
        self.assertEqual(v.failure("<p>x</p>" + v.FAILED.format("no numpy")), "no numpy")


class SplitPagesTest(unittest.TestCase):
    def test_page_div_with_a_block_id(self):
        pages = split_pages('<div class="page" data-block-id="/page/2/Page/5" data-page-id="2"><p>a</p></div>'
                            "<div class='page' data-page-id='3'><p>b</p></div>")
        self.assertEqual(pages, {2: "<p>a</p>", 3: "<p>b</p>"})


try:
    import numpy as np
    from PIL import Image, ImageDraw
    from pdf2epub_parts import vector_marks as vm
except ImportError:          # the engine's Python has them; this one may not
    vm = None


@unittest.skipIf(vm is None, "numpy and Pillow are needed")
class MarksTest(unittest.TestCase):
    """Marks drawn at about the size of a 150 dpi scan shown at 300 dpi."""

    def draw(self, *marks):
        im = Image.new("L", (90 * len(marks) + 20, 90), 255)
        d = ImageDraw.Draw(im)
        for i, what in enumerate(marks):
            x = 20 + 90 * i
            if what != "equals":
                d.ellipse((x, 40, x + 22, 70), fill=0)                   # the letter
            if what == "arrow":
                d.rectangle((x, 30, x + 20, 32), fill=0)
                d.polygon([(x + 14, 26), (x + 22, 31), (x + 14, 36)], fill=0)
            elif what == "bar":
                d.rectangle((x, 30, x + 20, 32), fill=0)
            elif what == "tilde":
                d.line([(x, 34), (x + 5, 29), (x + 10, 31), (x + 15, 34), (x + 20, 29)], fill=0, width=2)
            elif what == "equals":                                       # between symbols, not over one
                d.rectangle((x, 48, x + 20, 50), fill=0)
                d.rectangle((x, 56, x + 20, 58), fill=0)
            elif what == "breve":
                d.arc((x + 2, 20, x + 18, 34), 20, 160, fill=0, width=2)
        return np.asarray(im)

    def test_kinds_in_reading_order(self):
        gray = self.draw("arrow", "bar", "arrow", "tilde")
        self.assertEqual(vm.marks(gray, (0, 0, gray.shape[1], gray.shape[0])), ["arrow", "bar", "arrow", "tilde"])

    def test_not_marks(self):
        gray = self.draw("equals", "breve", "none")
        self.assertEqual(vm.marks(gray, (0, 0, gray.shape[1], gray.shape[0])), [])

    def test_only_inside_the_box(self):
        gray = self.draw("arrow", "bar")
        self.assertEqual(vm.marks(gray, (0, 0, 100, gray.shape[0])), ["arrow"])


if __name__ == "__main__":
    unittest.main()
