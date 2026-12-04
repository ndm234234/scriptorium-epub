"""Tests for epub_diff.py: what changed between two versions of a book, and on which PDF page."""

import contextlib
import io
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import epub_diff as d  # noqa: E402

P1 = "Ранней весной садовник осматривает каждое дерево и решает, какие ветви мешают кроне."
P2 = "Срезы замазывают садовым варом, чтобы рана затянулась быстрее и не загнила к лету."
P3 = ("Летом яблони поливают реже, но обильнее, а приствольный круг укрывают скошенной травой, "
      "чтобы влага не уходила из почвы слишком быстро в жаркие дни.")
JUNK = "&lt;|im_end|&gt; &lt;|im_start|&gt;|im_end|&gt;&lt;|87|&gt;&lt;|965|&gt;"


def png(w: int, h: int) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\xff" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def epub(folder: Path, name: str, body: str, title="Сад круглый год", picture: bytes | None = None) -> Path:
    path = folder / name
    page = ("<?xml version='1.0' encoding='utf-8'?><html xmlns='http://www.w3.org/1999/xhtml'><head><title>t</title>"
            f"</head><body>{body}</body></html>")
    opf = ("<?xml version='1.0' encoding='utf-8'?><package xmlns='http://www.idpf.org/2007/opf' version='3.0'>"
           "<metadata xmlns:dc='http://purl.org/dc/elements/1.1/'>"
           f"<dc:title>{title}</dc:title><dc:creator>Иван Яблоков</dc:creator><dc:language>ru</dc:language>"
           "</metadata><manifest><item id='t1' href='text001.xhtml' media-type='application/xhtml+xml'/>"
           "<item id='i1' href='images/img0001.png' media-type='image/png'/></manifest>"
           "<spine><itemref idref='t1'/></spine></package>")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml",
                    "<?xml version='1.0'?><container xmlns='urn:oasis:names:tc:opendocument:xmlns:container' "
                    "version='1.0'><rootfiles><rootfile full-path='OEBPS/content.opf' "
                    "media-type='application/oebps-package+xml'/></rootfiles></container>")
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/text001.xhtml", page)
        if picture:
            zf.writestr("OEBPS/images/img0001.png", picture)
    return path


class DiffTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def diff(self, old_body, new_body, finder=None, **kw):
        old = d.read_book(epub(self.dir, "old.epub", old_body, **kw.get("old", {})))
        new = d.read_book(epub(self.dir, "new.epub", new_body, **kw.get("new", {})))
        return d.compare(old, new, finder)

    def kinds(self, changes):
        return sorted(c.kind for c in changes)

    def test_same_book(self):
        body = f"<h2>Обрезка</h2><p>{P1}</p><p>{P2}</p>"
        self.assertEqual(self.diff(body, body), [])

    def test_garbage_gone(self):
        changes = self.diff(f"<p>{P1}</p><p>{JUNK}</p><p>{P2}</p>", f"<p>{P1}</p><p>{P2}</p>")
        self.assertEqual(self.kinds(changes), ["garbage"])
        self.assertIn("im_end", changes[0].old)

    def test_loop_repeat(self):
        changes = self.diff(f"<p>{P3}</p><p>{P2}</p>", f"<p>{P3}</p><p>{P3}</p><p>{P2}</p>")
        self.assertEqual(self.kinds(changes), ["repeat"])

    def test_missing_and_added_text(self):
        self.assertEqual(self.kinds(self.diff(f"<p>{P1}</p><p>{P3}</p>", f"<p>{P1}</p>")), ["missing"])
        self.assertEqual(self.kinds(self.diff(f"<p>{P1}</p>", f"<p>{P1}</p><p>{P3}</p>")), ["added"])

    def test_lines_to_write_on_are_seen(self):
        lines = '<div class="lines">' + "<p>&#160;</p>" * 4 + "</div>"
        changes = self.diff(f"<h2>Для заметок</h2><p>{P1}</p>", f"<h2>Для заметок</h2>{lines}<p>{P1}</p>")
        self.assertEqual(len(changes), 1)
        self.assertIn("[4 lines to write on]", changes[0].new)
        self.assertEqual(self.diff(lines, lines), [])

    def test_word_read_differently(self):
        changes = self.diff(f"<p>{P1}</p>", f"<p>{P1.replace('садовник', 'садавник')}</p>")
        self.assertEqual(self.kinds(changes), ["text"])
        self.assertIn("⟦садовник⟧", changes[0].old)
        self.assertIn("⟦садавник⟧", changes[0].new)

    def test_formula(self):
        math = "<math><mover><mi>ω</mi><mo>{}</mo></mover></math>"
        changes = self.diff(f"<p>Вектор {math.format('¯')} весов.</p>", f"<p>Вектор {math.format('→')} весов.</p>")
        self.assertEqual(self.kinds(changes), ["formula"])

    def test_bullets_and_headings_are_markup(self):
        changes = self.diff(f"<h2>Обрезка яблонь</h2><p>◆ {P1}</p>", f"<p>Обрезка яблонь</p><p>• {P1}</p>")
        self.assertEqual(self.kinds(changes), ["markup", "markup"])

    def test_numbers_split(self):
        self.assertEqual(self.kinds(self.diff("<p>теплица 378398</p>", "<p>теплица 378, 398</p>")), ["markup"])

    def test_picture_cut_differently(self):
        changes = self.diff(f"<p>{P1}</p><img src='images/img0001.png'/>", f"<p>{P1}</p><img src='images/img0001.png'/>",
                            old={"picture": png(40, 30)}, new={"picture": png(41, 30)})
        self.assertEqual(self.kinds(changes), ["picture"])
        self.assertIn("40×30", changes[0].old)
        self.assertIn("cut 1–3 px", changes[0].old)

    def test_metadata(self):
        changes = self.diff(f"<p>{P1}</p>", f"<p>{P1}</p>", new={"title": "sad kruglyi god"})
        self.assertEqual(self.kinds(changes), ["meta"])

    def test_same_change_folded(self):
        old = "".join(f"<p>Шаг {i}: \\Prob яблока.</p>" for i in range(5))
        new = "".join(f"<p>Шаг {i}: Prob яблока.</p>" for i in range(5))
        changes = self.diff(old, new)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].times, 5)

    def test_page_found(self):
        pages = [f"Оглавление\n{P1}", f"{P2}\nЕщё немного текста про сад", P3]
        changes = self.diff(f"<p>{P1}</p><p>{P2}</p><p>{P3}</p>",
                            f"<p>{P1}</p><p>{P2.replace('варом', 'вором')}</p><p>{P3}</p>", d.PageFinder(pages))
        self.assertEqual(changes[0].page, "2")

    def test_page_where_one_ends_and_the_next_begins(self):
        pages = [f"Оглавление\n{P1}", P3]
        changes = self.diff(f"<p>{P1}</p><p>{JUNK}</p><p>{P3}</p>", f"<p>{P1}</p><p>{P3}</p>", d.PageFinder(pages))
        self.assertEqual(changes[0].page, "1–2")

    def test_page_words_broken_at_the_line_end(self):
        finder = d.PageFinder(["что-то другое", "садовник осматри-\nвает каждое дерево"])
        self.assertEqual(finder.find(["садовник", "осматривает", "каждое", "дерево"]), 2)

    def test_health(self):
        book = d.read_book(epub(self.dir, "b.epub", f"<p>{P3}</p><p>{JUNK}</p><p>{P3}</p><h2>Сад</h2><h2>Сад</h2>"))
        h = d.health(book)
        self.assertEqual((h["garbage"], h["repeats"]), (1, 1))

    def test_files_identical(self):
        old = epub(self.dir, "old.epub", f"<p>{P1}</p>")
        new = self.dir / "new.epub"
        new.write_bytes(old.read_bytes())
        self.assertEqual(d.compare_files(old, new), "The files are identical.")

    def test_files_page_written_differently(self):
        old = epub(self.dir, "old.epub", f"<p>{P1}&#160;</p>")
        new = epub(self.dir, "new.epub", f"<p>{P1} </p>")
        note = d.compare_files(old, new)
        self.assertIn("not identical", note)
        self.assertIn("1 file inside written differently (OEBPS/text001.xhtml)", note)

    def test_files_recompressed(self):
        old = epub(self.dir, "old.epub", f"<p>{P1}</p>")
        new = self.dir / "new.epub"
        with zipfile.ZipFile(old) as zin, zipfile.ZipFile(new, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                zout.writestr(info.filename, zin.read(info))
        note = d.compare_files(old, new)
        self.assertIn("not identical", note)
        self.assertIn("recompressed (same content)", note)
        self.assertNotIn("written differently", note)

    def test_command_line_shows_file_sizes(self):
        old = epub(self.dir, "old.epub", f"<p>{P1}</p>")
        new = epub(self.dir, "new.epub", f"<p>{P1}&#160;</p>")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            d.main([str(old), str(new)])
        text = out.getvalue()
        self.assertRegex(text, rf"file size, bytes\s+{old.stat().st_size:,}\s+{new.stat().st_size:,}")
        self.assertIn("No differences", text)
        self.assertIn("written differently", text)

    def test_command_line(self):
        old = epub(self.dir, "old.epub", f"<p>{P1}</p><p>{JUNK}</p>")
        new = epub(self.dir, "new.epub", f"<p>{P1}</p>")
        report = self.dir / "report.html"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(d.main([str(old), str(new), "--html", str(report)]), 0)
        text = out.getvalue()
        self.assertIn("Recognition garbage (model tokens)", text)
        self.assertIn("no PDF", text)
        self.assertIn("<mark>", report.read_text(encoding="utf-8"))

    def test_report_columns_are_named(self):
        old = epub(self.dir, "old.epub", f"<p>{P1}</p><p>{JUNK}</p>")
        new = epub(self.dir, "new.epub", f"<p>{P1}</p>")
        report = self.dir / "report.html"
        with contextlib.redirect_stdout(io.StringIO()):
            d.main([str(old), str(new), "--html", str(report)])
        page = report.read_text(encoding="utf-8")
        self.assertIn("<th class=w>Where</th><th class=o>Old</th><th class=n>New</th>", page)

    def run_in(self, folder: Path, argv=()):
        out = io.StringIO()
        with contextlib.chdir(folder), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = d.main(list(argv))
        return code, out.getvalue()

    def test_no_arguments_one_book_in_each_folder(self):
        old_dir, new_dir = self.dir / "Diff" / "Old", self.dir / "Diff" / "New"
        old_dir.mkdir(parents=True)
        new_dir.mkdir()
        epub(old_dir, "garden GPU.epub", f"<p>{P1}</p><p>{JUNK}</p>")
        epub(new_dir, "garden.epub", f"<p>{P1}</p>")
        code, text = self.run_in(self.dir)
        self.assertEqual(code, 0)
        self.assertIn("Recognition garbage (model tokens)", text)
        report = self.dir / "Diff" / "garden.html"
        self.assertIn("<mark>", report.read_text(encoding="utf-8"))
        self.assertIn(str(Path("Diff") / "garden.html"), text)

    def test_no_arguments_several_books_paired_by_name(self):
        old_dir, new_dir = self.dir / "Diff" / "Old", self.dir / "Diff" / "New"
        old_dir.mkdir(parents=True)
        new_dir.mkdir()
        epub(old_dir, "apples.epub", f"<p>{P1}</p>")
        epub(new_dir, "apples.epub", f"<p>{P1}</p><p>{P2}</p>")
        epub(old_dir, "pears.epub", f"<p>{P2}</p>")
        epub(new_dir, "pears.epub", f"<p>{P2}</p>")
        epub(old_dir, "plums.epub", f"<p>{P3}</p>")
        epub(new_dir, "cherries.epub", f"<p>{P3}</p>")
        code, text = self.run_in(self.dir)
        self.assertEqual(code, 0)
        self.assertTrue((self.dir / "Diff" / "apples.html").is_file())
        self.assertTrue((self.dir / "Diff" / "pears.html").is_file())
        self.assertFalse((self.dir / "Diff" / "cherries.html").exists())
        self.assertIn("Text added in the new version", text)
        self.assertRegex(text, r"only in Old.*\n.*plums\.epub")
        self.assertRegex(text, r"only in New.*\n.*cherries\.epub")

    def test_no_arguments_makes_the_folders(self):
        code, text = self.run_in(self.dir)
        self.assertEqual(code, 1)
        self.assertTrue((self.dir / "Diff" / "Old").is_dir())
        self.assertTrue((self.dir / "Diff" / "New").is_dir())
        self.assertIn("Put the older version", text)

    def test_no_arguments_empty_folders(self):
        (self.dir / "Diff" / "Old").mkdir(parents=True)
        (self.dir / "Diff" / "New").mkdir()
        code, text = self.run_in(self.dir)
        self.assertEqual(code, 1)
        self.assertIn("Put the older version", text)

    def test_one_path_is_not_enough(self):
        with self.assertRaises(SystemExit):
            self.run_in(self.dir, [str(self.dir / "old.epub")])


if __name__ == "__main__":
    unittest.main()
