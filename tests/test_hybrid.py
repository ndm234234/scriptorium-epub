"""Tests for pdf2epub_parts.hybrid: the per-book pipeline with a fake recognition engine."""

import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pdf2epub_parts.hybrid as hy  # noqa: E402
from pdf2epub import check_epub  # noqa: E402
from pdf2epub_parts.engine import Engine, MarkerError  # noqa: E402

SENTENCES = ["Первая страница рассказывает о том, как яблони растут и цветут каждую весну.",
             "Вторая страница продолжает рассказ об уходе за садом и о том, что важно садоводам.",
             "Третья страница подводит итог и завершает эту короткую тестовую книгу."]


def make_pdf(path: Path, pages=SENTENCES, y=700, blank=(), drawn=(), scans=None) -> Path:
    """A tiny text PDF, one Helvetica line per page (latin transliteration is enough for the layer);
    pages (0-based) in blank have nothing on them, in drawn only a thick line (a drawing, no text),
    in scans {page: (width, height, grey bytes)} only that picture over the whole page."""
    objs = []
    scans = scans or {}

    def add(o):
        objs.append(o)
        return len(objs)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    images = {n: add(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray "
                     b"/BitsPerComponent 8 /Length %d >>\nstream\n" % (w, h, len(px)) + px + b"\nendstream")
              for n, (w, h, px) in scans.items()}
    contents = []
    for n, _ in enumerate(pages):
        data = f"BT /F1 12 Tf 72 {y} Td (Page {n + 1} text line for the layer) Tj ET".encode()
        if n in blank:
            data = b""
        elif n in drawn:
            data = b"0 0 0 RG 12 w 100 100 m 500 700 l S"
        elif n in scans:
            data = b"q 612 0 0 792 0 0 cm /Im0 Do Q"
        contents.append(add(b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream"))
    pages_id = len(objs) + len(pages) + 1
    kids = [add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 %d 0 R >>%s >>"
                b" /Contents %d 0 R >>" % (pages_id, font, b" /XObject << /Im0 %d 0 R >>" % images[n]
                                           if n in images else b"", c)) for n, c in enumerate(contents)]
    add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids)))
    cat = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, cat, x)
    path.write_bytes(out)
    return path


class FakeEngine:
    """Stands in for run_marker: records calls, can fail or be interrupted."""

    def __init__(self, fail_accurate=(), interrupt_on=None, fail_fast=(), loop_accurate=(), fast_heads=False,
                 notes=False, endnotes=False, empty_accurate=(), empty_once=(), formula=False,
                 blank=(), short_accurate=()):
        self.formula, self.blank, self.short_accurate = formula, set(blank), set(short_accurate)
        self.fast_heads, self.notes, self.endnotes = fast_heads, notes, endnotes
        self.empty_accurate, self.empty_once = set(empty_accurate), set(empty_once)
        self.calls, self.fail_accurate, self.interrupt_on = [], set(fail_accurate), interrupt_on
        self.fail_fast, self.loop_accurate = set(fail_fast), set(loop_accurate)

    clock = None                  # [seconds]: a run of Marker takes a minute a page on it

    def __call__(self, engine, pdf, mode, pages, out_dir):
        self.calls.append((mode, list(pages)))
        if set(pages) & self.blank:
            raise MarkerError("TypeError: 'NoneType' object is not iterable")   # Marker on a blank page
        if mode == "accurate" and set(pages) & self.short_accurate:
            return {i: "<p>Глава</p>" if i in self.short_accurate else f"<p>{SENTENCES[i]}</p>" for i in pages}
        if self.clock is not None and mode == "accurate":
            self.clock[0] += 60 * len(pages)
        if mode == "accurate":
            if self.interrupt_on is not None and self.interrupt_on in pages:
                self.interrupt_on = None
                raise KeyboardInterrupt
            if set(pages) & self.fail_accurate:
                raise MarkerError("boom")
        elif set(pages) & self.fail_fast:
            raise MarkerError("boom")
        if mode == "accurate" and set(pages) & (self.empty_accurate | self.empty_once):
            blank = set(pages) & (self.empty_accurate | self.empty_once)
            self.empty_once -= blank
            return {i: "" if i in blank else f"<h1>Глава {i + 1}</h1><p>{SENTENCES[i]}</p>" for i in pages}
        if mode == "accurate" and set(pages) & self.loop_accurate:
            return {i: f"<h1>Глава {i + 1}</h1><p>{SENTENCES[i]}</p><p>" + " ".join(["и так далее"] * 40) + "</p>"
                    for i in pages}
        tag = "<b>Внимание.</b> " if mode == "accurate" else ""
        head = (lambda i: f"<h2>{i + 11} ТЕСТОВАЯ КНИГА</h2>") if mode == "fast" and self.fast_heads else (lambda i: "")
        note = (lambda i: f"<p>Ссылка на сноску<sup>{i + 1}</sup> в тексте.</p><p><sup>{i + 1}</sup> Текст сноски {i + 1}.</p>"
                if mode == "accurate" and self.notes else "")
        if mode == "accurate" and self.endnotes:
            end = {0: "<p>Ссылка на примечание<sup>[1]</sup> в тексте.</p>",
                   2: "<h2>Примечания</h2><p>Текст примечания.</p>"}
            note = lambda i: end.get(i, "")
        math = (lambda i: "<p>Пусть <math>x</math> растет.</p>" if mode == "accurate" and self.formula else "")
        return {i: f"{head(i)}<h1>Глава {i + 1}</h1><p>{tag}{SENTENCES[i]}</p>{note(i)}{math(i)}" for i in pages}

    def accurate_pages(self):
        return sorted(p for mode, pages in self.calls if mode == "accurate" for p in pages)


class HybridTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.pdf = make_pdf(self.dir / "book.pdf")
        self.out = self.dir / "In" / "book.epub"
        self.out.parent.mkdir()
        self.engine = Engine(self.dir / "py", self.dir / "marker", self.dir / "llama-server")
        self.stops = []
        self.lines = []

    def convert(self, fake, keep_work=False, pdf=None, out=None, status=None, **kw):
        return hy.convert_hybrid(pdf or self.pdf, out or self.out, "Book", "Author", "ru", self.engine, keep_work,
                                 self.lines.append, run=fake, stop=self.stops.append, status=status, **kw)

    def work(self, pdf=None):
        return self.out.parent / ".pdf2epub-work" / (pdf or self.pdf).stem

    def test_converts_with_fake_engine(self):
        summary = self.convert(FakeEngine())
        self.assertIn("chapter", summary)
        check_epub(self.out)
        with zipfile.ZipFile(self.out) as zf:
            self.assertIn("pdf2epub hybrid", zf.read("OEBPS/content.opf").decode())
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
        for s in SENTENCES:
            self.assertIn(s, text)
        self.assertIn("<b>Внимание.</b>", text)
        self.assertTrue(any("page" in line for line in self.lines))

    def test_resume_skips_done_pages(self):
        with mock.patch.object(hy, "ACC_BATCH", 1):
            with self.assertRaises(KeyboardInterrupt):
                self.convert(FakeEngine(interrupt_on=1))
            self.assertFalse(list(self.work().rglob("*.part")))
            second = FakeEngine()
            self.convert(second)
        self.assertEqual(second.accurate_pages(), [1, 2])
        self.assertNotIn("fast", [m for m, _ in second.calls], "fast pages are cached")
        check_epub(self.out)

    # ---------------------------------------------------------------- a power cut

    def stop_after_two(self):
        with mock.patch.object(hy, "ACC_BATCH", 1), self.assertRaises(KeyboardInterrupt):
            self.convert(FakeEngine(interrupt_on=2))

    def test_page_cut_short_is_read_again(self):
        """A page that came back cut short (a power cut on a shared folder) is read again, not
        taken as it is: its text would be lost without a word."""
        def cut(sub, n):
            f = self.work() / sub / f"page-{n:04d}.html"
            f.write_text(f.read_text(encoding="utf-8")[:20], encoding="utf-8")     # its end is gone

        self.stop_after_two()
        cut("merged", 1)                    # its reading is sound: put together again, not read
        cut("merged", 2)
        cut("acc", 2)                       # nothing sound of the careful reading: read again
        second = FakeEngine()
        self.convert(second, keep_work=True)
        self.assertEqual(second.accurate_pages(), [1, 2], "page 2 read again, page 3 not read before")
        for n in (1, 2):
            self.assertIn(SENTENCES[n - 1], (self.work() / "merged" / f"page-{n:04d}.html").read_text(encoding="utf-8"))
        self.assertIn("damaged", (self.work() / "log.txt").read_text(encoding="utf-8"))
        check_epub(self.out)

    def test_damaged_report_puts_the_pages_together_again(self):
        self.stop_after_two()
        (self.work() / "report.json").write_text('{"pages": {"1": {"sou', encoding="utf-8")
        second = FakeEngine()
        self.convert(second, keep_work=True)
        self.assertEqual(second.accurate_pages(), [2], "the readings kept are used, only the page not read is read")
        report = json.loads((self.work() / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(report["pages"]), ["1", "2", "3"])
        check_epub(self.out)

    def test_damaged_source_stamp_goes_on_with_the_same_pdf(self):
        self.stop_after_two()
        (self.work() / "source.json").write_text("{", encoding="utf-8")
        second = FakeEngine()
        self.convert(second)
        self.assertEqual(second.accurate_pages(), [2], "not started over")

    def test_older_work_folder_without_checksums_is_kept(self):
        """A book stopped by a version before checksums goes on from its pages as they are."""
        self.stop_after_two()
        for f in self.work().rglob("page-*.html"):
            f.write_text(hy._unseal(f.read_text(encoding="utf-8")), encoding="utf-8")
        (self.work() / "sealed").unlink()
        second = FakeEngine()
        self.convert(second)
        self.assertEqual(second.accurate_pages(), [2])

    def test_book_reaches_the_disk_before_the_work_goes(self):
        synced = []
        real = hy.base.durable
        with mock.patch.object(hy.base, "durable", side_effect=lambda p: (synced.append(Path(p)), real(p))):
            self.convert(FakeEngine())
        part = self.out.with_name(self.out.name + ".part")
        self.assertIn(part, synced, "the book's file is written to the disk before it takes its name")
        self.assertIn(self.out.parent, synced, "and so is its name")
        self.assertFalse(self.work().exists())

    def test_stopped_book_keeps_its_title_and_author(self):
        """Going on doesn't ask the title and author again: they are kept with the stopped book."""
        with mock.patch.object(hy, "ACC_BATCH", 1), self.assertRaises(KeyboardInterrupt):
            self.convert(FakeEngine(interrupt_on=1))
        self.assertEqual(hy.saved_meta(self.pdf, self.out.parent), ("Book", "Author"))
        self.convert(FakeEngine())
        self.assertIsNone(hy.saved_meta(self.pdf, self.out.parent), "a finished book is asked anew")

    def draft(self):
        return self.out.parent / "Drafts" / "book (draft).epub"

    def book_text(self, path):
        with zipfile.ZipFile(path) as zf:
            opf = zf.read("OEBPS/content.opf").decode()
            return opf, "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))

    def test_stop_makes_a_draft_of_the_whole_book(self):
        with mock.patch.object(hy, "ACC_BATCH", 1):
            with self.assertRaises(KeyboardInterrupt) as stopped:
                self.convert(FakeEngine(interrupt_on=1))
        self.assertEqual(stopped.exception.draft, self.draft())
        self.assertFalse(self.out.exists(), "the book itself is not finished")
        check_epub(self.draft())
        opf, text = self.book_text(self.draft())
        self.assertIn("<dc:title>Book (draft: 1 of 3 pages checked)</dc:title>", opf)
        for s in SENTENCES:
            self.assertIn(s, text, "pages not checked yet come from the fast reading")
        self.assertEqual(text.count("<b>Внимание.</b>"), 1, "the page checked: the accurate reading")
        self.assertFalse(list(self.draft().parent.glob("*.part")))

    def test_long_cyrillic_name_gets_its_draft(self):
        """A file name may have 255 bytes, and a Cyrillic letter takes two: a PDF named with 125
        letters had room for its book but not for "<name> (draft).epub"."""
        pdf = make_pdf(self.dir / ("Я" * 125 + ".pdf"))            # 254 bytes: as long as it can be
        out = self.out.parent / (hy.base.safe_name(pdf.stem) + ".epub")
        with mock.patch.object(hy, "ACC_BATCH", 1), self.assertRaises(KeyboardInterrupt) as stopped:
            self.convert(FakeEngine(interrupt_on=1), pdf=pdf, out=out)
        self.assertIsNotNone(stopped.exception.draft, "the draft is made")
        check_epub(stopped.exception.draft)
        self.convert(FakeEngine(), pdf=pdf, out=out)
        check_epub(out)

    def test_work_of_a_book_stopped_before_names_counted_bytes_is_found(self):
        pdf = make_pdf(self.dir / ("Я" * 110 + ".pdf"))            # 150 letters then, 100 now
        older = self.dir / "In" / ".pdf2epub-work" / hy.base._older_safe_name(pdf.stem)
        self.assertNotEqual(older, hy.work_dir(pdf, self.dir / "In"))
        older.mkdir(parents=True)
        self.assertEqual(hy.work_dir(pdf, self.dir / "In"), older)

    def test_draft_kept_out_of_the_sorting(self):
        with mock.patch.object(hy, "ACC_BATCH", 1), self.assertRaises(KeyboardInterrupt):
            self.convert(FakeEngine(interrupt_on=1))
        # epub_rename.py takes only the files right in In/
        self.assertEqual([p.name for p in self.out.parent.iterdir() if p.is_file()], [])

    def test_stop_again_while_the_draft_is_made(self):
        with mock.patch.object(hy, "ACC_BATCH", 1), \
                mock.patch.object(hy.base, "write_epub", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt) as stopped:
            self.convert(FakeEngine(interrupt_on=1))
        self.assertIsNone(getattr(stopped.exception, "draft", None))
        self.assertFalse(self.draft().exists())
        self.assertFalse((self.out.parent / "Drafts").exists())
        self.assertFalse(list(self.work().rglob("*.part")), "the work so far is kept as it was")

    def test_draft_replaced_and_then_removed(self):
        with mock.patch.object(hy, "ACC_BATCH", 1):
            with self.assertRaises(KeyboardInterrupt):
                self.convert(FakeEngine(interrupt_on=1))
            with self.assertRaises(KeyboardInterrupt):
                self.convert(FakeEngine(interrupt_on=2))
            opf, _ = self.book_text(self.draft())
            self.assertIn("(draft: 2 of 3 pages checked)", opf)
            self.convert(FakeEngine())
        check_epub(self.out)
        self.assertFalse((self.out.parent / "Drafts").exists(), "the finished book replaces its draft")

    def test_other_drafts_stay(self):
        other = self.out.parent / "Drafts" / "other (draft).epub"
        other.parent.mkdir()
        other.write_bytes(b"x")
        self.convert(FakeEngine())
        self.assertTrue(other.exists())

    def test_trial_makes_no_draft(self):
        trial = self.out.parent / "Preview" / "book.epub"
        trial.parent.mkdir()
        with self.assertRaises(KeyboardInterrupt) as stopped:
            self.convert(FakeEngine(interrupt_on=0), out=trial, only={1, 2}, work_root=self.out.parent)
        self.assertIsNone(getattr(stopped.exception, "draft", None))
        self.assertFalse(list(self.out.parent.rglob("*draft*")))

    def test_marker_error_falls_back(self):
        self.convert(FakeEngine(fail_accurate={0}), keep_work=True)
        report = json.loads((self.work() / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pages"]["1"]["source"], "fast")
        self.assertEqual(report["pages"]["2"]["source"], "accurate")
        check_epub(self.out)

    def test_footnotes_are_epub_footnotes(self):
        self.convert(FakeEngine(notes=True))
        check_epub(self.out)
        with zipfile.ZipFile(self.out) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
        self.assertIn('<a epub:type="noteref" href="#fn1" id="fnref1"><sup>1</sup></a>', text)
        self.assertIn('<aside epub:type="footnote" class="note" id="fn1"><p><a href="#fnref1"><sup>1</sup></a> '
                      'Текст сноски 1.</p></aside>', text)
        self.assertIn('id="fn3"', text)

    def test_endnotes_linked_across_files(self):
        self.convert(FakeEngine(endnotes=True))
        check_epub(self.out)
        with zipfile.ZipFile(self.out) as zf:
            files = {n: zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml")}
        ref = next(n for n, t in files.items() if "enref1" in t and "noteref" in t)
        note = next(n for n, t in files.items() if 'id="en1"' in t)
        self.assertNotEqual(ref, note)
        self.assertIn(f'href="{Path(note).name}#en1"', files[ref])
        self.assertIn(f'href="{Path(ref).name}#enref1"', files[note])
        self.assertIn('epub:type="endnote"', files[note])

    def test_running_heads_left_out(self):
        self.convert(FakeEngine(fast_heads=True, fail_accurate={0}))
        with zipfile.ZipFile(self.out) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
        self.assertNotIn("ТЕСТОВАЯ КНИГА", text)
        for s in SENTENCES:
            self.assertIn(s, text)

    def test_page_lines_say_what_the_check_did(self):
        self.convert(FakeEngine(fail_accurate={0}))
        pages = [line for line in self.lines if line.startswith("📄")]
        self.assertEqual(len(pages), 3)
        self.assertIn("⚠️ fast reading used (accurate failed)", pages[0])
        self.assertIn("page 2/3 · ok · ", pages[1])

    def test_live_line_while_marker_reads(self):
        status = []
        self.convert(FakeEngine(), status=status.append)
        self.assertTrue(any(s.startswith("⚡ fast reading of pages 1–3") for s in status), status)
        self.assertTrue(any(s.startswith("🔍 reading pages 1–3") for s in status), status)
        self.assertEqual(status[-1], "", "the live line is cleared at the end")

    def test_time_of_each_page(self):
        clock = [1000.0]
        fake = FakeEngine(empty_once={2})
        fake.clock = clock
        with mock.patch.object(hy.time, "monotonic", lambda: clock[0]):
            self.convert(fake, keep_work=True)
        pages = [line for line in self.lines if line.startswith("📄")]
        self.assertIn("page 1/3 · ok · ⏱ 1:00 · ", pages[0])
        self.assertIn("⏱ 2:00 · ", pages[2], "a page read twice took its share of the batch and the second reading")
        report = json.loads((self.work() / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([report["pages"][k]["seconds"] for k in "123"], [60, 60, 120])
        log = (self.work() / "log.txt").read_text(encoding="utf-8")
        self.assertIn("page 1: accurate", log)
        self.assertRegex(log, r"page 3: accurate .* 120 s")

    def test_fast_failure_split_in_halves(self):
        fake = FakeEngine(fail_fast={1})
        self.convert(fake, keep_work=True)
        fast_calls = [p for m, p in fake.calls if m == "fast"]
        self.assertEqual(fast_calls, [[0, 1, 2], [0], [1, 2], [1], [2]])
        self.assertTrue((self.work() / "fast" / "page-0003.html").read_text(encoding="utf-8").strip())
        self.assertFalse((self.work() / "fast" / "page-0002.html").exists(), "a failure is not cached")

    def test_accurate_keeps_failing_stops_the_book(self):
        with mock.patch.object(hy, "ACC_BATCH", 1), mock.patch.object(hy, "FAIL_LIMIT", 2):
            with self.assertRaises(RuntimeError) as err:
                self.convert(FakeEngine(fail_accurate={0, 1, 2}))
        self.assertIn("again", str(err.exception))
        self.assertFalse(self.out.exists())
        self.assertEqual(list((self.work() / "merged").iterdir()), [], "pages are not cached as fast-only")

    def test_loop_after_retry_uses_fast(self):
        self.convert(FakeEngine(loop_accurate={1}), keep_work=True)
        report = json.loads((self.work() / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pages"]["2"]["source"], "fast")
        self.assertNotIn("и так далее и так далее", (self.work() / "merged" / "page-0002.html").read_text(encoding="utf-8"))

    def test_other_pdf_same_name_starts_over(self):
        with mock.patch.object(hy, "ACC_BATCH", 1):
            with self.assertRaises(KeyboardInterrupt):
                self.convert(FakeEngine(interrupt_on=2))
        make_pdf(self.pdf, y=500)                   # another file under the same name
        second = FakeEngine()
        self.convert(second)
        self.assertEqual(second.accurate_pages(), [0, 1, 2])

    def test_empty_page_without_report_is_redone(self):
        self.convert(FakeEngine(), keep_work=True)
        report = json.loads((self.work() / "report.json").read_text(encoding="utf-8"))
        del report["pages"]["2"]
        (self.work() / "report.json").write_text(json.dumps(report))
        (self.work() / "merged" / "page-0002.html").write_text("")
        self.out.unlink()
        second = FakeEngine()
        self.convert(second, keep_work=True)
        self.assertEqual(second.accurate_pages(), [], "rebuilt from the cached accurate reading")
        self.assertIn(SENTENCES[1], (self.work() / "merged" / "page-0002.html").read_text(encoding="utf-8"))

    def test_empty_accurate_page_read_again(self):
        fake = FakeEngine(empty_once={1})
        self.convert(fake, keep_work=True)
        report = json.loads((self.work() / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pages"]["2"]["source"], "accurate")
        self.assertEqual(fake.accurate_pages(), [0, 1, 1, 2])

    def test_empty_accurate_page_is_not_kept(self):
        with mock.patch.object(hy, "FRONT_PAGES", 0):        # not a title page made a picture
            self.convert(FakeEngine(empty_accurate={1}), keep_work=True)
        report = json.loads((self.work() / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pages"]["2"]["source"], "fast")
        self.assertEqual(report["pages"]["2"]["reason"], "accurate found nothing")
        self.assertFalse((self.work() / "acc" / "page-0002.html").exists(), "a blank reading is a failure, not a result")

    def test_blank_pages_are_not_given_to_marker(self):
        """Marker fails on a blank page; one in a batch made it read the whole book again in halves."""
        pdf = make_pdf(self.dir / "blank.pdf", pages=SENTENCES + ["", ""], blank={3}, drawn={4})
        fake = FakeEngine(blank={3})
        fake_pages = lambda: sorted({p for _, ps in fake.calls for p in ps})
        sentences = SENTENCES + ["", "Пятая страница — рисунок."]
        with mock.patch(f"{__name__}.SENTENCES", sentences):
            self.convert(fake, pdf=pdf, keep_work=True)
        self.assertNotIn(3, fake_pages(), "the blank page is not read")
        self.assertIn(4, fake_pages(), "a drawing without text is read")
        self.assertFalse(any(len(ps) > 1 and 3 in ps for _, ps in fake.calls))
        report = json.loads((self.work(pdf) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pages"]["4"]["source"], "empty")
        self.assertNotIn("4 (empty)", hy.to_check(report), "blank on purpose: nothing to check")
        self.assertIn("4/5 · empty page", "\n".join(self.lines))

    def test_scanned_empty_page_is_not_given_to_marker(self):
        """A scanned book's empty page is a white picture: Marker failed on it, and with it on the whole batch."""
        white = (408, 528, bytes([255]) * 408 * 528)
        pdf = make_pdf(self.dir / "scan.pdf", pages=SENTENCES + [""], scans={3: white})
        fake = FakeEngine(blank={3})
        with mock.patch(f"{__name__}.SENTENCES", SENTENCES + [""]):
            self.convert(fake, pdf=pdf, keep_work=True)
        self.assertNotIn(3, {p for _, ps in fake.calls for p in ps}, "the white scan is not read")
        report = json.loads((self.work(pdf) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pages"]["4"]["source"], "empty")

    def test_pale_print_is_not_taken_for_a_white_page(self):
        """Small pale print looks white in the small picture page_is_blank draws; scanned pages are
        checked sharper, so not a line of them is lost."""
        w, h = 408, 528                                   # 1.5 points a dot over a letter page
        px = bytearray([255]) * w * h
        for row in range(40, h - 40, 12):                 # lines of "letters": every 4th dot dark
            for col in range(40, w - 40, 4):
                px[row * w + col] = 0
        pdf = make_pdf(self.dir / "pale.pdf", pages=[""], scans={0: (w, h, bytes(px))})
        tmp = Path(tempfile.mkdtemp(dir=self.dir))
        self.assertTrue(hy.base.page_is_blank(pdf, 1, tmp), "the small picture can't tell (why scans need more)")
        self.assertFalse(hy.base.page_is_white(pdf, 1, tmp))
        white = make_pdf(self.dir / "white.pdf", pages=[""], scans={0: (w, h, bytes([255]) * w * h)})
        self.assertTrue(hy.base.page_is_white(white, 1, tmp))

    def test_title_page_accurate_cannot_read_is_a_picture(self):
        """A title page set as a design (accurate reads too little, fast loses letters and the layout)
        goes in as a picture of the page."""
        self.convert(FakeEngine(short_accurate={1}), keep_work=True)
        with zipfile.ZipFile(self.out) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
            pictures = [n for n in zf.namelist() if n.startswith("OEBPS/images/img")]
        self.assertNotIn(SENTENCES[1], text)
        self.assertIn(SENTENCES[2], text)
        self.assertEqual(len(pictures), 1)
        report = json.loads((self.work() / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pages"]["2"]["source"], "picture")
        self.assertNotIn("check:", self.convert(FakeEngine(), keep_work=True), "nothing left to check")

    def test_first_page_like_that_is_the_cover_only(self):
        self.convert(FakeEngine(short_accurate={0}), keep_work=True)
        with zipfile.ZipFile(self.out) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
            pictures = [n for n in zf.namelist() if n.startswith("OEBPS/images/img")]
        self.assertIn("images/cover.jpg", " ".join(zipfile.ZipFile(self.out).namelist()))
        self.assertEqual(pictures, [], "not the cover a second time")
        self.assertNotIn(SENTENCES[0], text)
        self.out.unlink()
        self.convert(FakeEngine(), keep_work=True)                 # built again from the cache
        with zipfile.ZipFile(self.out) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
        self.assertNotIn(SENTENCES[0], text)

    def test_pages_further_in_or_well_read_stay_text(self):
        with mock.patch.object(hy, "FRONT_PAGES", 1):
            self.convert(FakeEngine(short_accurate={1}), keep_work=True)       # page 2 is past the front
        with zipfile.ZipFile(self.out) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
        self.assertIn(SENTENCES[1], text)

    def test_accurate_reading_too_little_is_named(self):
        with mock.patch.object(hy, "FRONT_PAGES", 0):
            self.convert(FakeEngine(short_accurate={1}), keep_work=True)
        report = json.loads((self.work() / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pages"]["2"]["source"], "fast")
        self.assertEqual(report["pages"]["2"]["reason"], "accurate read too little")
        self.assertTrue(any("page 2/3 · ⚠️ fast reading used (accurate read too little)" in l for l in self.lines))

    def test_summary_names_pages_to_check(self):
        summary = self.convert(FakeEngine(fail_accurate={0}))
        self.assertIn("check: 1 (fast)", summary)

    def test_work_folder_removed(self):
        self.convert(FakeEngine())
        self.assertFalse(self.work().exists())

    def test_trial_of_the_first_pages(self):
        trial = self.out.parent / "Preview" / "book.epub"
        trial.parent.mkdir()
        first = FakeEngine()
        self.convert(first, out=trial, only={1, 2}, work_root=self.out.parent)
        self.assertEqual(first.accurate_pages(), [0, 1])
        self.assertEqual(sorted(p for m, ps in first.calls if m == "fast" for p in ps), [0, 1])
        check_epub(trial)
        with zipfile.ZipFile(trial) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
        self.assertIn(SENTENCES[1], text)
        self.assertNotIn(SENTENCES[2], text)
        self.assertTrue(self.work().exists(), "the trial's pages are kept for the whole book")
        self.assertFalse((self.work() / "done").exists())
        # the whole book then reads only the pages the trial did not
        whole = FakeEngine()
        self.convert(whole)
        self.assertEqual(whole.accurate_pages(), [2])
        with zipfile.ZipFile(self.out) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
        self.assertIn(SENTENCES[2], text)
        self.assertFalse(self.work().exists())

    def test_trial_of_one_page(self):
        trial = self.out.parent / "Preview" / "book.epub"
        trial.parent.mkdir()
        fake = FakeEngine()
        self.convert(fake, out=trial, only={3}, work_root=self.out.parent)
        self.assertEqual(fake.accurate_pages(), [2])
        check_epub(trial)
        with zipfile.ZipFile(trial) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
            self.assertNotIn("OEBPS/images/cover.jpg", zf.namelist(), "no page 1, no cover")
        self.assertIn(SENTENCES[2], text)
        self.assertNotIn(SENTENCES[0], text)
        # the summary speaks of the trial's pages, not of everything in the work folder
        summary = self.convert(FakeEngine(fail_accurate={0}), out=trial, only={3}, work_root=self.out.parent)
        self.assertIn("accurate 1", summary)
        summary = self.convert(FakeEngine(fail_accurate={0}), out=trial, only={1}, work_root=self.out.parent)
        self.assertIn("pages: fast 1;", summary)

    def test_book_with_formulas(self):
        fake = FakeEngine(formula=True)
        convert = lambda formulas: [f'<math xmlns="http://www.w3.org/1998/Math/MathML"><mi>{f}</mi></math>'
                                    for f, _ in formulas]
        self.convert(fake, mathml=convert)
        with zipfile.ZipFile(self.out) as zf:
            text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
            opf = zf.read("OEBPS/content.opf").decode()
        self.assertIn('<math xmlns="http://www.w3.org/1998/Math/MathML"><mi>x</mi></math>', text)
        self.assertRegex(opf, r'<item id="c\d+" href="[^"]+" media-type="application/xhtml\+xml" properties="mathml"/>')
        check_epub(self.out)

    def test_keep_work(self):
        self.convert(FakeEngine(), keep_work=True)
        self.assertTrue((self.work() / "report.json").exists())

    def test_stops_server_on_error(self):
        with self.assertRaises(KeyboardInterrupt):
            self.convert(FakeEngine(interrupt_on=0))
        self.assertTrue(self.stops)

    def test_unicode_file_name(self):
        name = "Книга 'тест' 1" if os.name == "nt" else 'Книга "тест" 1'   # no " in Windows names
        pdf = make_pdf(self.dir / f"{name}.pdf")
        out = self.out.parent / f"{name}.epub"
        self.convert(FakeEngine(), pdf=pdf, out=out)
        check_epub(out)


class BookPartsTest(unittest.TestCase):
    def test_text_page_is_not_a_cover(self):
        words = " ".join(["слово"] * 80)
        self.assertFalse(hy.first_page_is_cover(f"<h1>СОДЕРЖАНИЕ</h1><p>{words}</p>", big_picture=True))
        self.assertTrue(hy.first_page_is_cover("<h1>Тихие реки</h1><p>Мила Фенвик</p>", big_picture=True))
        self.assertFalse(hy.first_page_is_cover("<p>Мила Фенвик</p>", big_picture=False))

    def test_layer_contents_preferred(self):
        from pdf2epub import Block, Toc, TocEntry
        blocks = [Block("page", level=1, page=1), Block("h", "СОДЕРЖАНИЕ", "СОДЕРЖАНИЕ", 1, page=1),
                  Block("table", rows=[["<b>ПРЕДИСЛОВИЕ</b>", "<b>15</b>"]], page=1),
                  Block("page", level=2, page=2),
                  Block("h", "ШАГ 1. ПОЛИВ 37", "ШАГ 1. ПОЛИВ 37", 2, page=2),
                  Block("p", "Совет 1. Утро 42", "Совет 1. Утро 42", page=2),
                  Block("page", level=3, page=3), Block("p", "Текст главы.", "Текст главы.", page=3)]
        toc = Toc("СОДЕРЖАНИЕ", [TocEntry("ПРЕДИСЛОВИЕ", 15, 0, 1), TocEntry("ШАГ 1. ПОЛИВ", 37, 0, 2),
                                 TocEntry("Совет 1. Утро", 42, 10, 2, level=2)], [1, 2])
        tocs = hy.place_tocs(blocks, [toc])
        self.assertEqual(tocs, [toc])
        self.assertEqual([b.kind for b in blocks], ["page", "h", "toc", "page", "page", "p"])

    def test_formulas_in_contents_from_marker(self):
        """The PDF text layer has old OCR in place of formulas; Marker's reading has them."""
        from pdf2epub import Block, Toc, TocEntry
        blocks = [Block("page", level=1, page=1), Block("h", "Содержание", "Содержание", 1, page=1),
                  Block("table", rows=[["Оптимизация .....", "160"],
                                       ["Градиентный спуск <math>\\bar{\\omega}^{i+1}</math> .....", "164"],
                                       ["<b>Регуляризация</b>", "<b>179</b>"],
                                       ["<b>ГЛАВА 5. Компьютерное зрение .....</b>", "<b>189</b>"]], page=1),
                  Block("page", level=2, page=2), Block("p", "Текст.", "Текст.", page=2)]
        toc = Toc("Содержание", [TocEntry("Оптимизация", 160, 0, 1), TocEntry("Градиентный спуск ro;+i = fЬ;", 164, 0, 1),
                                 TocEntry("Регуляризация", 179, 0, 1),
                                 TocEntry("ГЛАВА 5. Компьютерн\ufffdе зрение", 189, 0, 1)], [1])
        hy.place_tocs(blocks, [toc])
        self.assertEqual([e.html for e in toc.entries],
                         ["", "Градиентный спуск <math>\\bar{\\omega}^{i+1}</math>", "", ""])
        self.assertEqual(toc.entries[3].title, "ГЛАВА 5. Компьютерное зрение",
                         "a letter the text layer lost (\ufffd) comes from Marker's reading")
        self.assertEqual(toc.entries[0].title, "Оптимизация")

    def test_formulas_become_mathml(self):
        from pdf2epub import Block, Toc, TocEntry
        p = Block("p", "Пусть <math>x^2</math> растет.", "Пусть x^2 растет.", page=1)
        h = Block("h", "Градиент <math>\\nabla L</math>", "Градиент \\nabla L", 2, page=1)
        bad = Block("list", items=["<math display=\"block\">\\frac{a}{</math>"], page=1)
        toc = Toc("Содержание", [TocEntry("Градиент", 5, 0, 1)], [1])
        toc.entries[0].html = "Градиент <math>\\nabla L</math>"
        asked = []

        def convert(formulas):
            asked.extend(formulas)
            return [None if f.startswith("\\frac") else f'<math xmlns="m" display="{"block" if d else "inline"}">'
                    f"<mi>{f[-1]}</mi></math>" for f, d in formulas]
        hy.apply_math([p, h, bad], [toc], convert)
        self.assertEqual(sorted(set(asked)), [("\\frac{a}{", True), ("\\nabla L", False), ("x^2", False)])
        self.assertEqual(p.html, 'Пусть <math xmlns="m" display="inline"><mi>2</mi></math> растет.')
        self.assertIn('<mi>L</mi>', h.html)
        self.assertEqual(h.text, "Градиент L", "the plain title (book navigation) has the formula's letters")
        self.assertIn('<mi>L</mi>', toc.entries[0].html)
        self.assertEqual(bad.items[0], '<span class="tex">\\frac{a}{</span>', "a formula that fails stays readable")

    def test_marker_contents_without_layer(self):
        from pdf2epub import Block
        blocks = [Block("h", "СОДЕРЖАНИЕ", "СОДЕРЖАНИЕ", 1, page=1),
                  Block("table", rows=[["<b>ПРЕДИСЛОВИЕ</b>", "<b>15</b>"], ["Как читать", "17"],
                                       ["<b>ВВЕДЕНИЕ</b>", "<b>19</b>"], ["Почва", "21"]], page=1)]
        tocs = hy.place_tocs(blocks, [])
        self.assertEqual([e.title for e in tocs[0].entries], ["ПРЕДИСЛОВИЕ", "Как читать", "ВВЕДЕНИЕ", "Почва"])


class AlignmentTest(unittest.TestCase):
    @staticmethod
    def page(rows):
        """A page of lines (left, right, text), 11 pt, one under another."""
        from pdf2epub import Line, Page, Piece
        page = Page(16, 480, 640)
        for i, (left, right, text) in enumerate(rows):
            page.lines.append(Line([Piece(60 + 14 * i, left, right - left, 11, 11.0, [(text, False, False)])], 16))
        return page

    def test_signature_under_a_quote_goes_right(self):
        from pdf2epub import Block
        page = self.page([(55, 440, "Рынки технологий подобны реке, где отдельные участки движутся быстрее"),
                          (40, 440, "других. Хала сделала математику увлекательной для широкого круга"),
                          (40, 300, "участников будущего!"),
                          (330, 440, "— Мила Фенвик,"),
                          (180, 440, "руководитель группы по аналитике рисков"),
                          (260, 440, "банк Тихие Реки"),
                          (55, 440, "Книги по искусственному интеллекту обычно представляют собой либо"),
                          (40, 250, "рукописи для специалистов.")])
        quote = Block("p", "Рынки ...", "Рынки технологий подобны реке, где отдельные участки движутся быстрее "
                      "других. Хала сделала математику увлекательной для широкого круга участников будущего!", page=16)
        sign = Block("p", "— <i>Мила Фенвик,<br/>руководитель...</i>",
                     "— Мила Фенвик, руководитель группы по аналитике рисков банк Тихие Реки", page=16)
        after = Block("p", "Книги ...", "Книги по искусственному интеллекту обычно представляют собой либо "
                      "рукописи для специалистов.", page=16)
        hy.align_paragraphs([Block("page", level=16, page=16), quote, sign, after], [page], 11.0)
        self.assertEqual([quote.align, sign.align, after.align], ["", "right", ""])

    def test_title_page_set_at_the_right(self):
        """A title page: the heading, a subtitle whose first line is the widest, the author, all
        ending at the right edge."""
        from pdf2epub import Block
        page = self.page([(181, 398, "Тихие реки"),
                          (96, 397, "Как вода находит дорогу через камни и"),
                          (237, 396, "почему она всегда права"),
                          (311, 394, "МилаФенвик")])          # the text layer glued the words
        page.number = 16
        head = Block("h", "<b>Тихие реки</b>", "Тихие реки", 1, page=16)
        sub = Block("p", "<i>...</i>", "Как вода находит дорогу через камни и почему она всегда права", page=16)
        author = Block("p", "<i>Мила Фенвик</i>", "Мила Фенвик", page=16)
        hy.align_paragraphs([head, sub, author], [page], 11.0)
        self.assertEqual([head.align, sub.align, author.align], ["right", "right", "right"])

    def test_justified_paragraph_is_not_right(self):
        from pdf2epub import Block
        page = self.page([(55, 440, "Рынки технологий подобны реке, где отдельные участки движутся"),
                          (40, 440, "быстрее других. Хала сделала математику увлекательной для всех,"),
                          (40, 440, "и это видно на каждой странице этой большой и полезной книги.")])
        b = Block("p", "...", "Рынки технологий подобны реке, где отдельные участки движутся быстрее других. "
                  "Хала сделала математику увлекательной для всех, и это видно на каждой странице этой "
                  "большой и полезной книги.", page=16)
        hy.align_paragraphs([b], [page], 11.0)
        self.assertEqual(b.align, "")

    def test_dedication_page_centred_with_signatures_at_the_right(self):
        """A dedication: centred lines, each signature ending a little past the widest of them."""
        from pdf2epub import Block
        page = self.page([(75, 408, "Старому маяку на мысе Ветров, который светил нам в долгие зимы"),
                          (185, 297, "и ни разу не погас."),
                          (326, 402, "Мила Фенвик"),
                          (99, 386, "Лодочнику Тимофею, научившему меня читать реку"),
                          (109, 373, "по цвету воды и по крику чаек."),
                          (301, 402, "Хала Нельсон")])
        first = Block("p", "...", "Старому маяку на мысе Ветров, который светил нам в долгие зимы "
                      "и ни разу не погас.", page=16)
        sign1 = Block("p", "<i>Мила Фенвик</i>", "Мила Фенвик", page=16)
        second = Block("p", "...", "Лодочнику Тимофею, научившему меня читать реку по цвету воды "
                       "и по крику чаек.", page=16)
        sign2 = Block("p", "<i>Хала Нельсон</i>", "Хала Нельсон", page=16)
        hy.align_paragraphs([first, sign1, second, sign2], [page], 11.0)
        self.assertEqual([first.align, sign1.align, second.align, sign2.align],
                         ["center", "right", "center", "right"])

    def test_title_page_centred(self):
        from pdf2epub import Block
        page = self.page([(150, 365, "ТИХИЕ РЕКИ"),
                          (184, 328, "Как вода находит дорогу"),
                          (120, 389, "через камни, пороги и старые мельницы"),
                          (201, 312, "Мила Фенвик"),
                          (207, 303, "Северная Пристань"),
                          (228, 284, "2016")])
        head = Block("h", "ТИХИЕ РЕКИ", "ТИХИЕ РЕКИ", 1, page=16)
        sub = Block("p", "...<br/>...", "Как вода находит дорогу через камни, пороги и старые мельницы", page=16)
        author = Block("p", "Мила Фенвик", "Мила Фенвик", page=16)
        place = Block("p", "...<br/>2016", "Северная Пристань 2016", page=16)
        hy.align_paragraphs([head, sub, author, place], [page], 11.0)
        self.assertEqual([sub.align, author.align, place.align], ["center", "center", "center"])

    def test_two_nearly_full_centred_lines(self):
        """A subtitle under a wide title: both its lines short by a little on both sides."""
        from pdf2epub import Block
        page = self.page([(99, 389, "ТИХИЕ РЕКИ И СТАРЫЕ МЕЛЬНИЦЫ"),
                          (98, 386, "Как вода находит дорогу через камни"),
                          (107, 375, "и почему она всегда бывает права")])
        sub = Block("p", "...<br/>...", "Как вода находит дорогу через камни и почему она всегда бывает права",
                    page=16)
        hy.align_paragraphs([sub], [page], 11.0)
        self.assertEqual(sub.align, "center")

    def test_paragraph_with_first_line_indent_is_not_centred(self):
        from pdf2epub import Block
        page = self.page([(55, 440, "Рынки технологий подобны реке, где отдельные участки движутся"),
                          (40, 440, "быстрее других. Хала сделала математику увлекательной для всех,"),
                          (40, 300, "и это видно на каждой странице."),
                          (57, 420, "Короткий абзац из одной строки, почти во всю ширину.")])
        a = Block("p", "...", "Рынки технологий подобны реке, где отдельные участки движутся быстрее других. "
                  "Хала сделала математику увлекательной для всех, и это видно на каждой странице.", page=16)
        b = Block("p", "...", "Короткий абзац из одной строки, почти во всю ширину.", page=16)
        hy.align_paragraphs([a, b], [page], 11.0)
        self.assertEqual([a.align, b.align], ["", ""])

    def test_no_text_layer_changes_nothing(self):
        from pdf2epub import Block, Page
        b = Block("p", "Текст", "Текст", page=1)
        hy.align_paragraphs([b], [Page(1, 480, 640)], 11.0)
        self.assertEqual(b.align, "")


class LayerTextTest(unittest.TestCase):
    @staticmethod
    def page(rows):
        """A page of lines, each a list of (left, right, size, text) pieces, one under another."""
        from pdf2epub import Line, Page, Piece
        page = Page(30, 480, 640)
        for i, row in enumerate(rows):
            page.lines.append(Line([Piece(100 + 13 * i, left, right - left, size, size, [(text, False, False)])
                                    for left, right, size, text in row], 30))
        return page

    def test_box_beside_a_narrow_column_comes_after_it(self):
        """A box set beside the text, in a smaller type: the text layer has each line of the column and
        of the box as one line; the column is read first, then the box. A justified line's last piece
        takes its stretched space along, ending close to the box."""
        page = self.page([[(65, 420, 12, "Река течёт к морю, и её путь виден издалека.")],
                          [(65, 223, 12, "Старый лодочник знал"), (250, 396, 10, "Полезная подсказка")],
                          [(65, 243, 12, "каждый порог и каж-"), (250, 396, 10, "Смотрите на цвет во-")],
                          [(65, 223, 12, "дую мель на ней."), (250, 396, 10, "ды перед порогом.")],
                          [(250, 396, 10, "Тёмная вода глубже.")],
                          [(65, 223, 12, "Так он и плавал.")],
                          [(65, 420, 12, "Весной вода поднималась до самых мельниц.")]])
        self.assertEqual(hy.layer_text(page),
                         "Река течёт к морю, и её путь виден издалека. Старый лодочник знал каждый порог и каж- "
                         "дую мель на ней. Так он и плавал. Полезная подсказка Смотрите на цвет во- ды перед порогом. Тёмная вода "
                         "глубже. Весной вода поднималась до самых мельниц.")

    def test_table_rows_stay_rows(self):
        page = self.page([[(65, 120, 10, "Утро"), (250, 300, 10, "Чай")],
                          [(65, 120, 10, "Вечер"), (250, 300, 10, "Молоко")]])
        self.assertEqual(hy.layer_text(page), "Утро Чай Вечер Молоко")


class FrontPageBreaksTest(unittest.TestCase):
    def test_title_pages_each_on_a_page_of_their_own(self):
        from pdf2epub import Block
        P = lambda n: Block("page", level=n, page=n)
        dedication = Block("p", "Маяку.", "Маяку.", page=2, align="center")
        sign = Block("p", "Мила Фенвик", "Мила Фенвик", page=2, align="right")
        title = Block("h", "ТИХИЕ РЕКИ", "ТИХИЕ РЕКИ", 1, page=3)
        place = Block("p", "Северная Пристань", "Северная Пристань", page=3, align="center")
        imprint = Block("p", "УДК 159.0", "УДК 159.0", page=4)
        note = Block("p", "Аннотация.", "Аннотация.", page=4)
        preface = Block("h", "Предисловие", "Предисловие", 1, page=5)
        text = Block("p", "Текст.", "Текст.", page=5)
        more = Block("p", "Ещё абзац.", "Ещё абзац.", page=6)
        later = Block("p", "Подпись", "Подпись", page=hy.FRONT_PAGES + 1, align="center")
        hy.front_page_breaks([P(2), dedication, sign, P(3), title, place, P(4), imprint, note,
                              P(5), preface, text, P(6), more, P(hy.FRONT_PAGES + 1), later])
        self.assertEqual([b.new_page for b in (dedication, sign, title, place, imprint, note, preface, text, more, later)],
                         [True, False, True, False, True, False, False, False, False, False],
                         "a title page, a dedication and the page after them start a page; "
                         "the preface's own pages and the body of the book don't")


class PageSpanTest(unittest.TestCase):
    def test_spans(self):
        self.assertEqual(hy.page_span([7]), "7")
        self.assertEqual(hy.page_span([5, 6, 7, 8]), "5–8")
        self.assertEqual(hy.page_span([164, 165, 443, 444]), "164–165, 443–444")
        self.assertEqual(hy.page_span([3, 9, 10, 11, 20]), "3, 9–11, 20")


class PageNoteTest(unittest.TestCase):
    def test_notes(self):
        self.assertEqual(hy.page_note("accurate", {"fixed_words": 0, "inserted_blocks": 0, "coverage": 1.0}, False), "ok")
        self.assertEqual(hy.page_note("spliced", {"fixed_words": 2, "inserted_blocks": 1, "coverage": 0.98}, True),
                         "read twice, 2 words fixed, 1 missing piece put back")
        self.assertEqual(hy.page_note("accurate", {"fixed_words": 1, "inserted_blocks": 0, "coverage": 0.79}, False),
                         "1 word fixed, ⚠️ 79% read, check it")
        self.assertEqual(hy.page_note("fast", {"reason": "accurate repeated itself"}, True),
                         "⚠️ fast reading used (accurate repeated itself)")
        self.assertEqual(hy.page_note("empty", {}, False), "empty page")
        self.assertEqual(hy.page_note("accurate", {"loop_cut": True, "coverage": 1.0}, False),
                         "a recognition loop cut out")
        self.assertEqual(hy.page_note("accurate", {"vectors": 3, "coverage": 1.0}, False), "3 vector arrows put back")

    def test_short_time(self):
        self.assertEqual([hy._short(s) for s in (0, 7.4, 59.6, 61, 3725)], ["0:00", "0:07", "1:00", "1:01", "1:02:05"])


class TimeTest(unittest.TestCase):
    def test_duration(self):
        import pdf2epub
        self.assertEqual(pdf2epub.duration(9.4), "9 s")
        self.assertEqual(pdf2epub.duration(12 * 60 + 3), "12 min 3 s")
        self.assertEqual(pdf2epub.duration(7 * 3600 + 35 * 60 + 5), "7 h 35 min 5 s")
        self.assertEqual(pdf2epub.duration(3600), "1 h 0 min 0 s")

    def test_time_left_counts_only_recognised_pages(self):
        self.assertEqual(hy.time_left(elapsed=240, recognised=2, remaining=3), 360)
        self.assertIsNone(hy.time_left(elapsed=0.1, recognised=0, remaining=5))


if __name__ == "__main__":
    unittest.main()


class DrawnTableTest(unittest.TestCase):
    """A drawing Marker reads as a table (a chart with labels outside its grid, a form, the labels of
    a diagram) is cut out of the page as a picture; real tables stay tables."""
    ABOVE = "This paragraph above the drawing is long enough to be ordinary running text of the book page"
    BELOW = "This paragraph below the drawing is long enough to be ordinary running text of the book too"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def pdf(self, drawing: bytes, texts) -> Path:
        """One page: the two paragraphs, a drawing (PDF operators) and texts [(x, y, text)]."""
        ops = [b"BT /F1 11 Tf 72 700 Td (%s) Tj ET" % self.ABOVE.encode(),
               b"BT /F1 11 Tf 72 380 Td (%s) Tj ET" % self.BELOW.encode(), drawing]
        ops += [b"BT /F1 11 Tf %d %d Td (%s) Tj ET" % (x, y, t.encode()) for x, y, t in texts]
        data = b"\n".join(ops)
        objs = [b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream",
                b"<< /Type /Page /Parent 4 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 1 0 R >> >>"
                b" /Contents 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>", b"<< /Type /Catalog /Pages 4 0 R >>"]
        out, offs = b"%PDF-1.4\n", []
        for i, o in enumerate(objs, 1):
            offs.append(len(out))
            out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
        x = len(out)
        out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offs)
        out += b"trailer\n<< /Size 6 /Root 5 0 R >>\nstartxref\n%d\n%%%%EOF\n" % x
        path = self.tmp / "book.pdf"
        path.write_bytes(out)
        return path

    def run_it(self, pdf, blocks, fast=()):
        from pdf2epub import read_text
        page = read_text(pdf, self.tmp)[0]
        return hy.drawn_tables(blocks, list(fast), page, pdf, self.tmp / "images")

    @staticmethod
    def size(png: str) -> tuple[int, int]:
        data = Path(png).read_bytes()
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")

    def para(self, text):
        from pdf2epub import Block
        return Block("p", text, text, page=1)

    def table(self, rows):
        from pdf2epub import Block
        return Block("table", rows=rows, text=" ".join(c for r in rows for c in r), page=1)

    # a box 300 x 120 pt with four labels in it
    BOX = b"0 0 0 RG 1 w 100 520 300 120 re S 250 520 m 250 640 l S 100 580 m 400 580 l S"
    LABELS = [(120, 610, "Urgent important"), (270, 610, "Urgent minor"),
              (120, 550, "Later important"), (270, 550, "Later minor")]

    def test_table_read_two_ways_is_cut_out_with_its_frame(self):
        pdf = self.pdf(self.BOX, self.LABELS)
        acc = self.table([["Urgent important", "Urgent minor"], ["Later important", "Later minor"]])
        fast = self.table([["", "Urgent important", "Urgent minor"], ["Later", "", ""], ["", "important", "Later minor"]])
        above, below = self.para(self.ABOVE), self.para(self.BELOW)
        out = self.run_it(pdf, [above, acc, below], [above, fast, below])
        self.assertEqual([b.kind for b in out], ["p", "img", "p"])
        w, h = self.size(out[1].src)
        # the frame (300 x 120 pt) and a little air, at 200 dpi: not the paragraphs around it
        self.assertTrue(300 * 200 / 72 <= w <= 320 * 200 / 72, w)
        self.assertTrue(120 * 200 / 72 <= h <= 140 * 200 / 72, h)

    def test_table_read_the_same_both_ways_stays(self):
        pdf = self.pdf(self.BOX, self.LABELS)
        rows = [["Urgent important", "Urgent minor"], ["Later important", "Later minor"]]
        above, below = self.para(self.ABOVE), self.para(self.BELOW)
        out = self.run_it(pdf, [above, self.table(rows), below], [above, self.table(rows), below])
        self.assertEqual([b.kind for b in out], ["p", "table", "p"])

    def test_form_to_fill_in_is_cut_out_with_its_title(self):
        from pdf2epub import Block
        pdf = self.pdf(self.BOX, [(150, 625, "Report sheet"), (120, 590, "Name"), (120, 530, "Behaviour")])
        title = Block("h", "Report sheet", "Report sheet", 2, page=1)
        form = self.table([["Name", "", "", ""], ["Behaviour", "", "", ""], ["", "", "", ""]])
        out = self.run_it(pdf, [self.para(self.ABOVE), title, form, self.para(self.BELOW)])
        self.assertEqual([b.kind for b in out], ["p", "img", "p"])

    def test_labels_of_a_diagram_and_marker_picture_become_one_picture(self):
        from pdf2epub import Block
        # boxes with labels at the top, arrows down to an oval with a word no block has, a caption
        drawing = self.BOX + b" 250 520 m 250 470 l S 150 430 200 40 re S"
        pdf = self.pdf(drawing, self.LABELS[:2] + [(220, 445, "Outcome"), (100, 405, "Figure 1 The steps")])
        labels = self.table([["Urgent", "Urgent"], ["important", "minor"]])
        marker = Block("img", src="/marker/cut.jpg", page=1)
        caption = self.para("Figure 1 The steps")
        out = self.run_it(pdf, [self.para(self.ABOVE), labels, marker, caption, self.para(self.BELOW)])
        self.assertEqual([b.kind for b in out], ["p", "img", "p", "p"])
        self.assertNotEqual(out[1].src, "/marker/cut.jpg")
        self.assertEqual(out[2].text, "Figure 1 The steps")              # the caption stays text
        w, h = self.size(out[1].src)
        self.assertTrue(h >= (640 - 430) * 200 / 72, h)                  # down to the oval

    def test_contents_table_stays(self):
        pdf = self.pdf(self.BOX, [(120, 610, "Chapter one 5"), (120, 550, "Chapter two 9")])
        rows = [["Chapter one", "5"], ["Chapter two", "9"]]
        out = self.run_it(pdf, [self.para(self.ABOVE), self.table(rows), self.para(self.BELOW)],
                          [self.table([["Chapter one 5"], ["Chapter two 9"]])])
        self.assertEqual([b.kind for b in out], ["p", "table", "p"])
