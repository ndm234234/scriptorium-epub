"""Tests for the index at the end of a book: columns, depths, lines that go on, the scan's words."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pdf2epub  # noqa: E402
from pdf2epub import Block, Page, Piece, group_lines  # noqa: E402
from pdf2epub_parts.index import build_index, find_index  # noqa: E402
from test_epub import write  # noqa: E402

BODY = 10.0
LEFT, RIGHT = 40.0, 253.0          # the columns
STEP = 11.0                         # one printed line


def page(number: int, rows: list[tuple[float, float, str, float]]) -> Page:
    """rows: (top, left, text, size); a mark and its words may be two pieces, as the layer has them."""
    pieces = []
    for top, left, text, size in rows:
        width = 0.5 * size * len(text)
        pieces.append(Piece(top, left, width, size * 1.1, size, [(text, False, False)]))
    p = Page(number, 477.0, 636.0)
    p.lines = group_lines(pieces, number)
    return p


def column(left: float, top: float, lines: list[str]) -> list[tuple]:
    """Lines of a column: leading spaces are its indent (in points, 1 space = 1 point); "#X" a letter."""
    out, y = [], top
    for line in lines:
        if line.startswith("#"):
            out.append((y + 4, left + 8, line[1:], 19.0))       # a letter takes three lines
            y += 3 * STEP
            continue
        indent = len(line) - len(line.lstrip(" "))
        out.append((y, left + indent, line.strip(), BODY))
        y += STEP
    return out


def prose(number: int) -> Page:
    return page(number, [(40 + i * 13, LEFT, f"Plain sentence number {i} about the voyage of the lantern", 11.0)
                         for i in range(30)])


LEFT_COLUMN = [
    "#A",
    "Abacus engine 12, 40",
    "           ◊ brass 41",
    "           ◊ wooden 43, 50,",
    "                      51",
    "Amber lattice 7",
    "#B, C",
    "Beacon theory. See",
    "         Lantern rule",
    "Bellows 3, 9",
    "           ◊ chamber 9",
    "                      – inner 10",
    "                      – outer 11",
    "Clockwork:",
    "           ◊ gears 20",
    "           ◊ springs 21–24",
]
RIGHT_COLUMN = [
    "Compass 30",
    "           ◊ needle 31",
    "           ◊ rose 32",
    "Copper wire 5, 15, 25, 35, 45, 55, 65,",
    "         75, 85",
    "#D",
    "Delta map 60",
    "           ◊ coast 61",
    "                                 ledge 62",
    "Drum valve 70",
    "           ◊ upper 71",
    "           ◊ lower 72",
    "Dune index 80",
    "Dust sieve 90",
    "           ◊ fine 91",
    "           ◊ coarse 92",
]
NEXT_LEFT = [
    "           ◊ silk 93",
    "#E",
    "Echo chamber 100",
    "Ember 101, 102",
    "           ◊ glow 103",
    "Engine room 110",
    "           ◊ boiler 111",
    "           ◊ piston 112",
    "Etching 120",
    "Eyepiece 130",
    "           ◊ brass 131",
    "           ◊ glass 132",
]


def book(scanned_words: bool = False) -> list[Page]:
    pages = [prose(n) for n in range(1, 9)]
    pages.append(page(9, [(40 + i * 13, LEFT, f"Last words of the story, line {i}", 11.0) for i in range(3)]))
    index_first = [(70.0, 180.0, "Index", 27.0)] + column(LEFT, 115, LEFT_COLUMN) + column(RIGHT, 115, RIGHT_COLUMN)
    pages.append(page(10, index_first))
    pages.append(page(11, column(LEFT, 40, NEXT_LEFT) + column(RIGHT, 40, [
        "Fable 140", "           ◊ moral 141", "Flint 150", "Fog horn 160, 161", "           ◊ signal 162",
        "Forge 170", "Funnel 180", "           ◊ wide 181", "           ◊ narrow 182", "Fuse 190", "Gauge 200"])))
    pages.append(prose(12))           # about the author: prose again
    return pages


class FindIndexTest(unittest.TestCase):
    def test_the_index_pages_and_no_more(self):
        found = find_index(book(), BODY)
        self.assertEqual(sorted(found), [10, 11])
        self.assertEqual(found[10][1], "Index")
        self.assertIsNone(found[11][1])

    def test_a_book_without_an_index(self):
        self.assertEqual(find_index([prose(n) for n in range(1, 13)], BODY), {})

    def test_the_word_in_the_contents_is_not_the_index(self):
        pages = [prose(n) for n in range(1, 13)]
        pages[1] = page(2, [(40, LEFT, "Contents", 20.0), (70, LEFT, "Index", BODY), (70, 400, "201", BODY)])
        self.assertEqual(find_index(pages, BODY), {})


class BuildIndexTest(unittest.TestCase):
    def entries(self, html=None, scanned=None):
        pages = book()
        found = find_index(pages, BODY)
        out = build_index(found, pages, html or {}, scanned or {})
        return [(b.kind, b.level, b.text) for n in sorted(out) for b in out[n]]

    def test_columns_one_after_the_other_with_depths(self):
        got = self.entries()
        self.assertEqual(got[0], ("h", 1, "Index"))
        texts = [t for _, _, t in got]
        # the left column, then the right one, then the next page
        self.assertLess(texts.index("Clockwork:"), texts.index("Compass 30"))
        self.assertLess(texts.index("Dust sieve 90"), texts.index("silk 93"))
        self.assertIn(("ix", 1, "brass 41"), got)
        self.assertIn(("ix", 2, "inner 10"), got, "– is one step further in than ◊")
        self.assertIn(("ix", 1, "silk 93"), got, "a sub-entry at the top of a page belongs to the entry before")
        self.assertIn(("ix", -1, "B, C"), got, "a letter")

    def test_lines_that_go_on(self):
        texts = [t for _, _, t in self.entries()]
        self.assertIn("wooden 43, 50, 51", texts, "after a comma")
        self.assertIn("Copper wire 5, 15, 25, 35, 45, 55, 65, 75, 85", texts)
        self.assertIn("Beacon theory. See Lantern rule", texts, "a reference")
        self.assertNotIn("51", texts)

    def test_a_sub_entry_without_its_mark(self):
        self.assertIn(("ix", 2, "ledge 62"), self.entries(), "where the words of the depth start")

    def test_words_of_a_scanned_page_from_the_recognition(self):
        recognised = {10: "<h2>B, C</h2><p>Abacus engine 12, 40</p><ul><li>◇ brass 41</li></ul>"
                          "<table><tr><td>0 wooden 43, 50, 51</td><td>Compas 30</td></tr></table>"
                          "<p>Copper wire 5, 15, 25, 35, 45, 55, 65, 75, 85</p>"}
        pages = book()
        # the layer of a scan misreads: "Abacus engme", "bras", "Cornpass"
        for line in pages[9].lines:
            for p in line.pieces:
                p.runs = [(t.replace("engine", "engme").replace("Compass", "Cornpass").replace("B, C", "в,с"), b, i)
                          for t, b, i in p.runs]
        found = find_index(pages, BODY)
        out = build_index(found, pages, recognised, {10: True, 11: True})
        texts = [b.text for n in sorted(out) for b in out[n]]
        self.assertIn("Abacus engine 12, 40", texts, "the recognised words, same page numbers")
        self.assertIn("Cornpass 30", texts, "other page numbers: the layer's words stay")
        self.assertIn("B, C", texts, "the letter as recognised")

    def test_page_numbers_tidied(self):
        pages = book()
        for line in pages[9].lines:
            for p in line.pieces:
                p.runs = [(t.replace("12, 40", "1 2,40").replace("21–24", "21-24"), b, i) for t, b, i in p.runs]
        found = find_index(pages, BODY)
        out = build_index(found, pages, {}, {10: True})
        texts = [b.text for n in sorted(out) for b in out[n]]
        self.assertIn("Abacus engine 12, 40", texts, "a number a scan split in two")
        self.assertIn("springs 21–24", texts, "a range with a dash")


class IndentOnlyTest(unittest.TestCase):
    """Sub-entries only indented, as far as a line that goes on; letters bold, as big as the text."""

    def test_sub_entries_and_lines_that_go_on(self):
        def rows(left, top, lines):
            out, y = [], top
            for line in lines:
                indent = len(line) - len(line.lstrip(" "))
                text = line.strip()
                size = BODY
                p = Piece(y, left + indent, 0.5 * size * len(text), size * 1.1, size,
                          [(text.lstrip("*"), text.startswith("*"), False)])
                out.append(p)
                y += STEP
            return out

        width = 150.0                                  # a column 150 points wide: 30 letters
        left = rows(LEFT, 115, ["*a", "Anchor, class", "        hooks 26", "Arbor 12",
                                "Automatic winding of the drum", "        (AWD) 181",
                                "Axle, steel", "        bent 5", "        straight 6"] + [f"Awning {i}" for i in range(9)])
        right = rows(LEFT + width + 20, 115, ["*b", "Barrel 7", "Bell, brass", "        ringing 9"]
                     + [f"Bolt {i}" for i in range(12)])
        index = Page(10, 477.0, 636.0)
        index.lines = group_lines([Piece(70, 180, 60, 22, 20.0, [("Index", True, False)])] + left + right, 10)
        pages = [prose(n) for n in range(1, 10)] + [index, prose(11)]
        found = find_index(pages, BODY)
        out = build_index(found, pages, {}, {})
        got = [(b.level, b.text) for b in out[10] if b.kind == "ix"]
        self.assertIn((-1, "A"), got, "a bold letter")
        self.assertIn((0, "Anchor, class"), got)
        self.assertIn((1, "hooks 26"), got, "an entry without page numbers has sub-entries")
        self.assertIn((0, "Automatic winding of the drum (AWD) 181"), got, "the line was full: it goes on")
        self.assertIn((1, "straight 6"), got)
        self.assertIn((1, "ringing 9"), got)


class WordsTest(unittest.TestCase):
    def test_a_word_the_book_uses_stays(self):
        from pdf2epub_parts.index import _choose
        vocab = {"lantern": 12, "leam": 3}
        self.assertEqual(_choose("Lantern 5", "Lanterm 5", vocab), "Lantern 5", "the recognition made it up")
        self.assertEqual(_choose("Tool-leam 6", "Tool-learn 6", vocab), "Tool-learn 6", "a scanner's habit")
        self.assertEqual(_choose("G ear 7", "Gear 7", vocab), "Gear 7", "a space the scan put in")
        self.assertEqual(_choose("column-wise method 8", "column-wide 8", vocab), "column-wise method 8",
                         "words the recognition left out stay")
        self.assertEqual(_choose("Copper- wire 9", "Copper — wire 9", vocab), "Copper — wire 9")

    def test_each_recognised_line_goes_to_one_entry(self):
        from pdf2epub_parts.index import better_words
        got = better_words(["vexed 106, 107", "unvexed 106, 107"], ["unvexed 106, 107"])
        self.assertEqual(got, [None, "unvexed 106, 107"], "not the one most alike by its numbers")

    def test_two_recognised_lines_run_together(self):
        from pdf2epub_parts.index import _fragments
        self.assertEqual(_fragments("<p>shapes 103, 109 – rounded 106, 107<br/>◇ flat 3</p>"),
                         ["shapes 103, 109", "rounded 106, 107", "flat 3"])


class WriteIndexTest(unittest.TestCase):
    def test_entries_and_letters_in_the_book(self):
        pages, _ = write([Block("h", "Index", "Index", 1), Block("ix", "A", "A", -1),
                          Block("ix", "Abacus 12", "Abacus 12", 0), Block("ix", "brass 41", "brass 41", 1),
                          Block("ix", "inner <i>See</i> x", "inner See x", 2)])
        self.assertIn('<p class="ixl">A</p>', pages)
        self.assertIn('<p class="ix0">Abacus 12</p>', pages)
        self.assertIn('<p class="ix1">brass 41</p>', pages)
        self.assertIn('<p class="ix2">inner <i>See</i> x</p>', pages)

    def test_quick_mode_puts_the_index_together(self):
        pages = book()
        blocks = pdf2epub.build_blocks(pages, BODY, None, [])
        index = [b for b in blocks if b.kind == "ix"]
        self.assertIn(("brass 41", 1), [(b.text, b.level) for b in index])
        self.assertFalse(any("Compass" in b.text for b in blocks if b.kind == "p"), "no paragraphs of entries")


if __name__ == "__main__":
    unittest.main()
