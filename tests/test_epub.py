"""Tests for writing the EPUB: lists, tables, generator mark, headings made of parts."""

import contextlib
import io
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pdf2epub  # noqa: E402
from pdf2epub import Block, check_epub, split_chapters, write_epub  # noqa: E402
from pdf2epub_parts.markup import merge_heading_runs  # noqa: E402


def write(blocks, generator="pdf2epub hybrid"):
    tmp = tempfile.TemporaryDirectory()
    out = Path(tmp.name) / "book.epub"
    chapters = split_chapters(blocks, "Book")
    write_epub(out, "Book", "Author", "ru", chapters, None, {}, [], None, generator=generator)
    with zipfile.ZipFile(out) as zf:
        pages = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
        opf = zf.read("OEBPS/content.opf").decode()
    check_epub(out)
    tmp.cleanup()
    return pages, opf


class EpubTest(unittest.TestCase):
    def test_list_and_table_render(self):
        blocks = [Block("h", "Глава", "Глава", 1, page=1),
                  Block("list", items=["☐ Крепкие ветки", "☐ <b>Цветение</b>"], page=1),
                  Block("table", rows=[["Утро", "<b>Да</b>"], ["Вечер", "Нет"]], page=1)]
        pages, _ = write(blocks)
        self.assertIn('<ul class="list"><li>☐ Крепкие ветки</li><li>☐ <b>Цветение</b></li></ul>', pages)
        self.assertIn("<td>Утро</td><td><b>Да</b></td>", pages)

    def test_justified_text_is_hyphenated(self):
        import pdf2epub
        rule = re.search(r"\np \{([^}]*)\}", pdf2epub.CSS).group(1)
        self.assertIn("text-align: justify", rule)
        for prop in ("hyphens: auto", "-webkit-hyphens: auto", "adobe-hyphenate: auto"):
            self.assertIn(prop, rule, "even word spacing needs hyphenation")
        self.assertNotIn("hyphens", re.search(r"\nh1, h2, h3 \{([^}]*)\}", pdf2epub.CSS).group(1))
        self.assertIn("hyphens: manual", re.search(r"div.toc p \{([^}]*)\}", pdf2epub.CSS).group(1),
                      "contents lines are not hyphenated")

    def test_right_aligned_paragraph(self):
        pages, _ = write([Block("h", "Отзывы", "Отзывы", 1), Block("p", "Текст отзыва.", "Текст отзыва."),
                          Block("p", "— <i>Мила Фенвик</i>", "— Мила Фенвик", align="right")])
        self.assertIn('<p class="right">— <i>Мила Фенвик</i></p>', pages)
        self.assertIn("<p>Текст отзыва.</p>", pages)
        pages, _ = write([Block("h", "Тихие реки", "Тихие реки", 1, align="right"), Block("p", "Текст.", "Текст.")])
        self.assertRegex(pages, r'<h1 id="[^"]+" class="right">Тихие реки</h1>')

    def test_new_page(self):
        import pdf2epub
        pages, _ = write([Block("p", "Маяку на мысе Ветров.", "Маяку на мысе Ветров.", align="center"),
                          Block("p", "Северная Пристань", "Северная Пристань", align="center", new_page=True),
                          Block("h", "Тихие реки", "Тихие реки", 2, new_page=True)])
        self.assertIn('<p class="center newpage">Северная Пристань</p>', pages)
        self.assertRegex(pages, r'<h2 id="[^"]+" class="newpage">Тихие реки</h2>')
        for rule in (re.search(r"\n\.newpage \{([^}]*)\}", pdf2epub.CSS).group(1),
                     re.search(r"\nh1 \{([^}]*)\}", pdf2epub.CSS).group(1)):
            # e-book readers break pages; a reader laying the chapter out in columns (epub.js in a
            # browser) breaks only on a column break, written after the page one
            self.assertRegex(rule, r"page-break-before: always;\s*-webkit-column-break-before: always")

    def test_generator_meta(self):
        _, opf = write([Block("p", "Текст", "Текст", page=1)])
        self.assertIn('<meta name="generator" content="pdf2epub hybrid"/>', opf)
        _, opf = write([Block("p", "Текст", "Текст", page=1)], generator="pdf2epub quick")
        self.assertIn('content="pdf2epub quick"', opf)


class HeadingRunsTest(unittest.TestCase):
    def test_heading_runs(self):
        blocks = [Block("h", "ШАГ", "ШАГ", 1, page=38), Block("h", "1", "1", 2, page=38),
                  Block("h", "ПОЛИВАЙТЕ САД ПО УТРАМ", "ПОЛИВАЙТЕ САД ПО УТРАМ", 1, page=38),
                  Block("p", "Текст", "Текст", page=38)]
        out = merge_heading_runs(blocks)
        self.assertEqual([b.kind for b in out], ["h", "p"])
        self.assertEqual(out[0].text, "ШАГ 1. ПОЛИВАЙТЕ САД ПО УТРАМ")
        self.assertEqual(out[0].html, "ШАГ 1<br/>ПОЛИВАЙТЕ САД ПО УТРАМ")
        self.assertEqual(out[0].level, 1)

    def test_separate_headings_stay(self):
        blocks = [Block("h", "ПРЕДИСЛОВИЕ", "ПРЕДИСЛОВИЕ", 1, page=15),
                  Block("h", "Как читать этот справочник", "Как читать этот справочник", 2, page=15)]
        self.assertEqual(len(merge_heading_runs(blocks)), 2)


class ProgressTest(unittest.TestCase):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    def test_live_line_on_a_terminal(self):
        out = self.Tty()
        progress = pdf2epub.Progress(out)
        progress.status("🔍 reading pages 1–4 · 0:00:05…")
        progress("📄 page 1/4 · ok")
        progress.status("")
        self.assertEqual(out.getvalue(), "   🔍 reading pages 1–4 · 0:00:05…\r\033[K   📄 page 1/4 · ok\n")

    def test_no_live_line_in_a_log_file(self):
        out = io.StringIO()
        progress = pdf2epub.Progress(out)
        progress.status("🔍 reading pages 1–4 · 0:00:05…")
        progress("📄 page 1/4 · ok")
        self.assertEqual(out.getvalue(), "   📄 page 1/4 · ok\n")


class LayerContentsTest(unittest.TestCase):
    @staticmethod
    def page(number, rows):
        """A contents page whose every line is one piece of text, dot leaders and page number included."""
        page = pdf2epub.Page(number, 480, 640)
        for i, (left, text, *size) in enumerate(rows):
            size = size[0] if size else 11.0
            piece = pdf2epub.Piece(40 + 14 * i, left, 400 - left, 11, size, [(text, False, False)])
            page.lines.append(pdf2epub.Line([piece], number))
        return page

    def test_one_piece_lines_with_dot_leaders(self):
        page = self.page(6, [(200, "Содержание", 28.0), (34, "https://example.org/watermark", 7.0),
                             (41, "Отзывы о книге .............................. 15"),
                             (41, "Введение ......................................... 17"),
                             (55, "Почему я написала эту книгу ...................... 17"),
                             (55, "Кому предназначена книга ......................... 19"),
                             (41, "ГЛАВА 1. Почему так важно изучать математику"),
                             (41, "искусственного интеллекта? ....................... 33"),
                             (55, "Вперед, к математике ............................. 35"),
                             (55, "Случайные леса ................................... 13 7"),
                             (55, "Кластеризация ..................................... 138"),
                             (55, "Случайные величины ........................., 140")])
        tocs = pdf2epub.find_tocs([page], 11.0)
        self.assertEqual(len(tocs), 1)
        self.assertEqual(tocs[0].title, "Содержание", "the big line above, not the small one")
        entries = tocs[0].entries
        self.assertEqual([e.title for e in entries],
                         ["Отзывы о книге", "Введение", "Почему я написала эту книгу", "Кому предназначена книга",
                          "ГЛАВА 1. Почему так важно изучать математику искусственного интеллекта?",
                          "Вперед, к математике", "Случайные леса", "Кластеризация", "Случайные величины"])
        self.assertEqual([e.number for e in entries], [15, 17, 17, 19, 33, 35, 137, 138, 140], "13 7 is 137")
        self.assertEqual([e.level for e in entries], [1, 1, 2, 2, 1, 2, 2, 2, 2])

    def test_parts_hanging_numbers_and_spaced_leaders(self):
        """Contents set with dot leaders spaced out (". . ."), the page number a piece of its own, chapter
        numbers hanging in the margin in big type and parts with a title between the chapters."""
        page = pdf2epub.Page(6, 480, 640)
        dots = " . . . . . . . . . . . . . . . . . "

        def line(top, *pieces, bold=False):
            page.lines.append(pdf2epub.Line([pdf2epub.Piece(top, left, width, size + 1, size, [(text, bold, False)])
                                             for left, width, size, text in pieces], 6))

        line(71, (188, 100, 16.0, "ОГЛАВЛЕНИЕ"))
        line(228, (99, 260, 11.0, "Предисловие" + dots), (380, 5, 11.0, "7"))
        line(252, (99, 260, 11.0, "От автора" + dots), (375, 11, 11.0, "10"))
        line(305, (219, 50, 16.0, "Часть I"), bold=True)
        line(326, (210, 70, 12.0, "Начало пути"), bold=True)
        line(344, (82, 8, 18.0, "1"), (91, 260, 11.0, "  Как читать реку по цвету воды"))
        line(366, (99, 260, 11.0, "и по крику чаек" + dots), (375, 11, 11.0, "21"))
        line(382, (82, 8, 18.0, "2"), (91, 260, 11.0, "  Лодка и вёсла" + dots), (375, 11, 11.0, "39"))
        line(457, (217, 50, 16.0, "Часть II"), bold=True)
        line(478, (91, 300, 12.0, "Пороги, мели и старые мельницы,"), bold=True)
        line(491, (96, 290, 12.0, "которые встречаются на пути"), bold=True)
        line(509, (82, 8, 18.0, "3"), (91, 260, 11.0, "   Первый порог" + dots), (375, 11, 11.0, "83"))
        line(534, (82, 8, 18.0, "4"), (91, 260, 11.0, "   Ночь у мельницы" + dots), (375, 16, 11.0, "118"))
        line(643, (239, 6, 16.0, "5"))
        tocs = pdf2epub.find_tocs([page], 11.0)
        self.assertEqual(len(tocs), 1)
        self.assertEqual(tocs[0].title, "ОГЛАВЛЕНИЕ")
        entries = tocs[0].entries
        self.assertEqual([e.title for e in entries],
                         ["Предисловие", "От автора", "Часть I. Начало пути",
                          "1 Как читать реку по цвету воды и по крику чаек", "2 Лодка и вёсла",
                          "Часть II. Пороги, мели и старые мельницы, которые встречаются на пути",
                          "3 Первый порог", "4 Ночь у мельницы"])
        self.assertEqual([e.part for e in entries], [False, False, True, False, False, True, False, False])
        self.assertEqual(entries[2].html, "Часть I<br/>Начало пути", "as the book sets it")
        self.assertEqual([e.number for e in entries], [7, 10, 21, 21, 39, 83, 83, 118],
                         "a part leads to its first chapter's page")
        self.assertEqual([e.level for e in entries], [1] * 8, "a chapter number in the margin is no indent")

    def test_part_leads_to_its_own_page(self):
        """A part's title in the contents has its first chapter's page number; its own page comes before."""
        from pdf2epub import Block, Toc, TocEntry
        part = Block("h", "Часть I<br/>НАЧАЛО ПУТИ", "Часть I НАЧАЛО ПУТИ", 1, page=20)
        text = Block("p", "Река течёт к морю.", "Река течёт к морю.", page=20)
        chapter = Block("h", "1 Как читать реку", "1 Как читать реку", 1, page=22)
        toc = Toc("ОГЛАВЛЕНИЕ", [TocEntry("Часть I. Начало пути", 21, 0, 6, part=True),
                                 TocEntry("1 Как читать реку", 21, 0, 6)], [6])
        pdf2epub.anchor_tocs([Block("page", level=20, page=20), part, text, Block("page", level=22, page=22), chapter],
                             [toc], 1)
        self.assertEqual([e.anchor for e in toc.entries], [part.anchor, chapter.anchor])
        self.assertNotEqual(part.anchor, chapter.anchor)

    def test_parts_do_not_vote_for_the_page_offset(self):
        """A part's page number in the contents is its first chapter's, not its own page."""
        from pdf2epub import Block, Toc, TocEntry
        blocks = [Block("h", "", "Часть I НАЧАЛО ПУТИ", 1, page=20), Block("h", "", "КАК ЧИТАТЬ РЕКУ", 2, page=22),
                  Block("h", "", "Часть II ПОРОГИ И МЕЛИ", 1, page=82), Block("h", "", "ПЕРВЫЙ ПОРОГ", 2, page=84)]
        toc = Toc("ОГЛАВЛЕНИЕ", [TocEntry("Часть I. Начало пути", 21, 0, 6, part=True),
                                 TocEntry("1 Как читать реку", 21, 0, 6),
                                 TocEntry("Часть II. Пороги и мели", 83, 0, 6, part=True),
                                 TocEntry("3 Первый порог", 83, 0, 6)], [6])
        self.assertEqual(pdf2epub.page_offset([], [toc], blocks), 1)

    def test_ordinary_text_with_numbers_is_not_contents(self):
        page = self.page(6, [(41, "В 1990 году сад занимал 12"), (41, "гектаров, а в 2000 уже 15"),
                             (41, "и рос дальше еще лет 20"), (41, "пока не достиг 30"), (41, "а потом 45")])
        self.assertEqual(pdf2epub.find_tocs([page], 11.0), [])


class GuessMetaTest(unittest.TestCase):
    ARGS = type("Args", (), {"title": None, "author": None})()

    def guess(self, name, text, info=None):
        return pdf2epub.guess_meta(Path(name), info or {}, self.ARGS, text)

    def test_author_at_the_end_of_the_file_name(self):
        text = "ТИХИЕ РЕКИ\n12 ПРИНЦИПОВ\n  М И Л А  Ф. Ф Е Н В И К\nИздательство"
        self.assertEqual(self.guess("Тихие реки 12 принципов Мила Ф Фенвик.pdf", text),
                         ("Тихие реки 12 принципов", "Мила Ф Фенвик"))

    def test_author_at_the_start_of_the_file_name(self):
        self.assertEqual(self.guess("Mila_Fenwick_Quiet_rivers.pdf", "Quiet Rivers\nMila Fenwick\n"),
                         ("Quiet rivers", "Mila Fenwick"))

    def test_a_file_name_alone_is_not_offered_as_the_title(self):
        """Enter took "Quiet_rivers_01" for the title: a name with nothing else found is not offered
        (Tab still puts it in, see BookMetaTest)."""
        self.assertEqual(self.guess("Python Crash Course.pdf", "Python Crash Course\nby Mila Fenwick"), ("", ""))
        self.assertEqual(self.guess("Тихие реки Мила Фенвик.pdf", ""), ("", ""),
                         "no text to check by (a scan): don't guess")

    def test_dash_and_properties_still_win(self):
        self.assertEqual(self.guess("Мила Фенвик - Тихие реки.pdf", "Мила Фенвик"), ("Тихие реки", "Мила Фенвик"))
        self.assertEqual(self.guess("x.pdf", "Ян Тук", {"Title": "Тихие реки", "Author": "Мила Фенвик"}),
                         ("Тихие реки", "Мила Фенвик"))


class AskTest(unittest.TestCase):
    def test_tab_puts_the_suggestion_in_to_edit(self):
        complete = pdf2epub.tab_completer("Воспитание ребенка с СДВГ")
        self.assertEqual(complete("", 0), "Воспитание ребенка с СДВГ")
        self.assertEqual(complete("Воспит", 0), "Воспитание ребенка с СДВГ")
        self.assertIsNone(complete("", 1), "one suggestion only")
        self.assertIsNone(complete("Другое", 0))

    def test_enter_keeps_the_suggestion(self):
        with mock.patch("builtins.input", return_value=""), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(pdf2epub.ask("Title", "Тихие реки"), "Тихие реки")
        self.assertIn("Title: «Тихие реки» found — Enter keeps it; or type another and press Enter", out.getvalue())
        with mock.patch("builtins.input", return_value=" Тихие реки, том 2 "), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pdf2epub.ask("Title", "Тихие реки"), "Тихие реки, том 2")

    def test_nothing_found_says_what_to_press(self):
        answers = ["", "  ", "Тихие реки"]
        with mock.patch("builtins.input", side_effect=lambda _: answers.pop(0)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(pdf2epub.ask("Title", "", tab="Tihie reki 01"), "Тихие реки")
        text = out.getvalue()
        self.assertIn("Title: not found — type the title and press Enter (Tab puts the file name in, to edit)", text)
        self.assertEqual(text.count("The title can't be empty: type it and press Enter"), 2)


class BookMetaTest(unittest.TestCase):
    def meta(self, answers, tty=True, saved=None, other_pdf=False, name="Мила Фенвик - Тихие реки.pdf", **args):
        from test_hybrid import make_pdf
        import pdf2epub_parts.hybrid as hy
        with tempfile.TemporaryDirectory() as tmp:
            ns = type("Args", (), {"title": None, "author": None, "yes": False, "out": Path(tmp), **args})()
            pdf = make_pdf(Path(tmp) / name)
            if saved:                                   # a reading of this book was stopped
                work = hy.work_dir(pdf, Path(tmp))
                work.mkdir(parents=True)
                hy.save_meta(work, "another" if other_pdf else hy._sha256(pdf), *saved)
            asked = []

            def answer(prompt):
                asked.append(prompt)
                return answers.pop(0)
            with mock.patch("builtins.input", side_effect=answer), \
                    mock.patch.object(sys.stdin, "isatty", return_value=tty), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                title, author, _ = pdf2epub.book_meta(pdf, ns)
        self.out = out.getvalue()
        return title, author, asked

    def test_found_names_are_asked_too(self):
        """A guess can be wrong: the title and author found are offered, not taken silently."""
        title, author, asked = self.meta(["", "Мила Ф. Фенвик"])
        self.assertEqual((title, author), ("Тихие реки", "Мила Ф. Фенвик"))
        self.assertIn("Title: «Тихие реки» found — Enter keeps it", self.out)
        self.assertIn("Author: «Мила Фенвик» found — Enter keeps it", self.out)

    def test_not_asked(self):
        self.assertEqual(self.meta([], yes=True), ("Тихие реки", "Мила Фенвик", []))
        self.assertEqual(self.meta([], tty=False), ("Тихие реки", "Мила Фенвик", []))
        self.assertEqual(self.meta([], title="Т", author="А"), ("Т", "А", []))
        title, author, asked = self.meta([""], author="Ян Тук")
        self.assertEqual((title, author, len(asked)), ("Тихие реки", "Ян Тук", 1), "only what is not given")

    def test_going_on_is_not_asked_again(self):
        """A stopped book goes on with the title and author given at its start."""
        self.assertEqual(self.meta([], saved=("Реки", "М. Фенвик")), ("Реки", "М. Фенвик", []))
        self.assertEqual(self.meta([], saved=("Реки", "М. Фенвик"), title="Новое"), ("Новое", "М. Фенвик", []),
                         "--title still changes it")

    def test_never_empty(self):
        """Nothing found, Enter, or only spaces: asked again until something is typed. The bare
        file name is not the title (Enter took "Quiet_rivers_01" for it)."""
        title, author, asked = self.meta(["", "Тихие реки", "", "   ", "  Ян   Тук "], name="Tihie_reki_01.pdf")
        self.assertEqual((title, author), ("Тихие реки", "Ян Тук"))
        self.assertEqual(len(asked), 5, "the title asked twice, the author three times")
        self.assertIn("(Tab puts the file name in, to edit)", self.out)

    def test_no_author_and_nobody_to_ask(self):
        with self.assertRaisesRegex(RuntimeError, "--title"):
            self.meta([], yes=True, name="Тихие реки.pdf")
        with self.assertRaisesRegex(RuntimeError, "--author"):
            self.meta([], tty=False, name="Тихие реки.pdf", title="Тихие реки")

    def test_stopped_without_an_author_asks_for_it(self):
        title, author, asked = self.meta(["Мила Фенвик"], saved=("Реки", ""))
        self.assertEqual((title, author, len(asked)), ("Реки", "Мила Фенвик", 1))

    def test_empty_on_the_command_line(self):
        for arg in (["--title", " "], ["--author", ""]):
            with mock.patch.object(sys, "argv", ["pdf2epub.py", "x.pdf", *arg]), \
                    contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                pdf2epub.main()
            self.assertIn("can't be empty", err.getvalue())

    def test_another_pdf_under_the_same_name_is_asked(self):
        title, author, asked = self.meta(["", ""], saved=("Реки", "М. Фенвик"), other_pdf=True)
        self.assertEqual((title, author, len(asked)), ("Тихие реки", "Мила Фенвик", 2))


class MainTest(unittest.TestCase):
    def test_main_falls_back_to_quick(self):
        from test_hybrid import make_pdf
        with tempfile.TemporaryDirectory() as tmp:
            pdf = make_pdf(Path(tmp) / "book.pdf", y=400)  # mid-page: not a running header
            out_dir = Path(tmp) / "In"
            stdout = io.StringIO()
            with mock.patch("pdf2epub_parts.engine.ensure_engine", return_value=None), \
                    mock.patch.object(sys, "argv", ["pdf2epub.py", str(pdf), "--out", str(out_dir), "--yes", "--title", "A Quiet Harbour", "--author", "Jane Doe"]), \
                    contextlib.redirect_stdout(stdout):
                code = pdf2epub.main()
            self.assertEqual(code, 0, stdout.getvalue())
            self.assertIn("quick mode", stdout.getvalue())
            with zipfile.ZipFile(out_dir / "book.epub") as zf:
                self.assertIn('content="pdf2epub quick"', zf.read("OEBPS/content.opf").decode())

    def test_first_pages_go_to_preview(self):
        from test_hybrid import make_pdf
        with tempfile.TemporaryDirectory() as tmp:
            pdf = make_pdf(Path(tmp) / "book.pdf", y=400)
            out_dir = Path(tmp) / "In"
            out_dir.mkdir()
            (out_dir / "book.epub").write_bytes(b"the whole book, done before")
            stdout = io.StringIO()
            for _ in range(2):          # a trial is always made again
                with mock.patch("pdf2epub_parts.engine.ensure_engine", return_value=None), \
                        mock.patch.object(sys, "argv", ["pdf2epub.py", str(pdf), "--out", str(out_dir), "--yes", "--title", "A Quiet Harbour", "--author", "Jane Doe",
                                                        "--pages", "2"]), \
                        contextlib.redirect_stdout(stdout):
                    code = pdf2epub.main()
                self.assertEqual(code, 0, stdout.getvalue())
            self.assertEqual((out_dir / "book.epub").read_bytes(), b"the whole book, done before")
            trial = out_dir / "Preview" / "book.epub"
            check_epub(trial)
            with zipfile.ZipFile(trial) as zf:
                text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
            self.assertIn("Page 2 text", text)
            self.assertNotIn("Page 3 text", text)

    def test_chosen_pages_go_to_preview(self):
        from test_hybrid import make_pdf
        with tempfile.TemporaryDirectory() as tmp:
            pdf = make_pdf(Path(tmp) / "book.pdf", y=400)
            out_dir = Path(tmp) / "In"
            stdout = io.StringIO()
            with mock.patch("pdf2epub_parts.engine.ensure_engine", return_value=None), \
                    mock.patch.object(sys, "argv", ["pdf2epub.py", str(pdf), "--out", str(out_dir), "--yes", "--title", "A Quiet Harbour", "--author", "Jane Doe",
                                                    "--page", "2-3"]), \
                    contextlib.redirect_stdout(stdout):
                code = pdf2epub.main()
            self.assertEqual(code, 0, stdout.getvalue())
            with zipfile.ZipFile(out_dir / "Preview" / "book.epub") as zf:
                text = "".join(zf.read(n).decode() for n in zf.namelist() if n.endswith(".xhtml"))
            self.assertIn("Page 2 text", text)
            self.assertIn("Page 3 text", text)
            self.assertNotIn("Page 1 text", text)

    def test_page_list(self):
        self.assertEqual(pdf2epub.page_list("23"), {23})
        self.assertEqual(pdf2epub.page_list("20-22, 40"), {20, 21, 22, 40})
        for bad in ("", "abc", "0", "5-3", "1-"):
            with self.assertRaises(ValueError, msg=bad):
                pdf2epub.page_list(bad)

    def test_ctrl_c_explains_resume(self):
        from test_hybrid import make_pdf
        with tempfile.TemporaryDirectory() as tmp:
            pdf = make_pdf(Path(tmp) / "book.pdf", y=400)
            stdout = io.StringIO()
            with mock.patch("pdf2epub_parts.engine.ensure_engine", return_value=None), \
                    mock.patch.object(pdf2epub, "convert", side_effect=KeyboardInterrupt), \
                    mock.patch.object(sys, "argv", ["pdf2epub.py", str(pdf), "--out", str(Path(tmp) / "In"), "--yes", "--title", "A Quiet Harbour", "--author", "Jane Doe"]), \
                    contextlib.redirect_stdout(stdout):
                code = pdf2epub.main()
            self.assertEqual(code, 130)
            self.assertIn("run it again", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()


class SafeNameTest(unittest.TestCase):
    def test_fit_for_any_file_system(self):
        self.assertEqual(pdf2epub.safe_name("Обычная книга"), "Обычная книга", "a usual name stays")
        self.assertEqual(pdf2epub.safe_name('a:b*c?"<>|/\\'), "abc")
        self.assertEqual(pdf2epub.safe_name(" . точки . "), "точки")
        self.assertEqual(pdf2epub.safe_name("///"), "book")
        self.assertEqual(pdf2epub.safe_name("CON"), "_CON", "a name Windows keeps for itself")
        self.assertEqual(pdf2epub.safe_name("nul.part"), "_nul.part")
        long = pdf2epub.safe_name("Я" * 140)
        self.assertLessEqual(len(long.encode("utf-8")), pdf2epub.NAME_BYTES)
        self.assertLessEqual(len((long + " (draft).epub.part").encode("utf-8")), 255)
        self.assertEqual(long, "Я" * 100, "cut between letters, not inside one")
