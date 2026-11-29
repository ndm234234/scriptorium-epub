"""Tests for fix_cover.py: a cover page whose picture points outside the book."""

import io
import sys
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fix_cover  # noqa: E402

try:
    from PIL import Image
except ImportError:
    Image = None

CONTAINER = """<?xml version="1.0"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="id">test</dc:identifier>
    <dc:title>The Salt Road</dc:title>
    <dc:creator>Oskar Brandt</dc:creator>
    <meta name="cover" content="thumb"/>
  </metadata>
  <manifest>
    <item id="thumb" href="cover.jpg" media-type="image/jpeg"/>
    <item id="big" href="big.jpeg" media-type="image/jpeg"/>
    <item id="fig" href="fig.png" media-type="image/png"/>
    <item id="p1" href="p1.html" media-type="application/xhtml+xml"/>
    <item id="p2" href="p2.html" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="p1"/><itemref idref="p2"/></spine>
</package>"""

COVER_PAGE = """<html><body><div>
  <svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 60 90">
    <image width="60" height="90" xlink:href="{href}"></image>
  </svg>
</div></body></html>"""

TEXT_PAGE = '<html><body><p>Text</p><img src="fig.png"/></body></html>'


def picture(size, fmt="JPEG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "navy").save(buf, fmt)
    return buf.getvalue()


def book(path: Path, href: str, big=(60, 90), thumb=(25, 30)) -> None:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("OEBPS/content.opf", OPF)
        z.writestr("OEBPS/cover.jpg", picture(thumb))   # by default not in proportion: no size match
        z.writestr("OEBPS/big.jpeg", picture(big))
        z.writestr("OEBPS/fig.png", picture((60, 90), "PNG"))   # same size, but used on a page
        z.writestr("OEBPS/p1.html", COVER_PAGE.format(href=href))
        z.writestr("OEBPS/p2.html", TEXT_PAGE)


@unittest.skipIf(Image is None, "needs Pillow")
class BrokenCoverPageTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "b.epub"

    def tearDown(self):
        self.dir.cleanup()

    def plan(self):
        with zipfile.ZipFile(self.path) as zf:
            return fix_cover.plan_fix(zf, generate=False)

    def test_picture_outside_the_book_is_pointed_at_the_unused_one_of_its_size(self):
        book(self.path, "file:///tmp/SvgXlinkProcessor123.png")
        plan = self.plan()
        self.assertTrue(plan.changes)
        page = plan.replace["OEBPS/p1.html"].decode()
        self.assertIn('xlink:href="big.jpeg"', page)
        self.assertNotIn("file://", page)
        fix_cover.rewrite_epub(self.path, plan)
        with zipfile.ZipFile(self.path) as zf:
            self.assertIn('xlink:href="big.jpeg"', zf.read("OEBPS/p1.html").decode())
            self.assertEqual(zf.read("OEBPS/p2.html").decode(), TEXT_PAGE)
        self.assertFalse(self.plan().changes)   # fixed for good

    def test_a_smaller_copy_in_proportion_counts_as_the_same_size(self):
        book(self.path, "file:///srv/tmp/x.png", big=(40, 60))
        self.assertIn('xlink:href="big.jpeg"', self.plan().replace["OEBPS/p1.html"].decode())

    def test_of_several_in_proportion_the_largest_is_shown(self):
        book(self.path, "file:///srv/tmp/x.png", big=(40, 60), thumb=(20, 30))
        self.assertIn('xlink:href="big.jpeg"', self.plan().replace["OEBPS/p1.html"].decode())

    def test_working_cover_page_is_left_alone(self):
        book(self.path, "big.jpeg")
        self.assertFalse(self.plan().changes)

    def test_without_a_size_match_the_cover_picture_is_used(self):
        book(self.path, "missing.png")
        with zipfile.ZipFile(self.path) as zin, zipfile.ZipFile(self.path.with_suffix(".x"), "w") as zout:
            for i in zin.infolist():
                data = zin.read(i)
                if i.filename == "OEBPS/p1.html":
                    data = data.replace(b' width="60" height="90"', b"")
                zout.writestr(i, data)
        self.path.with_suffix(".x").replace(self.path)
        page = self.plan().replace["OEBPS/p1.html"].decode()
        self.assertIn('xlink:href="cover.jpg"', page)

    def test_web_pictures_are_not_touched(self):
        book(self.path, "https://example.com/c.png")
        self.assertFalse(self.plan().changes)


HTML_PAGE = """<!DOCTYPE html>
<html>
  <head>
    <meta charset="UTF-8">
    <title>A &amp; B</title>
    <link href="s.css" rel="stylesheet" type="text/css">
    <style>p>b{color:red}</style>
  </head>
  <body>
    <p class=x>One&nbsp;two<br>three <input disabled></p>
    <svg xmlns="http://www.w3.org/2000/svg" viewbox="0 0 10 10" preserveaspectratio="none"><lineargradient id="g"/></svg>
    <p>&lt;tag&gt; &#169; <b><i>bold</b></i>
  </body>
</html>"""


class XhtmlTest(unittest.TestCase):
    def test_html_page_becomes_xml_with_the_same_text(self):
        out = fix_cover.to_xhtml(HTML_PAGE)
        root = ET.fromstring(out)
        x = "{http://www.w3.org/1999/xhtml}"
        self.assertEqual(root.tag, x + "html")
        self.assertEqual(root.find(f"{x}head/{x}title").text, "A & B")
        self.assertEqual(root.find(f"{x}body/{x}p").get("class"), "x")
        self.assertEqual(root.find(f".//{x}input").get("disabled"), "disabled")
        svg = root.find(".//{http://www.w3.org/2000/svg}svg")
        self.assertEqual(svg.get("viewBox"), "0 0 10 10")
        self.assertEqual(svg.get("preserveAspectRatio"), "none")
        self.assertIsNotNone(svg.find("{http://www.w3.org/2000/svg}linearGradient"))
        self.assertIn("p>b{color:red}", root.find(f"{x}head/{x}style").text)
        text = "".join(root.itertext())
        self.assertIn("One\u00a0two", text)
        self.assertIn("<tag> \u00a9 bold", text)
        self.assertTrue(out.startswith("<!DOCTYPE html>"))

    def test_xml_page_is_not_touched(self):
        page = '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><body><p>x</p></body></html>'
        self.assertIsNone(fix_cover.xhtml_fix(page.encode()))

    def test_html_page_gets_fixed(self):
        self.assertIsNotNone(fix_cover.xhtml_fix(HTML_PAGE.encode()))


class MimetypeTest(unittest.TestCase):
    def test_line_break_after_mimetype_is_removed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "b.epub"
            book(path, "big.jpeg") if Image else None
            if Image is None:
                self.skipTest("needs Pillow")
            with zipfile.ZipFile(path) as zin, zipfile.ZipFile(path.with_suffix(".x"), "w") as zout:
                for i in zin.infolist():
                    zout.writestr(i, b"application/epub+zip\r\n" if i.filename == "mimetype" else zin.read(i))
            path.with_suffix(".x").replace(path)
            with zipfile.ZipFile(path) as zf:
                plan = fix_cover.plan_fix(zf, generate=False)
            self.assertEqual(plan.replace["mimetype"], b"application/epub+zip")
            fix_cover.rewrite_epub(path, plan)
            with zipfile.ZipFile(path) as zf:
                self.assertEqual(zf.read("mimetype"), b"application/epub+zip")
                self.assertEqual(zf.infolist()[0].compress_type, zipfile.ZIP_STORED)


def png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def dark_on_clear(mode="RGBA"):
    """Dark lines on a clear page whose hidden colour is black: Kindle shows it all black."""
    img = Image.new("RGBA", (40, 30), (0, 0, 0, 0))
    for x in range(5, 35):
        img.putpixel((x, 10), (20, 20, 20, 255))   # a line
    img.putpixel((5, 20), (0, 0, 0, 128))           # a half-clear dot
    return img.convert(mode) if mode != "RGBA" else img


@unittest.skipIf(Image is None, "needs Pillow")
class TransparentPictureTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "b.epub"
        book(self.path, "big.jpeg")

    def tearDown(self):
        self.dir.cleanup()

    def put(self, data: bytes, name="OEBPS/fig.png") -> None:
        with zipfile.ZipFile(self.path) as zin, zipfile.ZipFile(self.path.with_suffix(".x"), "w") as zout:
            for i in zin.infolist():
                zout.writestr(i, data if i.filename == name else zin.read(i))
        self.path.with_suffix(".x").replace(self.path)

    def plan(self, **kw):
        with zipfile.ZipFile(self.path) as zf:
            return fix_cover.plan_fix(zf, generate=False, **kw)

    def test_clear_background_is_made_white(self):
        self.put(png(dark_on_clear()))
        plan = self.plan()
        self.assertEqual(plan.pictures, 1)
        self.assertEqual(set(plan.replace), {"OEBPS/fig.png"})   # same name: pages and manifest stay
        out = Image.open(io.BytesIO(plan.replace["OEBPS/fig.png"]))
        self.assertEqual(out.format, "PNG")
        self.assertEqual(out.size, (40, 30))
        self.assertNotIn("A", out.getbands())
        self.assertNotIn("transparency", out.info)
        rgb = out.convert("RGB")
        self.assertEqual(rgb.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(rgb.getpixel((10, 10)), (20, 20, 20))
        self.assertTrue(120 <= rgb.getpixel((5, 20))[0] <= 135)   # half-clear black → grey
        fix_cover.rewrite_epub(self.path, plan)
        self.assertFalse(self.plan().changes)   # fixed for good

    def test_grey_picture_stays_grey(self):
        self.put(png(dark_on_clear("LA")))
        out = Image.open(io.BytesIO(self.plan().replace["OEBPS/fig.png"]))
        self.assertEqual(out.mode, "L")

    def test_grey_drawing_stored_as_colour_is_saved_grey(self):
        self.put(png(dark_on_clear()))
        out = Image.open(io.BytesIO(self.plan().replace["OEBPS/fig.png"]))
        self.assertEqual(out.mode, "L")

    def test_no_palette_comes_out_kindle_may_read_it_as_grey_levels(self):
        img = Image.new("RGBA", (40, 30), (0, 0, 0, 0))
        for x in range(5, 35):
            img.putpixel((x, 10), (200, 30, 30, 255))
            img.putpixel((x, 12), (30, 30, 200, 255))
        self.put(png(img.quantize(8)))
        out = Image.open(io.BytesIO(self.plan().replace["OEBPS/fig.png"]))
        self.assertNotEqual(out.mode, "P")
        rgb = out.convert("RGB")
        self.assertEqual(rgb.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(rgb.getpixel((10, 10)), (200, 30, 30))

    def test_black_and_white_is_saved_one_bit_grey(self):
        img = Image.new("RGBA", (40, 30), (0, 0, 0, 0))
        for x in range(5, 35):
            img.putpixel((x, 10), (0, 0, 0, 255))
        self.put(png(img))
        out = Image.open(io.BytesIO(self.plan().replace["OEBPS/fig.png"]))
        self.assertEqual(out.mode, "1")

    def grey_palette(self, reverse=True):
        """Dark drawing on white, stored with a grey palette, white first (as many books have it)."""
        levels = [255 - 16 * i for i in range(16)] + [0] if reverse else [16 * i for i in range(16)] + [255]
        img = Image.new("P", (40, 30), levels.index(255))
        img.putpalette([v for l in levels for v in (l, l, l)])
        for x in range(5, 35):
            img.putpixel((x, 10), levels.index(0))
            img.putpixel((x, 12), levels.index(levels[8]))
        return img

    def test_grey_palette_is_saved_as_plain_grey(self):
        src = self.grey_palette()
        self.put(png(src))
        plan = self.plan()
        self.assertEqual(plan.palettes, 1)
        out = Image.open(io.BytesIO(plan.replace["OEBPS/fig.png"]))
        self.assertIn(out.mode, ("L", "1"))
        self.assertEqual(out.convert("RGB").tobytes(), src.convert("RGB").tobytes())   # same picture
        fix_cover.rewrite_epub(self.path, plan)
        self.assertFalse(self.plan().changes)

    def test_colour_palette_is_left_alone(self):
        img = Image.new("RGB", (40, 30), "white")
        for x in range(5, 35):
            img.putpixel((x, 10), (200, 30, 30))
        self.put(png(img.quantize(4)))
        self.assertFalse(self.plan().changes)

    def test_alpha_without_clear_pixels_is_left_alone(self):
        self.put(png(Image.new("RGBA", (10, 10), (0, 0, 128, 255))))
        self.assertFalse(self.plan().changes)

    def test_light_picture_meant_for_a_dark_page_is_left_alone(self):
        img = Image.new("RGBA", (40, 30), (0, 0, 0, 0))
        for x in range(5, 35):
            img.putpixel((x, 10), (255, 255, 255, 255))
        self.put(png(img))
        plan = self.plan()
        self.assertFalse(plan.changes)
        self.assertTrue(any("light" in n for n in plan.notes))

    def test_can_be_turned_off(self):
        self.put(png(dark_on_clear()))
        self.assertFalse(self.plan(flatten=False).changes)


if __name__ == "__main__":
    unittest.main()
