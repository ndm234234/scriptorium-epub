"""epub_rename.py copies the books in Job/Books into Job/Publish/Books/<Author>/ and builds the catalog in Job/Publish."""

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "epub_rename.py"
CONTAINER = (
    '<?xml version="1.0"?><container version="1.0" '
    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
    '<rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>'
    "</rootfiles></container>"
)


def make_epub(path, author, title):
    opf = (
        '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{title}</dc:title><dc:creator>{author}</dc:creator>"
        f"<dc:identifier>id-{title}</dc:identifier></metadata></package>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", CONTAINER)
        zf.writestr("content.opf", opf)


def run(cwd):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")   # it prints emoji, whatever the code page
    return subprocess.run([sys.executable, str(SCRIPT)], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", env=env)


class RenameLayoutTest(unittest.TestCase):
    def test_books_go_under_books_catalog_stays_in_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            make_epub(base / "Job/Books/a.epub", "Mira Holt", "Glass River")
            r = run(base)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((base / "Job/Publish/Books/Mira Holt/Mira Holt - Glass River.epub").is_file())
            self.assertTrue((base / "Job/Books/a.epub").is_file())   # the source stays
            self.assertFalse((base / "Job/Publish/Mira Holt").exists())
            self.assertTrue((base / "Job/Publish/index.html").is_file())
            self.assertIn("Books/Mira%20Holt/", (base / "Job/Publish/index.html").read_text(encoding="utf-8"))

    def test_existing_author_folder_in_books_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "Job/Publish/Books/Holt Mira").mkdir(parents=True)
            make_epub(base / "Job/Books/a.epub", "Mira Holt", "Glass River")
            r = run(base)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((base / "Job/Publish/Books/Holt Mira/Holt Mira - Glass River.epub").is_file())

    def test_books_left_in_old_layout_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            make_epub(base / "Job/Publish/Old Author/Old Author - Tale.epub", "Old Author", "Tale")
            make_epub(base / "Job/Books/a.epub", "Mira Holt", "Glass River")
            r = run(base)
            self.assertIn("outside Publish/Books", r.stdout)
            self.assertIn("Old Author", r.stdout)

    def test_pdf_of_the_same_name_goes_with_the_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            make_epub(base / "Job/Books/a.epub", "Mira Holt", "Glass River")
            (base / "Job/Books/a.pdf").write_bytes(b"%PDF-1.4 same book")
            r = run(base)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            pdf = base / "Job/Publish/Books/Mira Holt/Mira Holt - Glass River.pdf"
            self.assertEqual(pdf.read_bytes(), b"%PDF-1.4 same book")
            self.assertTrue((base / "Job/Books/a.pdf").is_file())

    def test_pdf_alone_goes_into_books_under_its_own_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "Job/Books").mkdir(parents=True)
            (base / "Job/Books/Jane Doe - A Quiet Harbour.pdf").write_bytes(b"%PDF-1.4 alone")
            r = run(base)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((base / "Job/Publish/Books/Jane Doe - A Quiet Harbour.pdf").is_file())

    def test_all_caps_author_of_one_word_keeps_its_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            make_epub(base / "Job/Books/a.epub", "AI", "Glass River")
            make_epub(base / "Job/Books/b.epub", "HOLT MIRA", "Paper Harbors")
            r = run(base)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((base / "Job/Publish/Books/AI/AI - Glass River.epub").is_file())
            self.assertTrue((base / "Job/Publish/Books/Holt Mira/Holt Mira - Paper Harbors.epub").is_file())

    def test_books_in_subfolders_stay_off_the_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            make_epub(base / "Job/Books/a.epub", "Mira Holt", "Glass River")
            make_epub(base / "Job/Books/Private/b.epub", "Jane Doe", "A Quiet Harbour")
            r = run(base)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((base / "Job/Publish/Books/Mira Holt").is_dir())
            self.assertFalse((base / "Job/Publish/Books/Jane Doe").exists())
            self.assertNotIn("A Quiet Harbour", (base / "Job/Publish/index.html").read_text(encoding="utf-8"))

    def test_running_again_copies_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            make_epub(base / "Job/Books/a.epub", "Mira Holt", "Glass River")
            (base / "Job/Books/a.pdf").write_bytes(b"%PDF-1.4 same book")
            run(base)
            r = run(base)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("identical 1", r.stdout)


if __name__ == "__main__":
    unittest.main()
