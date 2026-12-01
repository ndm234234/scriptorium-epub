"""Tests for making whole again a figure Marker cut into a picture and formulas beside it."""

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pdf2epub_parts import figures as f  # noqa: E402

# a picture on the right; on its left a column of formulas and a box of equations level with it;
# above it a formula that only touches its top; below it the caption and a paragraph
PAGE = ('<div class="page" data-block-id="/page/7/Page/20" data-page-id="7">'
        '<p block-type="Equation" data-block-id="/page/7/Equation/1"><math display="block">\\max \\min y</math></p>'
        '<p block-type="Text" data-block-id="/page/7/Text/2"><b>Сведение задачи о саде:</b></p>'
        '<p data-block-id="/page/7/Diagram/3"><img src="{img}"/></p>'
        '<p data-block-id="/page/7/Text/4"><math>\\max z</math><br/><math>z \\leq y_1</math><br/>'
        '<math>z</math> произвольное</p>'
        '<p block-type="Equation" data-block-id="/page/7/Equation/5"><math display="block">p_5 = 0</math></p>'
        '<p data-block-id="/page/7/Caption/6"><b>Рис. 3.2.</b> Двойник задачи садовника</p>'
        '<p data-block-id="/page/7/Text/7">Решив задачу, садовник знает, сколько яблонь посадить.</p></div>')
BOXES = {1: [100, 328, 222, 367], 2: [103, 373, 263, 389], 3: [253, 366, 374, 513],
         4: [103, 398, 162, 524], 5: [165, 442, 237, 499], 6: [130, 532, 341, 556], 7: [37, 569, 437, 611]}


def blocks_json(boxes=BOXES) -> list:
    return [{"page_id": 7, "polygon": {"bbox": [0, 0, 478, 636]},
             "children": [{"block_id": k, "polygon": {"bbox": b}} for k, b in boxes.items()]}]


def where(boxes=BOXES) -> dict:
    return {(7, k): b for k, b in boxes.items()}


class PlanTest(unittest.TestCase):
    def test_blocks_level_with_the_picture_go_into_it(self):
        found = f.plan(PAGE.format(img="d.jpeg"), where())
        self.assertEqual(len(found), 1)
        pid, beside, box = found[0]
        self.assertEqual(pid, "/page/7/Diagram/3")
        self.assertEqual(sorted(beside), ["/page/7/Equation/5", "/page/7/Text/2", "/page/7/Text/4"])
        # the margin around it, but its top stays off the formula above (it ends at 367)
        self.assertEqual(box, [103 - f.MARGIN, 368, 374 + f.MARGIN, 524 + f.MARGIN])

    def test_a_paragraph_around_a_picture_stays_text(self):
        long = "Садовник обходит сад каждое утро и смотрит, не появились ли на яблонях новые листья и цветы."
        page = PAGE.format(img="d.jpeg").replace("<b>Сведение задачи о саде:</b>", long)
        found = f.plan(page, where())
        self.assertNotIn("/page/7/Text/2", found[0][1])

    def test_a_picture_with_nothing_beside_it(self):
        boxes = {**BOXES, 2: [103, 300, 263, 320], 4: [103, 530, 162, 560], 5: [165, 600, 237, 620]}
        self.assertEqual(f.plan(PAGE.format(img="d.jpeg"), where(boxes)), [])

    def test_elements_outermost(self):
        group = '<ul data-block-id="/page/1/ListGroup/1"><li data-block-id="/page/1/ListItem/2">a</li></ul>'
        picture = '<p data-block-id="/page/1/Picture/3"><img src="x.jpeg"/></p>'
        spans = f.elements(group + picture)
        self.assertEqual(spans["/page/1/ListGroup/1"], (0, len(group)))
        self.assertIn("/page/1/ListItem/2", spans)
        self.assertEqual(spans["/page/1/Picture/3"], (len(group), len(group + picture)))


class FixTest(unittest.TestCase):
    def run_fix(self, ok=True):
        with TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            img = tmp / "d.jpeg"
            img.write_bytes(b"marker's half")
            blocks = tmp / "blocks.json"
            blocks.write_text(json.dumps(blocks_json()), encoding="utf-8")
            calls = []

            def runner(args, **kw):
                calls.append(args)
                if ok:
                    Path(args[-1] + ".jpg").write_bytes(b"the whole figure")
                return type("R", (), {"returncode": 0 if ok else 1})()

            out, problem = f.fix(PAGE.format(img=img), blocks, tmp / "book.pdf", runner=runner)
            return out, problem, img.read_bytes(), calls

    def test_figure_cut_again_and_pieces_leave_the_text(self):
        out, problem, picture, calls = self.run_fix()
        self.assertIsNone(problem)
        self.assertEqual(picture, b"the whole figure")
        args = calls[0]
        self.assertEqual(args[args.index("-f") + 1], "8")             # page 7 counted from 0
        z = f.DPI / 72
        self.assertEqual(int(args[args.index("-x") + 1]), int((103 - f.MARGIN) * z))
        self.assertNotIn("произвольное", out)
        self.assertNotIn("p_5 = 0", out)
        self.assertNotIn("Сведение задачи", out)
        self.assertIn("\\max \\min y", out)
        self.assertIn("Рис. 3.2.", out)
        self.assertIn("Решив задачу", out)
        self.assertIn('data-block-id="/page/7/Diagram/3"', out)

    def test_a_failed_cut_leaves_the_figure_as_it_was(self):
        out, problem, picture, _ = self.run_fix(ok=False)
        self.assertEqual(picture, b"marker's half")
        self.assertIn("произвольное", out)
        self.assertIn("p_5 = 0", out)

    def test_no_blocks_file(self):
        page = PAGE.format(img="d.jpeg")
        out, problem = f.fix(page, Path("/nonexistent/blocks.json"), Path("book.pdf"))
        self.assertEqual(out, page)
        self.assertIsNotNone(problem)


if __name__ == "__main__":
    unittest.main()
