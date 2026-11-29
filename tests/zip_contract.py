#!/usr/bin/env python3
"""HTTP contract of `POST /__zip` that every library server must pass (Python now, PowerShell too).

  python3 tests/zip_contract.py http://127.0.0.1:48765 /path/to/library [--gated]

Prints ok/FAIL lines, then `all ok`; exits 0 when everything passed. Importable:
run_zip_contract(base, lib, gated=False) -> failure messages ([] = all ok). It writes its fixtures
under `lib/zip-check/` and removes them at the end. The server must be a local, signed-in-free one
(or pass gated=True to also check that another device is refused).
"""

import http.client
import io
import os
import socket
import sys
import time
import urllib.parse
import zipfile
from pathlib import Path

NOT_FOUND_PAGE = "None of the books of this folder were found on the library computer. Rebuild the catalog."
BUSY_PAGE = "The library is sending other ZIP files right now. Try again in a minute."
BIG = 32 * 1024 * 1024
SMALL = [
    "Jane Doe - A Quiet Harbour.epub",
    "Émile Novak - Ünder the Lindens.epub",
    "Jane Doe - A #1 & 100% Tale+.epub",
]


def _form(name, books):
    return urllib.parse.urlencode([("name", name)] + [("book", b) for b in books]).encode("utf-8")


def _request(base, body, host=None):
    """A POST /__zip as bytes; returns (status, headers dict lower-cased, body bytes)."""
    u = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=60)
    try:
        conn.putrequest("POST", "/__zip", skip_host=host is not None)
        if host is not None:
            conn.putheader("Host", host)
        conn.putheader("Content-Type", "application/x-www-form-urlencoded")
        conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        r = conn.getresponse()
        data = r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data
    finally:
        conn.close()


def _open_raw(base, body):
    """A socket that has sent a POST /__zip and read the first byte of the answer (then it stalls)."""
    u = urllib.parse.urlsplit(base)
    s = socket.create_connection((u.hostname, u.port or 80), timeout=30)
    try:
        s.sendall(b"POST /__zip HTTP/1.1\r\nHost: %s:%d\r\nContent-Type: application/x-www-form-urlencoded\r\n"
                  b"Content-Length: %d\r\n\r\n" % (u.hostname.encode(), u.port or 80, len(body)) + body)
        s.recv(1)
        return s
    except BaseException:
        s.close()
        raise


def _read_raw_answer(s, first_bytes=1 << 20, hook=None):
    """Read the status line + headers, then `first_bytes` of the body, call hook(), read to the end
    (until close). Returns (status, content_length, body bytes received, total bytes after headers)."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(65536)
        if not chunk:
            break
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    length = 0
    for line in head.split(b"\r\n")[1:]:
        k, _, v = line.partition(b":")
        if k.strip().lower() == b"content-length":
            length = int(v.strip())
    got = len(rest)
    while got < first_bytes:
        chunk = s.recv(65536)
        if not chunk:
            break
        got += len(chunk)
    if hook:
        hook()
    while True:
        try:
            chunk = s.recv(1 << 20)
        except OSError:   # a reset also ends the answer
            break
        if not chunk:
            break
        got += len(chunk)
    return status, length, got


def _snapshot(lib):
    out = {}
    for dp, dn, fn in os.walk(lib):
        rel = Path(dp).relative_to(lib).parts
        if rel and rel[0] in (".sync", "zip-check"):
            dn[:] = []
            continue
        if not rel:
            dn[:] = [d for d in dn if d not in (".sync", "zip-check")]
        for f in fn:
            p = Path(dp, f)
            out[str(p.relative_to(lib))] = p.stat().st_size
    return out


def _wait_for_slot(base, book, seconds=3.0):
    deadline = time.time() + seconds
    status = None
    while time.time() < deadline:
        status = _request(base, _form("x", [book]))[0]
        if status == 200:
            return status
        time.sleep(0.1)
    return status


def run_zip_contract(base, lib, gated=False, log=None):
    base = base.rstrip("/")
    lib = Path(lib)
    failures = []

    def check(name, ok):
        if log:
            log(("ok   " if ok else "FAIL ") + name)
        if not ok:
            failures.append(name)

    before = _snapshot(lib)
    fx = lib / "zip-check"
    fx.mkdir(exist_ok=True)
    (fx / "a").mkdir(exist_ok=True)
    (fx / "b").mkdir(exist_ok=True)
    data = {}
    for n in SMALL:
        data["zip-check/" + n] = os.urandom(200 * 1024)
    data["zip-check/a/Same Name.epub"] = os.urandom(5000)
    data["zip-check/b/Same Name.epub"] = os.urandom(5000)
    for k, v in data.items():
        (lib / k).write_bytes(v)
    big = fx / "big.epub"
    big_bytes = os.urandom(BIG)
    big.write_bytes(big_bytes)
    (fx / "notes.txt").write_text("not a book", encoding="utf-8")
    books = list(data)
    socks = []
    try:
        # 1. a ZIP of the small books
        status, h, body = _request(base, _form("Ünder Holiday", books))
        check("ZIP: 200", status == 200)
        check("ZIP: Content-Length is exact", h.get("content-length") == str(len(body)))
        check("ZIP: application/zip", h.get("content-type") == "application/zip")
        check("ZIP: folder name in Content-Disposition",
              "filename*=UTF-8''%C3%9Cnder%20Holiday.zip" in h.get("content-disposition", ""))
        try:
            z = zipfile.ZipFile(io.BytesIO(body))
            check("ZIP: testzip is clean", z.testzip() is None)
            expect = {Path(k).name: v for k, v in data.items() if "Same Name" not in k}
            expect["Same Name.epub"] = data["zip-check/a/Same Name.epub"]
            expect["Same Name (2).epub"] = data["zip-check/b/Same Name.epub"]
            check("ZIP: entry names (duplicate renamed, #1 & 100% Tale+ intact)", z.namelist() == list(expect))
            check("ZIP: bytes equal", all(z.read(n) == v for n, v in expect.items()))
        except zipfile.BadZipFile:
            check("ZIP: opens", False)

        # 2. a missing path
        status, h, body = _request(base, _form("F", [books[0], "zip-check/Missing - Ghost.epub"]))
        try:
            z = zipfile.ZipFile(io.BytesIO(body))
            check("missing: Not found.txt lists it",
                  status == 200 and z.read("Not found.txt").decode("utf-8") == "zip-check/Missing - Ghost.epub\r\n")
        except (zipfile.BadZipFile, KeyError):
            check("missing: Not found.txt lists it", False)
        status, h, body = _request(base, _form("F", ["zip-check/Missing - Ghost.epub"]))
        check("only missing: 404 with the exact text", status == 404 and NOT_FOUND_PAGE in body.decode("utf-8", "replace"))

        # 3. refused paths
        for bad in ("../x.epub", ".sync/code.txt", "zip-check/notes.txt"):
            check("refused 400: " + bad, _request(base, _form("F", [bad]))[0] == 400)

        # 4. a stalled reader does not block the server
        socks.append(_open_raw(base, _form("F", ["zip-check/big.epub"])))
        t = time.time()
        try:
            u = urllib.parse.urlsplit(base)
            conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=3)
            conn.request("GET", "/index.html")
            ok = conn.getresponse().status == 200 and time.time() - t < 3
            conn.close()
        except OSError:
            ok = False
        check("stalled download does not block other requests", ok)

        # 5. at most three at once
        socks.append(_open_raw(base, _form("F", ["zip-check/big.epub"])))
        socks.append(_open_raw(base, _form("F", ["zip-check/big.epub"])))
        status, h, body = _request(base, _form("F", [books[0]]))
        check("fourth ZIP: 503 with the exact text", status == 503 and BUSY_PAGE in body.decode("utf-8", "replace"))
        for s in socks:
            s.close()
        socks.clear()
        check("slot is free again within 3 s", _wait_for_slot(base, books[0]) == 200)

        # 6. a book changing during the download
        def short(hook):
            s = _open_raw(base, _form("F", ["zip-check/big.epub"]))
            socks.append(s)
            status, length, got = _read_raw_answer(s, 1 << 20, hook)
            s.close()
            socks.remove(s)
            return status == 200 and got < length

        def truncate():
            with open(big, "r+b") as f:
                f.truncate(1 << 20)
        check("book truncated mid-download: connection closed short", short(truncate))
        big.write_bytes(big_bytes)
        time.sleep(0.2)

        def rewrite():
            old = big.stat().st_mtime_ns
            big.write_bytes(os.urandom(BIG))
            new = max(time.time_ns(), old + 2_000_000_000)
            os.utime(big, ns=(new, new))
        check("book rewritten (same size) mid-download: connection closed short", short(rewrite))
        big.write_bytes(big_bytes)

        # 7. nothing written on the library computer
        check("nothing written to the library", _snapshot(lib) == before)

        # 8. the gate
        if gated:
            status = _request(base, _form("F", [books[0]]), host="library.example")[0]
            check("gated: another device gets 401", status == 401)
    finally:
        for s in socks:
            s.close()
        import shutil
        shutil.rmtree(fx, ignore_errors=True)
    return failures


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--gated"]
    if len(args) != 2:
        sys.exit("usage: zip_contract.py URL LIBRARY_DIR [--gated]")
    bad = run_zip_contract(args[0], args[1], gated="--gated" in sys.argv, log=print)
    print("all ok" if not bad else f"{len(bad)} failed")
    sys.exit(1 if bad else 0)
