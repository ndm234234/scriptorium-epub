"""Tests for keeping the lines to write on (a page for notes, room for an answer)."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pdf2epub import Block, Page, build_blocks  # noqa: E402
from pdf2epub_parts import ruled  # noqa: E402
from test_epub import write  # noqa: E402

W, H = 400, 600


def page(*marks):
    """Pixel rows (1 = ink) of a page with the given marks drawn on it."""
    px = [bytearray(W) for _ in range(H)]
    for kind, y, *rest in marks:
        if kind == "line":                         # a thin line, maybe faint (with gaps)
            x0, x1, gaps = rest[0] if rest else (40, 360, False)
            for x in range(x0, x1):
                if not (gaps and x % 37 < 3):
                    px[y][x] = 1
        elif kind == "text":                       # a line of letters: 10 px high, gaps between words
            for yy in range(y, y + 10):
                for x in range(40, 360):
                    if x % 30 < 24:
                        px[yy][x] = 1
        elif kind == "frame":                      # the sides of a table
            for yy in range(y, rest[0]):
                px[yy][40] = px[yy][359] = 1
    return [bytes(r) for r in px]


class GroupsTest(unittest.TestCase):
    def test_page_for_notes(self):
        rows = page(*[("line", 40 + 30 * i) for i in range(15)])
        self.assertEqual(ruled.groups(rows, W), [(40, 460, 15)])

    def test_faint_scanned_lines(self):
        rows = page(*[("line", 40 + 30 * i + i % 2, (40, 360, True)) for i in range(6)])
        self.assertEqual([g[2] for g in ruled.groups(rows, W)], [6])

    def test_room_for_an_answer_under_text(self):
        rows = page(("text", 20), ("text", 40), *[("line", 80 + 30 * i) for i in range(4)], ("text", 220))
        self.assertEqual(ruled.groups(rows, W), [(80, 170, 4)])

    def test_two_lines_are_not_enough(self):
        self.assertEqual(ruled.groups(page(("line", 100), ("line", 130)), W), [])

    def test_table_is_not_lines(self):
        rows = page(*[("line", 40 + 30 * i) for i in range(5)], ("frame", 40, 160))
        self.assertEqual(ruled.groups(rows, W), [])

    def test_text_between_is_not_lines(self):
        rows = page(*[m for i in range(4) for m in (("line", 40 + 30 * i), ("text", 50 + 30 * i))][:-1])
        self.assertEqual(ruled.groups(rows, W), [])

    def test_uneven_steps_or_lengths(self):
        self.assertEqual(ruled.groups(page(("line", 40), ("line", 70), ("line", 140)), W), [])
        rows = page(("line", 40), ("line", 70, (40, 200, False)), ("line", 100))
        self.assertEqual(ruled.groups(rows, W), [])


def line(top, bottom):
    return SimpleNamespace(top=top, bottom=bottom)


class PlaceTest(unittest.TestCase):
    blocks = [Block("h", "Для заметок", "Для заметок", 2), Block("p", "Ответ:", "Ответ:")]

    def test_after_the_text_above(self):
        out = ruled.place(self.blocks, [(100, 300, 8)], {0: [line(40, 60)], 1: [line(400, 410)]}, 600, 5)
        self.assertEqual([b.kind for b in out], ["h", "lines", "p"])
        self.assertEqual((out[1].level, out[1].page), (8, 5))

    def test_before_all_text_and_two_groups(self):
        out = ruled.place(self.blocks, [(300, 350, 3), (10, 30, 2)], {0: [line(40, 60)], 1: [line(200, 210)]}, 600, 5)
        self.assertEqual([(b.kind, b.level) for b in out], [("lines", 2), ("h", 2), ("p", 0), ("lines", 3)])

    def test_no_text_layer(self):
        self.assertEqual([b.kind for b in ruled.place(self.blocks, [(400, 500, 4)], {}, 600, 5)], ["h", "p", "lines"])
        self.assertEqual([b.kind for b in ruled.place(self.blocks, [(40, 100, 4)], {}, 600, 5)], ["lines", "h", "p"])


class QuickTest(unittest.TestCase):
    def test_lines_in_quick_mode(self):
        pages = [Page(1, 400, 600, ruled=[(100, 400, 12)])]
        blocks = build_blocks(pages, 10.0, None, [])
        self.assertEqual([(b.kind, b.level) for b in blocks], [("page", 1), ("lines", 12)])


class EpubTest(unittest.TestCase):
    def test_lines_in_the_book(self):
        pages, _ = write([Block("h", "Для заметок", "Для заметок", 1, page=1), Block("lines", level=3, page=1)])
        self.assertIn('<div class="lines"><p>&#160;</p><p>&#160;</p><p>&#160;</p></div>', pages)

    def test_a_part_of_only_lines_stays(self):
        pages, _ = write([Block("page", level=1, page=1), Block("lines", level=2, page=1)])
        self.assertIn('<div class="lines">', pages)


if __name__ == "__main__":
    unittest.main()
