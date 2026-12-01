"""PDFs in the catalog: one beside an EPUB of the same name goes with it, one alone is a book of its own."""

import json
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import make_server  # noqa: E402
from test_catalog_id import CONTAINER  # noqa: E402

PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"   # not a real page: pdftoppm fails, so no cover


def epub(path: Path, title: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0"><metadata '
           'xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f"<dc:title>{title}</dc:title><dc:identifier>id-{title}</dc:identifier></metadata></package>")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", CONTAINER)
        zf.writestr("content.opf", opf)


def pdf(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PDF)


def catalog(root: Path) -> tuple[list[dict], dict]:
    make_server.build_index(root, "Test")
    page = (root / "index.html").read_text(encoding="utf-8")
    data = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
    books = json.loads(data)
    library = json.loads((root / ".index" / "library.json").read_text(encoding="utf-8"))
    return books, library


class CatalogPdfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "lib"

    def tearDown(self):
        self.tmp.cleanup()

    def test_pdf_beside_epub_and_alone(self):
        epub(self.root / "Jane Doe" / "Jane Doe - A Quiet Harbour.epub", "A Quiet Harbour")
        pdf(self.root / "Jane Doe" / "Jane Doe - A Quiet Harbour.PDF")
        epub(self.root / "Jane Doe" / "Only Epub.epub", "Only Epub")
        pdf(self.root / "Emile Novak" / "Emile Novak - Under the Lindens.pdf")
        pdf(self.root / "Loose Notes.pdf")
        pdf(self.root / ".sync" / "Hidden.pdf")
        books, library = catalog(self.root)
        by_title = {b["title"]: b for b in books}
        self.assertEqual(sorted(by_title), ["A Quiet Harbour", "Loose Notes", "Only Epub", "Under the Lindens"])

        pair = by_title["A Quiet Harbour"]
        self.assertTrue(pair["epub"])
        self.assertEqual(pair["file"], "Jane Doe/Jane Doe - A Quiet Harbour.epub")
        self.assertEqual(pair["pdf"], {"file": "Jane Doe/Jane Doe - A Quiet Harbour.PDF",
                                       "href": "Jane%20Doe/Jane%20Doe%20-%20A%20Quiet%20Harbour.PDF",
                                       "size": len(PDF)})
        self.assertIsNone(by_title["Only Epub"]["pdf"])

        alone = by_title["Under the Lindens"]
        self.assertFalse(alone["epub"])
        self.assertEqual(alone["authors"], ["Emile Novak"])
        self.assertEqual(alone["file"], "Emile Novak/Emile Novak - Under the Lindens.pdf")
        self.assertEqual(alone["pdf"]["href"], alone["href"])
        self.assertEqual(alone["id"], alone["file"])
        self.assertEqual(by_title["Loose Notes"]["authors"], [])

        # the app keeps only EPUBs on the device
        self.assertEqual(sorted(b["href"] for b in library["books"]),
                         sorted(b["href"] for b in books if b["epub"]))

    def test_only_pdfs(self):
        pdf(self.root / "Loose Notes.pdf")
        books, library = catalog(self.root)
        self.assertEqual([b["title"] for b in books], ["Loose Notes"])
        self.assertEqual(library["books"], [])


if __name__ == "__main__":
    unittest.main()
