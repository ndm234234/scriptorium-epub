"""The folder ZIP plan and writer (library_sync.zip_plan / write_zip): layout, names, refusals, changed books."""

import io
import os
import sys
import zipfile
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "launchers"))
import library_sync as ls  # noqa: E402


def book(root, rel, data=b"x"):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return str(p)


def build(root, files):
    plan = ls.zip_plan(str(root), files)
    buf = io.BytesIO()
    ls.write_zip(plan, buf)
    return plan, buf.getvalue()


def test_archive_opens_and_holds_the_books(tmp_path):
    names = {"Jane Doe - A Quiet Harbour.epub": b"one" * 100000,
             "Émile Novak - Ünder the Lindens.epub": b"two\x00\xff",
             "Empty.epub": b""}
    for n, data in names.items():
        book(tmp_path, n, data)
    plan, out = build(tmp_path, list(names))
    z = zipfile.ZipFile(io.BytesIO(out))
    assert z.testzip() is None
    assert len(out) == plan["size"]
    for info, (n, data) in zip(z.infolist(), names.items()):
        assert info.filename == n
        assert z.read(info) == data
        assert info.flag_bits == 0x808
        assert info.compress_type == 0


def test_layout_is_exact(tmp_path):
    book(tmp_path, "a.epub", b"hello")
    plan, out = build(tmp_path, ["a.epub"])
    assert out[:4] == b"PK\x03\x04"
    assert out[14:18] == b"\0\0\0\0"
    assert out[41:45] == b"PK\x07\x08"
    assert int.from_bytes(out[45:49], "little") == zlib.crc32(b"hello")
    assert plan["size"] == (30 + 6 + 5 + 16) + (46 + 6) + 22 == len(out)


def test_same_names_get_numbers(tmp_path):
    files = ["a/Same Name.epub", "b/same name.epub", "c/Same Name.epub"]
    for f in files:
        book(tmp_path, f)
    plan, _ = build(tmp_path, files)
    assert [e["name"] for e in plan["entries"]] == ["Same Name.epub", "same name (2).epub", "Same Name (3).epub"]


def test_pdf_beside_the_epub(tmp_path):
    files = ["a/Same Name.epub", "a/Same Name.pdf", "b/Same Name.PDF", "c/.pdf", "d/.pdf"]
    for f in files:
        book(tmp_path, f, f.encode())
    plan, out = build(tmp_path, files)
    names = ["Same Name.epub", "Same Name.pdf", "Same Name (2).PDF", ".pdf", " (2).pdf"]
    assert [e["name"] for e in plan["entries"]] == names
    z = zipfile.ZipFile(io.BytesIO(out))
    assert [z.read(n) for n in names] == [f.encode() for f in files]


def test_missing_books_are_listed(tmp_path):
    book(tmp_path, "a.epub", b"hi")
    plan, out = build(tmp_path, ["a.epub", "x/Gone.epub"])
    z = zipfile.ZipFile(io.BytesIO(out))
    last = z.infolist()[-1]
    assert last.filename == "Not found.txt"
    assert z.read(last) == b"x/Gone.epub\r\n"
    assert last.flag_bits == 0x800
    assert z.testzip() is None
    assert len(out) == plan["size"]
    with pytest.raises(ls.ZipRefused) as e:
        ls.zip_plan(str(tmp_path), ["x/Gone.epub"])
    assert e.value.status == 404
    assert e.value.message == ("None of the books of this folder were found on the library computer. "
                               "Rebuild the catalog.")


@pytest.mark.parametrize("path", ["../x.epub", "/etc/x.epub", "a\\b.epub", "a//b.epub",
                                  "./a.epub", ".sync/x.epub", "notes.txt", "", "a\x00.epub"])
def test_bad_paths_are_refused(tmp_path, path):
    with pytest.raises(ls.ZipRefused) as e:
        ls.zip_plan(str(tmp_path), [path])
    assert e.value.status == 400
    assert e.value.message == "This request can't be answered."


def test_colon_in_a_name(tmp_path):
    # Windows names can't hold ":" ("C:x.epub" is a drive path there); elsewhere it is an ordinary name
    names = ["Jane Doe - A Quiet Harbour: Book One.epub", "C:x.epub"]
    if os.name == "nt":
        for n in names:
            with pytest.raises(ls.ZipRefused) as e:
                ls.zip_plan(str(tmp_path), [n])
            assert e.value.status == 400
        return
    for n in names:
        book(tmp_path, "sub/" + n, n.encode())
    plan, out = build(tmp_path, ["sub/" + n for n in names])
    z = zipfile.ZipFile(io.BytesIO(out))
    assert z.namelist() == names
    assert all(z.read(n) == n.encode() for n in names)


def test_duplicate_path_once(tmp_path):
    book(tmp_path, "a.epub")
    plan, _ = build(tmp_path, ["a.epub", "a.epub"])
    assert len(plan["entries"]) == 1


def test_too_large(tmp_path, monkeypatch):
    book(tmp_path, "a.epub", b"x" * 100)
    monkeypatch.setattr(ls, "ZIP_MAX", 100)
    with pytest.raises(ls.ZipRefused) as e:
        ls.zip_plan(str(tmp_path), ["a.epub"])
    assert e.value.status == 413
    assert e.value.message == ("This folder is too large for one ZIP (4 GB at most). "
                               "Split it into smaller folders.")
    monkeypatch.setattr(ls, "ZIP_MAX", 0xFFFFFFFF)
    monkeypatch.setattr(ls, "ZIP_MAX_ENTRIES", 1)
    book(tmp_path, "b.epub")
    with pytest.raises(ls.ZipRefused) as e:
        ls.zip_plan(str(tmp_path), ["a.epub", "b.epub"])
    assert e.value.status == 413


def test_old_and_far_times(tmp_path):
    p = book(tmp_path, "a.epub")
    os.utime(p, (0, 0))
    plan, _ = build(tmp_path, ["a.epub"])
    assert (plan["entries"][0]["date"], plan["entries"][0]["time"]) == (0x0021, 0)


class Cutting:
    """An output that, on the first write, damages the book the way the test asks."""

    def __init__(self, action):
        self.action, self.done = action, False

    def write(self, data):
        if not self.done:
            self.done = True
            self.action()


def test_changed_file_breaks(tmp_path):
    p = book(tmp_path, "a.epub", b"hello world")
    plan = ls.zip_plan(str(tmp_path), ["a.epub"])
    with pytest.raises(ls.ZipBroken):
        ls.write_zip(plan, Cutting(lambda: Path(p).write_bytes(b"hello")))
    p = book(tmp_path, "b.epub", b"hello world")
    plan = ls.zip_plan(str(tmp_path), ["b.epub"])
    st = os.stat(p)

    def rewrite():
        Path(p).write_bytes(b"HELLO WORLD")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))

    with pytest.raises(ls.ZipBroken):
        ls.write_zip(plan, Cutting(rewrite))
    # growing is caught too
    p = book(tmp_path, "c.epub", b"abc")
    plan = ls.zip_plan(str(tmp_path), ["c.epub"])
    with pytest.raises(ls.ZipBroken):
        ls.write_zip(plan, Cutting(lambda: Path(p).write_bytes(b"abcdef")))


def test_file_names():
    assert ls.zip_file_name("Holiday") == "Holiday.zip"
    assert ls.zip_file_name("a/b:c") == "a_b_c.zip"
    assert ls.zip_file_name("...") == "Folder.zip"
    assert ls.zip_file_name(" ? ") == "_.zip"
    assert ls.zip_file_name("x" * 150) == "x" * 100 + ".zip"
    d = ls.zip_disposition("Ünder.zip")
    assert d == "attachment; filename=\"_nder.zip\"; filename*=UTF-8''%C3%9Cnder.zip"
    d.encode("ascii")


def test_dev_server_answers_zip(tmp_path):
    import http.client
    import re
    import subprocess
    book(tmp_path, "a.epub", b"abc" * 1000)
    proc = subprocess.Popen([sys.executable, str(Path(ls.__file__)), "--serve", str(tmp_path), "--port", "0"],
                            stdout=subprocess.PIPE, text=True)
    try:
        port = int(re.search(r"127\.0\.0\.1:(\d+)/", proc.stdout.readline()).group(1))
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("POST", "/__zip", body="name=Holiday&book=a.epub",
                  headers={"Content-Type": "application/x-www-form-urlencoded"})
        r = c.getresponse()
        body = r.read()
        assert r.status == 200
        assert r.getheader("Content-Type") == "application/zip"
        assert int(r.getheader("Content-Length")) == len(body)
        assert r.getheader("Content-Disposition").startswith('attachment; filename="Holiday.zip"')
        assert r.getheader("Cache-Control") == "no-store"
        z = zipfile.ZipFile(io.BytesIO(body))
        assert z.read("a.epub") == b"abc" * 1000
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()


def test_dev_server_zip_is_post_only(tmp_path):
    import http.client
    import re
    import subprocess
    book(tmp_path, "a.epub")
    proc = subprocess.Popen([sys.executable, str(Path(ls.__file__)), "--serve", str(tmp_path), "--port", "0"],
                            stdout=subprocess.PIPE, text=True)
    try:
        port = int(re.search(r"127\.0\.0\.1:(\d+)/", proc.stdout.readline()).group(1))
        for method in ("PUT", "DELETE"):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request(method, "/__zip", body="name=Holiday&book=a.epub",
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
            r = c.getresponse()
            r.read()
            assert r.status == 405, method
            c.close()
        # the sync routes still take PUT (here: refused for want of a session, not 405)
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("PUT", "/__sync/data", body="{}", headers={"Content-Type": "application/json"})
        r = c.getresponse()
        r.read()
        assert r.status == 401
        c.close()
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()


def test_stalled_reader_frees_its_slot(tmp_path, monkeypatch):
    """A reader that stays connected but stops reading is cut off after ZIP_SEND_TIMEOUT."""
    import http.client
    import http.server
    import socket
    import threading
    import time
    monkeypatch.setattr(ls, "ZIP_SEND_TIMEOUT", 1)
    book(tmp_path, "big.epub", os.urandom(32 * 1024 * 1024))
    book(tmp_path, "small.epub", b"abc")
    root = str(tmp_path)

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            ls.handle_zip(self, root)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    def post(books):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            c.request("POST", "/__zip", body="&".join("book=" + b for b in books),
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
            r = c.getresponse()
            r.read()
            return r.status
        finally:
            c.close()

    stalled = []
    try:
        body = b"book=big.epub"
        for _ in range(3):
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            s.settimeout(10)
            s.connect(("127.0.0.1", port))
            s.sendall(b"POST /__zip HTTP/1.1\r\nHost: x\r\nContent-Type: application/x-www-form-urlencoded\r\n"
                      b"Content-Length: %d\r\n\r\n" % len(body) + body)
            assert s.recv(1) == b"H"   # the answer started: the slot is taken; then it stops reading
            stalled.append(s)
        assert post(["small.epub"]) == 503
        deadline, status = time.time() + 8, None
        while time.time() < deadline:
            status = post(["small.epub"])
            if status == 200:
                break
            time.sleep(0.2)
        assert status == 200
    finally:
        for s in stalled:
            s.close()
        server.shutdown()
        server.server_close()
