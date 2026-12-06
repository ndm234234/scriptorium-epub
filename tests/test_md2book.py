"""md2book.py turns the Markdown files in Job/Sources into EPUB (and PDF) books in Job/Books."""

import sys
import tempfile
import unittest
import xml.dom.minidom
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import md2book
except ImportError:          # the markdown package is not installed
    md2book = None

TEXT = """# A Quiet Harbour

First words &nbsp; and a break<br>here.

## The Tide

![a boat](boat%20one.png)

## The Shore

Last words.
"""


@unittest.skipIf(md2book is None, "needs the markdown package")
class Md2BookTest(unittest.TestCase):
    def convert(self, tmp):
        src = Path(tmp) / "Job/Sources/harbour.md"
        src.parent.mkdir(parents=True)
        src.write_text(TEXT, encoding="utf-8")
        (src.parent / "boat one.png").write_bytes(b"png")
        with mock.patch.object(md2book.shutil, "which", return_value=None):   # no browser: EPUB only
            return md2book.convert(src, Path(tmp) / "Job/Books")

    def test_epub_has_title_contents_and_pictures(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = self.convert(tmp)
            self.assertEqual([p.name for p in done], ["AI - A Quiet Harbour.epub"])   # author - heading
            with zipfile.ZipFile(done[0]) as z:
                self.assertEqual(z.namelist()[0], "mimetype")
                self.assertEqual(z.read("images/0.png"), b"png")
                opf = z.read("content.opf").decode()
                self.assertIn("<dc:title>A Quiet Harbour</dc:title>", opf)
                self.assertIn("<dc:creator>AI</dc:creator>", opf)   # the default author
                nav = z.read("nav.xhtml").decode()
                self.assertIn(">The Tide</a>", nav)
                self.assertIn(">The Shore</a>", nav)
                self.assertIn('src="images/0.png"', z.read("book.xhtml").decode())

    def test_file_name_is_safe_and_falls_back_to_the_md_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "notes.md"
            out = Path(tmp) / "out"
            with mock.patch.object(md2book.shutil, "which", return_value=None):
                src.write_text("# **Tides**: what / why?\n\nText.\n", encoding="utf-8")
                self.assertEqual(md2book.convert(src, out)[0].name, "AI - Tides what why.epub")
                src.write_text("Just text, no heading.\n", encoding="utf-8")
                self.assertEqual(md2book.convert(src, out)[0].name, "AI - notes.epub")

    def test_author_given_goes_into_the_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "notes.md"
            src.write_text("# Tides\n\nText.\n", encoding="utf-8")
            with mock.patch.object(md2book.shutil, "which", return_value=None):
                done = md2book.convert(src, Path(tmp) / "out", "Jane Doe & Co")
            self.assertEqual(done[0].name, "Jane Doe & Co - Tides.epub")
            with zipfile.ZipFile(done[0]) as z:
                self.assertIn("<dc:creator>Jane Doe &amp; Co</dc:creator>", z.read("content.opf").decode())

    def test_hand_written_html_still_gives_pages_that_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(self.convert(tmp)[0]) as z:
                for name in ("content.opf", "nav.xhtml", "book.xhtml"):
                    xml.dom.minidom.parseString(z.read(name))   # raises when it is not XML


if __name__ == "__main__":
    unittest.main()
