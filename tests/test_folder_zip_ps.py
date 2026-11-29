"""The PowerShell twin of the folder ZIP (library-sync.ps1): the same archive bytes as library_sync.py.

The PowerShell tests run only where Windows PowerShell is (the windows-latest CI job); the static
checks of the texts and limits run everywhere.
"""

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
import zipfile
from pathlib import Path

import pytest

LAUNCHERS = Path(__file__).resolve().parent.parent / "launchers"
PS1 = LAUNCHERS / "library-sync.ps1"
sys.path.insert(0, str(LAUNCHERS))
import library_sync as ls  # noqa: E402

POWERSHELL = shutil.which("powershell") if sys.platform == "win32" else None
# the twin is for Windows PowerShell 5.1 on Windows (PowerShell 7 elsewhere takes "\" as a plain character)
needs_ps = pytest.mark.skipif(POWERSHELL is None, reason="needs Windows with Windows PowerShell 5.1")

TEXTS = {
    400: "This request can't be answered.",
    404: "None of the books of this folder were found on the library computer. Rebuild the catalog.",
    413: "This folder is too large for one ZIP (4 GB at most). Split it into smaller folders.",
    503: "The library is sending other ZIP files right now. Try again in a minute.",
}
BAD_PATHS = ["../x.epub", "/etc/x.epub", "a\\b.epub", "C:x.epub", "a//b.epub",
             "./a.epub", ".sync/x.epub", "notes.txt", "", "a\x00.epub"]


def ps_quote(s):
    return "'" + s.replace("'", "''") + "'"


def run_ps(tmp_path, body, given=None):
    """Run PowerShell `body` with library-sync.ps1 loaded: `$Given` holds `given`, `$Out` (a hashtable)
    comes back as the parsed JSON."""
    work = tmp_path / "ps"
    work.mkdir(exist_ok=True)
    inp, out, script = work / "in.json", work / "out.json", work / "test.ps1"
    inp.write_text(json.dumps(given or {}), encoding="utf-8")
    script.write_text("\n".join([
        "$ErrorActionPreference = 'Stop'",
        ". " + ps_quote(str(PS1)),
        "$Given = [IO.File]::ReadAllText(" + ps_quote(str(inp)) + ", [Text.Encoding]::UTF8) | ConvertFrom-Json",
        "$Out = @{}",
        body,
        "$json = ConvertTo-Json -InputObject $Out -Depth 6 -Compress",
        "[IO.File]::WriteAllText(" + ps_quote(str(out)) + ", $json, (New-Object Text.UTF8Encoding($false)))",
    ]), encoding="utf-8-sig")
    r = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", str(script)], capture_output=True, timeout=300)
    assert r.returncode == 0, (r.stdout + r.stderr).decode("utf-8", "replace")
    return json.loads(out.read_text(encoding="utf-8"))


def book(root, rel, data=b"x"):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return str(p)


def python_zip(root, files):
    plan = ls.zip_plan(str(root), files)
    buf = io.BytesIO()
    ls.write_zip(plan, buf)
    return plan, buf.getvalue()


# PowerShell: plan $Given.files under $Given.root, write the archive to $Given.out
PLAN_AND_WRITE = r"""
$p = Get-SyncZipPlan $Given.root ([string[]]@($Given.files))
$Out.status = $p.Status
$Out.message = $p.Message
if ($p.Status -eq 200) {
  $f = [IO.File]::Create($Given.out)
  try { [LibraryZip]::Write($f, $p.Entries) } finally { $f.Close() }
  $Out.size = $p.Size
  $Out.missing = @($p.Missing)
  $Out.names = @(foreach ($e in $p.Entries) { $e.Name })
  $Out.times = @(foreach ($e in $p.Entries) { [int]$e.Time })
  $Out.dates = @(foreach ($e in $p.Entries) { [int]$e.Date })
}
"""


def test_ps1_has_the_zip_texts_and_limits():
    text = PS1.read_text(encoding="ascii")
    for status, message in TEXTS.items():
        assert ps_quote(message) in text, status
    assert ls.ZIP_MAX == 4294967295 and "$global:SyncZipMax = [long]4294967295" in text
    assert f"$global:SyncZipMaxEntries = {ls.ZIP_MAX_ENTRIES}" in text
    assert f"$global:SyncZipNotFound = {ps_quote(ls.ZIP_NOT_FOUND)}" in text
    assert f"public const int Piece = {ls.ZIP_PIECE};" in text
    assert "public const int Slots = 3;" in text
    assert "$global:SyncZipSource = @'" in text and "('LibraryZip' -as [type])" in text
    for name in ("Get-SyncZipPlan", "ConvertFrom-SyncForm", "Get-SyncZipFileName", "Get-SyncZipDisposition",
                 "New-SyncZipPage"):
        assert f"\nfunction {name}(" in text, name


def _fixtures_books(root):
    names = {"Jane Doe - A Quiet Harbour.epub": b"one" * 100000,
             "Émile Novak - Ünder the Lindens.epub": b"two\x00\xff",
             "Empty.epub": b""}
    for n, data in names.items():
        book(root, n, data)
    # a fixed, ordinary local time pins the DOS time-of-day and date encoding (odd seconds: s // 2)
    t = time.mktime((2021, 6, 15, 13, 45, 31, 0, 0, -1))
    os.utime(Path(root) / "Jane Doe - A Quiet Harbour.epub", (t, t))
    return list(names)


def _fixtures_same_names(root):
    files = ["a/Same Name.epub", "b/same name.epub", "c/Same Name.epub", "a/Same Name.epub"]
    for f in files:
        book(root, f)
    return files


def _fixtures_missing(root):
    book(root, "a.epub", b"hi")
    return ["a.epub", "x/Gone.epub", "y/Été.epub"]


def _fixtures_1970(root):
    p = book(root, "a.epub")
    os.utime(p, (0, 0))
    return ["a.epub"]


@needs_ps
@pytest.mark.parametrize("fixtures", [_fixtures_books, _fixtures_same_names, _fixtures_missing, _fixtures_1970],
                         ids=["books", "same-names", "missing", "1970"])
def test_same_bytes_as_python(tmp_path, fixtures):
    root = tmp_path / "lib"
    root.mkdir()
    files = fixtures(root)
    plan, want = python_zip(root, files)
    out = tmp_path / "ps.zip"
    got = run_ps(tmp_path, PLAN_AND_WRITE, {"root": str(root), "files": files, "out": str(out)})
    assert got["status"] == 200
    assert got["size"] == plan["size"] == len(want)
    assert got["missing"] == plan["missing"]
    names = [e["name"] for e in plan["entries"]] + (["Not found.txt"] if plan["missing"] else [])
    assert got["names"] == names
    assert out.read_bytes() == want
    assert zipfile.ZipFile(io.BytesIO(want)).testzip() is None
    if fixtures is _fixtures_books:
        dos = (13 << 11 | 45 << 5 | 15, 41 << 9 | 6 << 5 | 15)
        assert (plan["entries"][0]["time"], plan["entries"][0]["date"]) == dos
        assert (got["times"][0], got["dates"][0]) == dos
    if fixtures is _fixtures_1970:
        assert (got["times"][0], got["dates"][0]) == (0, 0x0021)


@needs_ps
def test_bad_paths_are_refused(tmp_path):
    root = tmp_path / "lib"
    book(root, "a.epub")
    cases = [[p] for p in BAD_PATHS] + [["a.epub", "../x.epub"], ["x/Gone.epub", "notes.txt"]]
    got = run_ps(tmp_path, r"""
$list = New-Object Collections.ArrayList
foreach ($c in $Given.cases) {
  $p = Get-SyncZipPlan $Given.root ([string[]]@($c))
  [void]$list.Add(@{ status = $p.Status; message = $p.Message })
}
$Out.results = $list.ToArray()
""", {"root": str(root), "cases": cases})
    assert len(got["results"]) == len(cases)
    for case, r in zip(cases, got["results"]):
        assert r == {"status": 400, "message": TEXTS[400]}, case


@needs_ps
def test_none_found_and_too_large(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    book(root, "a.epub", b"x" * 100)
    got = run_ps(tmp_path, r"""
$p = Get-SyncZipPlan $Given.root ([string[]]@('x/Gone.epub', 'y/Gone.epub'))
$Out.none = @{ status = $p.Status; message = $p.Message }
$global:SyncZipMax = [long]100
$p = Get-SyncZipPlan $Given.root ([string[]]@('a.epub'))
$Out.size = @{ status = $p.Status; message = $p.Message }
$global:SyncZipMax = [long]4294967295
$global:SyncZipMaxEntries = 1
$p = Get-SyncZipPlan $Given.root ([string[]]@('a.epub'))
$Out.one = $p.Status
$p = Get-SyncZipPlan $Given.root ([string[]]@('a.epub', 'x/Gone.epub'))
$Out.count = @{ status = $p.Status; message = $p.Message }
$p = Get-SyncZipPlan $Given.root ([string[]]@($Given.odd))
$Out.odd = @{ status = $p.Status; message = $p.Message }
""", {"root": str(root), "odd": ".\ufeff/a.epub"})
    assert got["none"] == {"status": 404, "message": TEXTS[404]}
    assert got["size"] == {"status": 413, "message": TEXTS[413]}
    assert got["one"] == 200
    assert got["count"] == {"status": 413, "message": TEXTS[413]}
    # "." + U+FEFF is an ordinary segment (not "."): looked up, not found, as in Python
    assert got["odd"] == {"status": 404, "message": TEXTS[404]}
    with pytest.raises(ls.ZipRefused) as e:
        ls.zip_plan(str(root), [".\ufeff/a.epub"])
    assert e.value.status == 404
    # the same as Python: Not found.txt counts as an entry
    monkeypatch.setattr(ls, "ZIP_MAX_ENTRIES", 1)
    with pytest.raises(ls.ZipRefused) as e:
        ls.zip_plan(str(root), ["a.epub", "x/Gone.epub"])
    assert e.value.status == 413


@needs_ps
def test_file_names_and_disposition(tmp_path):
    folders = ["Holiday", "a/b:c", "...", " ? ", "x" * 150, "Ünder", "\U0001F600" * 120, "tab\there",
               "", "  ..x..  "]
    files = ["Ünder.zip", "Holiday.zip", 'a"b.zip', "\U0001F600 ~x-y_z.zip", "\x7f.zip", "a b%#&+.zip"]
    got = run_ps(tmp_path, r"""
$Out.names = @(foreach ($f in $Given.folders) { Get-SyncZipFileName $f })
$Out.dispositions = @(foreach ($f in $Given.files) { Get-SyncZipDisposition $f })
""", {"folders": folders, "files": files})
    assert got["names"] == [ls.zip_file_name(f) for f in folders]
    assert got["dispositions"] == [ls.zip_disposition(f) for f in files]


@needs_ps
def test_device_name_is_missing(tmp_path):
    # Review Focus 5: a book path naming a Windows device is missing, never an exception
    root = tmp_path / "lib"
    book(root, "sub/a.epub", b"abc")
    out = tmp_path / "ps.zip"
    got = run_ps(tmp_path, PLAN_AND_WRITE, {"root": str(root), "files": ["sub/con.epub", "sub/nul.epub", "sub/a.epub"],
                                            "out": str(out)})
    assert got["status"] == 200
    assert got["missing"] == ["sub/con.epub", "sub/nul.epub"]
    z = zipfile.ZipFile(io.BytesIO(out.read_bytes()))
    assert z.read("a.epub") == b"abc"
    assert z.read("Not found.txt") == b"sub/con.epub\r\nsub/nul.epub\r\n"


@needs_ps
def test_linked_book(tmp_path):
    # a book linked into the library goes in whole, as in Python (.NET Framework's FileInfo gives a
    # link's own size; the twin measures what it reads)
    root = tmp_path / "lib"
    root.mkdir()
    target = tmp_path / "elsewhere" / "Jane Doe - A Quiet Harbour.epub"
    target.parent.mkdir()
    data = os.urandom(300 * 1024)
    target.write_bytes(data)
    try:
        os.symlink(target, root / "Linked.epub")
    except (OSError, NotImplementedError) as e:
        pytest.skip("no file symlink without admin here: %s" % e)
    book(root, "plain.epub", b"abc")
    files = ["Linked.epub", "plain.epub"]
    plan, want = python_zip(root, files)
    out = tmp_path / "ps.zip"
    got = run_ps(tmp_path, PLAN_AND_WRITE, {"root": str(root), "files": files, "out": str(out)})
    assert got["status"] == 200
    assert got["size"] == plan["size"] == len(want)
    assert got["names"] == ["Linked.epub", "plain.epub"]
    z = zipfile.ZipFile(io.BytesIO(out.read_bytes()))
    assert z.testzip() is None
    assert z.read("Linked.epub") == data and z.read("plain.epub") == b"abc"
    # the bytes may differ from Python's only in the linked book's DOS time: Windows gives the
    # link's own time there (ruled acceptable)


TEST_STREAMS = r"""
using System;
using System.IO;
using System.Text;
using System.Threading;

public class ZipTestCutting : Stream
{
    private readonly string path;
    private readonly string mode;
    private bool done;
    public ZipTestCutting(string path, string mode) { this.path = path; this.mode = mode; }
    public override void Write(byte[] buffer, int offset, int count)
    {
        if (done) return;
        done = true;
        if (mode == "cut") File.WriteAllBytes(path, Encoding.ASCII.GetBytes("hello"));
        else if (mode == "grow") File.WriteAllBytes(path, Encoding.ASCII.GetBytes("abcdef"));
        else
        {
            DateTime t = File.GetLastWriteTimeUtc(path);
            File.WriteAllBytes(path, Encoding.ASCII.GetBytes("HELLO WORLD"));
            File.SetLastWriteTimeUtc(path, t.AddSeconds(1));
        }
    }
    public override bool CanRead { get { return false; } }
    public override bool CanSeek { get { return false; } }
    public override bool CanWrite { get { return true; } }
    public override long Length { get { throw new NotSupportedException(); } }
    public override long Position { get { throw new NotSupportedException(); } set { throw new NotSupportedException(); } }
    public override void Flush() { }
    public override int Read(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    public override long Seek(long offset, SeekOrigin origin) { throw new NotSupportedException(); }
    public override void SetLength(long value) { throw new NotSupportedException(); }
}

public class ZipTestBroken : Stream
{
    public override void Write(byte[] buffer, int offset, int count) { throw new IOException("gone"); }
    public override bool CanRead { get { return false; } }
    public override bool CanSeek { get { return false; } }
    public override bool CanWrite { get { return true; } }
    public override long Length { get { throw new NotSupportedException(); } }
    public override long Position { get { throw new NotSupportedException(); } set { throw new NotSupportedException(); } }
    public override void Flush() { }
    public override int Read(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    public override long Seek(long offset, SeekOrigin origin) { throw new NotSupportedException(); }
    public override void SetLength(long value) { throw new NotSupportedException(); }
}

public class ZipTestCloser : IDisposable
{
    public readonly ManualResetEvent Done = new ManualResetEvent(false);
    private readonly IDisposable inner;
    public ZipTestCloser(IDisposable inner) { this.inner = inner; }
    public void Dispose() { if (inner != null) inner.Dispose(); Done.Set(); }
}
"""


@needs_ps
def test_changed_book_throws(tmp_path):
    root = tmp_path / "lib"
    book(root, "cut.epub", b"hello world")
    book(root, "rewrite.epub", b"hello world")
    book(root, "grow.epub", b"abc")
    got = run_ps(tmp_path, "$src = @'\n" + TEST_STREAMS + "\n'@\nAdd-Type -TypeDefinition $src\n" + r"""
foreach ($mode in @('cut', 'rewrite', 'grow')) {
  $p = Get-SyncZipPlan $Given.root ([string[]]@($mode + '.epub'))
  $s = [ZipTestCutting]::new([IO.Path]::Combine($Given.root, $mode + '.epub'), $mode)
  try { [LibraryZip]::Write($s, $p.Entries); $Out[$mode] = 'no error' }
  catch { $Out[$mode] = $_.Exception.InnerException.GetType().FullName }
}
""", {"root": str(root)})
    assert got == {"cut": "System.IO.IOException", "rewrite": "System.IO.IOException", "grow": "System.IO.IOException"}


@needs_ps
def test_start_writes_in_the_background_and_frees_its_slot(tmp_path):
    root = tmp_path / "lib"
    files = _fixtures_books(root)
    _, want = python_zip(root, files)
    out = tmp_path / "ps.zip"
    got = run_ps(tmp_path, "$src = @'\n" + TEST_STREAMS + "\n'@\nAdd-Type -TypeDefinition $src\n" + r"""
function Get-Slots { return @([LibraryZip]::TryReserve(), [LibraryZip]::TryReserve(), [LibraryZip]::TryReserve(),
                              [LibraryZip]::TryReserve()) }
function Free-Slots([int]$n) { for ($i = 0; $i -lt $n; $i++) { [LibraryZip]::Release() } }
$p = Get-SyncZipPlan $Given.root ([string[]]@($Given.files))
$Out.first = Get-Slots
Free-Slots 2
$f = [IO.File]::Create($Given.out)
$c = [ZipTestCloser]::new($f)
[LibraryZip]::Start($f, $p.Entries, $c)
$Out.done = $c.Done.WaitOne(60000)
$Out.after = Get-Slots
Free-Slots 2
$c = [ZipTestCloser]::new($null)
[LibraryZip]::Start((New-Object ZipTestBroken), $p.Entries, $c)
$Out.brokenDone = $c.Done.WaitOne(60000)
$Out.afterBroken = Get-Slots
Free-Slots 3
Free-Slots 5
$Out.released = Get-Slots
""", {"root": str(root), "files": files, "out": str(out)})
    assert got["first"] == [True, True, True, False]
    assert got["done"] is True
    assert got["after"] == [True, True, True, False]   # Start gave back the slot it was handed
    assert got["brokenDone"] is True
    assert got["afterBroken"] == [True, True, True, False]   # also when the output broke
    assert got["released"] == [True, True, True, False]   # extra releases never go below zero
    assert out.read_bytes() == want


def python_form(body):
    try:
        fields = urllib.parse.parse_qsl(body.decode("utf-8", "strict"), keep_blank_values=True, errors="strict")
    except ValueError:
        return None
    return {"name": next((v for k, v in fields if k == "name"), ""), "books": [v for k, v in fields if k == "book"]}


@needs_ps
def test_form_reads_as_python(tmp_path):
    bodies = [b"name=Holiday&book=a.epub", b"", b"book=a%2Fb.epub&book=c+d.epub&name=x&name=y",
              b"name&book=&&book=%zz.epub&book=%%41%4", b"book=%C3%89mile.epub", "book=Émile%20N.epub".encode(),
              b"book=%FF.epub", b"\xff", "book=%C3é".encode(), b"book=%E2%82%AC%2B+%25&name=%F0%9F%98%80",
              b"\xef\xbb\xbfname=a", b"name=a=b", b"x=%ED%A0%80", b"other=%C3", b"=&name=&book",
              "name=Jane%20Doe%20-%20A%20Quiet%20Harbour%20%23%25%2B%26".encode(),
              "na\u00adme=b&\ufeffbook=c.epub".encode()]   # characters culture-sensitive compares ignore
    got = run_ps(tmp_path, r"""
$list = New-Object Collections.ArrayList
foreach ($b in $Given.bodies) {
  $r = ConvertFrom-SyncForm ([Convert]::FromBase64String($b))
  if ($null -eq $r) { [void]$list.Add($null) } else { [void]$list.Add(@{ name = $r.Name; books = @($r.Books) }) }
}
$Out.forms = $list.ToArray()
""", {"bodies": [base64.b64encode(b).decode("ascii") for b in bodies]})
    assert got["forms"] == [python_form(b) for b in bodies]


class _Handler:
    def __init__(self):
        self.status, self.headers, self.wfile = None, {}, io.BytesIO()

    def send_response(self, status):
        self.status = status

    def send_header(self, k, v):
        self.headers[k] = v

    def end_headers(self):
        pass


@needs_ps
def test_page_as_python(tmp_path):
    pages = [[s, m] for s, m in TEXTS.items()] + [[400, "<a & \"b\" 'c'>"]]
    got = run_ps(tmp_path, r"""
$list = New-Object Collections.ArrayList
foreach ($p in $Given.pages) {
  $a = New-SyncZipPage ([int]$p[0]) ([string]$p[1])
  [void]$list.Add(@{ status = $a.Status; type = $a.Type; body = [Convert]::ToBase64String($a.Body) })
}
$Out.pages = $list.ToArray()
""", {"pages": pages})
    for (status, message), r in zip(pages, got["pages"]):
        h = _Handler()
        ls._zip_page(h, status, message)
        assert r == {"status": h.status, "type": h.headers["Content-Type"],
                     "body": base64.b64encode(h.wfile.getvalue()).decode("ascii")}
