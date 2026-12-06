#!/usr/bin/env python3
"""Turn every Markdown file in Job/Sources into Job/Books/<Author> - <Title>.epub and .pdf.

The title is the first "# heading" of the file (or the file's own name); the files are named
the way epub_rename.py names books on the site.
The author is asked once per run with "AI" already typed in: Enter keeps it, or edit it first.

Run it from the folder that contains Job/. Needs the `markdown` package
(`pip install markdown`); the PDF is printed by Chrome, Chromium or Edge,
and is skipped when none of them is installed.
"""

import html
import mimetypes
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path
from urllib.parse import unquote

import markdown

from epub_rename import normalize_author, sanitize

MD_DIR = Path.cwd() / "Job" / "Sources"
OUT_DIR = Path.cwd() / "Job" / "Books"
DEFAULT_AUTHOR = "AI"

CSS = """
body { font-family: serif; line-height: 1.5; }
h1, h2, h3 { line-height: 1.2; }
img { max-width: 100%; }
pre { white-space: pre-wrap; background: #f4f4f4; padding: 0.6em; }
code { font-family: monospace; font-size: 0.9em; }
table { border-collapse: collapse; }
th, td { border: 1px solid #999; padding: 0.2em 0.5em; }
blockquote { margin-left: 1em; padding-left: 1em; border-left: 3px solid #ccc; }
"""
PDF_CSS = "@page { size: A4; margin: 20mm; }"

BROWSERS = ["google-chrome", "chromium", "chromium-browser", "chrome", "msedge",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]


def page(title: str, lang: str, body: str, css: str, head: str = "") -> str:
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml" '
            f'xmlns:epub="http://www.idpf.org/2007/ops" lang="{lang}" xml:lang="{lang}">\n'
            f'<head><meta charset="utf-8"/><title>{html.escape(title)}</title>{head}'
            f'<style>{css}</style></head>\n<body>\n{body}\n</body>\n</html>\n')


def headings(tokens: list, depth: int = 1) -> str:
    """The table of contents: the headings of the first two levels, as a nested list."""
    if not tokens or depth > 2:
        return ""
    items = "".join(f'<li><a href="book.xhtml#{t["id"]}">{html.escape(t["name"])}</a>'
                    f'{headings(t["children"], depth + 1)}</li>' for t in tokens)
    return f"<ol>{items}</ol>"


def write_epub(dest: Path, src: Path, title: str, author: str, lang: str, body: str, toc: list) -> None:
    # Pictures that sit next to the .md go into the book; links to the web stay as they are
    images: dict[str, Path] = {}

    def embed(m: re.Match) -> str:
        file = src.parent / unquote(m.group(2))
        if "://" in m.group(2) or not file.is_file():
            return m.group(0)
        name = f"images/{len(images)}{file.suffix.lower()}"
        images[name] = file
        return f'{m.group(1)}{name}"'

    body = re.sub(r'(<img\b[^>]*?\bsrc=")([^"]+)"', embed, body)
    nav = headings(toc) or f'<ol><li><a href="book.xhtml">{html.escape(title)}</a></li></ol>'
    manifest = "".join(
        f'<item id="img{i}" href="{name}" '
        f'media-type="{mimetypes.guess_type(name)[0] or "application/octet-stream"}"/>'
        for i, name in enumerate(images))
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="id">urn:uuid:{uuid.uuid4()}</dc:identifier>
<dc:title>{html.escape(title)}</dc:title>
<dc:creator>{html.escape(author)}</dc:creator>
<dc:language>{lang}</dc:language>
</metadata>
<manifest>
<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="book" href="book.xhtml" media-type="application/xhtml+xml"/>
{manifest}
</manifest>
<spine><itemref idref="book"/></spine>
</package>
"""
    container = ('<?xml version="1.0"?>\n<container version="1.0" '
                 'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                 '<rootfile full-path="content.opf" '
                 'media-type="application/oebps-package+xml"/></rootfiles></container>\n')
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)  # must come first
        z.writestr("META-INF/container.xml", container)
        z.writestr("content.opf", opf)
        z.writestr("nav.xhtml", page(title, lang, f'<nav epub:type="toc">{nav}</nav>', ""))
        z.writestr("book.xhtml", page(title, lang, body, CSS))
        for name, file in images.items():
            z.write(file, name)


def write_pdf(dest: Path, src: Path, title: str, lang: str, body: str) -> bool:
    browser = next((b for b in BROWSERS if shutil.which(b)), None)
    if not browser:
        return False
    # <base> makes the pictures next to the .md load from where they are
    base = f'<base href="{src.parent.resolve().as_uri()}/"/>'
    with tempfile.TemporaryDirectory() as tmp:
        page_file = Path(tmp) / "book.html"
        page_file.write_text(page(title, lang, body, CSS + PDF_CSS, base), encoding="utf-8")
        subprocess.run([browser, "--headless", "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={dest.resolve()}", page_file.as_uri()],
                       check=True, capture_output=True)
    return True


def convert(src: Path, out_dir: Path, author: str = DEFAULT_AUTHOR) -> list[Path]:
    """Convert one Markdown file; returns the files written."""
    text = src.read_text(encoding="utf-8-sig")
    md = markdown.Markdown(extensions=["extra", "toc", "sane_lists"], output_format="xhtml")
    body = md.convert(text)
    # HTML written by hand in the .md (<br>, &nbsp;) must be XML for the EPUB page to open
    body = re.sub(r"<(br|hr|img|col|wbr)\b([^<>]*?)\s*/?>", r"<\1\2/>", body)
    body = re.sub(r"&(?!(?:amp|lt|gt|quot|apos);)[A-Za-z]\w*;",
                  lambda m: html.unescape(m.group(0)), body)
    first = re.search(r"^#\s+(.+)$", text, re.M)
    # "# **My book** #" -> "My book": the title is plain text, it also names the files
    title = re.sub(r"[*_`]+|\s+#+$", "", first.group(1)).strip() if first else ""
    title = title or src.stem
    author = normalize_author(author) or DEFAULT_AUTHOR
    # "Author - Title", as epub_rename.py names it on the site
    name = sanitize(f"{author} - {sanitize(title, src.stem)}", src.stem)
    lang = "ru" if re.search("[а-яА-Я]", text) else "en"

    out_dir.mkdir(parents=True, exist_ok=True)
    epub, pdf = out_dir / f"{name}.epub", out_dir / f"{name}.pdf"
    write_epub(epub, src, title, author, lang, body, md.toc_tokens)
    return [epub, pdf] if write_pdf(pdf, src, title, lang, body) else [epub]


def ask_author() -> str:
    """The author for the books of this run: Enter keeps the default. Not asked without a terminal."""
    if not sys.stdin.isatty():
        return DEFAULT_AUTHOR
    try:
        import readline   # puts the default into the line itself, ready to edit
    except ImportError:   # Windows has none: the default is shown in brackets instead
        readline = None
    try:
        if readline:
            readline.set_startup_hook(lambda: readline.insert_text(DEFAULT_AUTHOR))
            answer = input("Author: ")
        else:
            answer = input(f"Author [{DEFAULT_AUTHOR}]: ")
    except EOFError:
        answer = ""
    finally:
        if readline:
            readline.set_startup_hook(None)
    return answer.strip() or DEFAULT_AUTHOR


def main() -> int:
    sys.stdout.reconfigure(line_buffering=True)
    if not MD_DIR.is_dir():
        print(f"❌ Folder not found: {MD_DIR}")
        return 1
    files = sorted(p for p in MD_DIR.iterdir() if p.is_file() and p.suffix.lower() == ".md")
    if not files:
        print(f"📭 No .md files found in {MD_DIR}")
        return 0
    author = ask_author()
    failed = 0
    for src in files:
        try:
            done = convert(src, OUT_DIR, author)
        except (OSError, UnicodeDecodeError, subprocess.CalledProcessError) as e:
            print(f"❌ {src.name}: {e}")
            failed += 1
            continue
        print(f"✅ {src.name} -> " + ", ".join(p.name for p in done))
        if len(done) == 1:
            print("   PDF skipped: no Chrome, Chromium or Edge found")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
