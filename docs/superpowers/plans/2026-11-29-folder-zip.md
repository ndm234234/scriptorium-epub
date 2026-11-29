# Folder ZIP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The open folder's ⋯ menu gets "Download as ZIP": the library's server streams all of the
folder's books, stored uncompressed, as one ZIP with an exact `Content-Length`, writing nothing to
disk.

**Architecture:** The catalog posts the folder's book paths to `POST /__zip`. A shared ZIP writer
(one in `launchers/library_sync.py`, a byte-identical twin in `launchers/library-sync.ps1`, whose
writer is C# compiled with `Add-Type`) checks the paths, computes the exact size, then streams
local headers, file data, data descriptors and the central directory. Python servers write in the
handler thread; on Windows the C# writer runs on a background thread so the single-threaded
launcher loops keep serving.

**Tech Stack:** Python 3.10+ stdlib (`zlib.crc32`, `http.server`), Windows PowerShell 5.1 +
C# (.NET Framework 4.x) via `Add-Type`, the catalog's plain JS inside `make_server.py`, Node 22 CDP
checks (`tests/reader/*.mjs`), pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-folder-zip-design.md` (read it first; this plan
argues from it).

## Global Constraints

- Folders only: no ZIP for All or Unfiled.
- Stored (method 0) only; no compression, no ZIP64. Total archive size > `0xFFFFFFFF` bytes or more than 65 535 entries → 413.
- Nothing is ever written on the library computer by this feature (no temp files, no logs to disk).
- Exact `Content-Length`; never send more or fewer bytes than promised; on any surprise, close the connection.
- At most 3 ZIPs at once per server process; the 4th gets 503.
- Books are read and sent in 64 KiB pieces; a whole book is never held in memory.
- `library-sync.ps1`: Windows PowerShell 5.1 syntax only (no `??`, no ternary), ASCII only (the C# source too: non-ASCII only via `\u` escapes).
- Python and PowerShell must produce byte-identical archives for the same files.
- Docs, code, comments, UI copy and commit messages in English; test fixtures use made-up names only (e.g. `Jane Doe - A Quiet Harbour.epub`), never real books.
- Commit straight to `main`; end each commit message with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- UI copy (exact): menu item `Download as ZIP`; ⋯ title `Rename, download or delete`, label `Rename, download or delete "<name>"`; disabled title `No books in this folder`.
- Error page texts (exact): 404 `None of the books of this folder were found on the library computer. Rebuild the catalog.`; 413 `This folder is too large for one ZIP (4 GB at most). Split it into smaller folders.`; 503 `The library is sending other ZIP files right now. Try again in a minute.`; 400 `This request can't be answered.`

## The archive, byte by byte (both servers)

All integers little-endian. Entries in the order the `book` fields arrived (duplicates of the same
path dropped, keeping the first), then `Not found.txt` if any path was missing.

| Record | Fields |
|---|---|
| Local header (30 + n) | `PK\3\4`; version needed **20**; flags **0x0808** (book) / **0x0800** (`Not found.txt`); method **0**; DOS time; DOS date; CRC **0** (book) / real (`Not found.txt`); compressed size = size; uncompressed size = size; name length n; extra length **0**; name (UTF-8) |
| Data | the file's bytes |
| Data descriptor (16, books only) | `PK\7\8`; CRC-32; size; size |
| Central header (46 + n) | `PK\1\2`; version made by **20**; version needed **20**; flags as local; method 0; time; date; real CRC; size; size; n; extra 0; comment 0; disk 0; internal attr 0; external attr 0; local header offset; name |
| End record (22) | `PK\5\6`; disk 0; cd disk 0; entries; entries; cd size; cd offset; comment length 0 |

Total = Σ(30 + n + size + 16·[book]) + Σ(46 + n) + 22.

- DOS time/date: the file's mtime in the computer's local time; `time = h<<11 | m<<5 | s//2`,
  `date = (y-1980)<<9 | mon<<5 | day`; a year before 1980 → `date = 0x0021, time = 0`; after 2107
  → `date = 0xFF9F, time = 0xBF7D`. `Not found.txt` always uses `0x0021` / `0`.
- Entry name: last path segment. If its lower-case form (Python `str.lower()`, C#
  `ToLowerInvariant()`) is already used, try `<stem> (2).epub`, `(3)`, … where stem = the name
  without its last 5 characters (`.epub`, kept in its original case).
- `Not found.txt`: the missing paths as sent, each followed by `\r\n`, UTF-8 without BOM.

## Review Focus

1. Book file names with `#`, `%`, `+`, `&`, spaces and non-ASCII must round-trip through the form post: the entry name equals the file name on disk. (Fixture in Task 3, test in Task 6.)
2. A folder name that is only illegal characters or dots, or is non-ASCII, must still give a valid `Content-Disposition` (ASCII-only header; `Folder.zip` when empty). (Task 1 unit test.)
3. A phone that leaves mid-download must free its slot: after 3 aborted downloads a 4th starts at once. (Task 3 contract.)
4. A 0-byte `.epub` and a file with mtime before 1980 must give a valid archive. (Task 1 unit test.)
5. A book path in a sub-folder with a name of a Windows device (`con.epub`) or a trailing dot must be handled the same on both servers: it is "missing" if the OS can't open it, never a 500. (Task 4 PS test, Task 1 unit test for the Python side's "missing".)

---

### Task 1: Python ZIP plan and writer

**Files:**
- Modify: `launchers/library_sync.py` (new section "Folder ZIP" after `respond`; extend the module docstring with `/__zip`)
- Test: `tests/test_folder_zip.py` (new)

**Interfaces:**
- Produces (all in `library_sync`):
  - `ZIP_PIECE = 65536`, `ZIP_SLOTS = threading.BoundedSemaphore(3)`
  - `class ZipRefused(Exception)` with `.status: int` (400/404/413) and `.message: str` (the exact texts above)
  - `class ZipBroken(Exception)` — a file changed while being sent
  - `zip_plan(root: str, files: list[str]) -> dict` → `{"entries": [{"path": str, "name": str, "size": int, "mtime_ns": int, "time": int, "date": int}], "missing": list[str], "size": int}`; raises `ZipRefused`
  - `write_zip(plan: dict, out) -> None` — `out` has `.write(bytes)`; raises `ZipBroken`
  - `zip_file_name(folder: str) -> str` (e.g. `"Holiday.zip"`)
  - `zip_disposition(file_name: str) -> str` (the full header value)

- [ ] **Step 1: Write the failing tests** in `tests/test_folder_zip.py` (fixture files written into `tmp_path`, made-up names):
  - `test_archive_opens_and_holds_the_books`: three books incl. `Émile Novak - Ünder the Lindens.epub` and a 0-byte one → `zipfile.ZipFile(BytesIO(out)).testzip() is None`; each entry's bytes equal the source; `len(out) == plan["size"]`; `infolist()[i].flag_bits == 0x808`, `compress_type == 0`.
  - `test_layout_is_exact`: one 5-byte book `hello` named `a.epub`: `out[:4] == b"PK\x03\x04"`, local header CRC field (offset 14) is 0, descriptor at 30+6+5 starts `b"PK\x07\x08"` with `zlib.crc32(b"hello")`; `plan["size"] == (30+6+5+16) + (46+6) + 22`.
  - `test_same_names_get_numbers`: `a/Same Name.epub`, `b/same name.epub`, `c/Same Name.epub` → names `Same Name.epub`, `same name (2).epub`, `Same Name (3).epub`.
  - `test_missing_books_are_listed`: one present, `x/Gone.epub` missing → last entry `Not found.txt` == `b"x/Gone.epub\r\n"`, flag 0x800; all missing → `ZipRefused` 404 with the exact text.
  - `test_bad_paths_are_refused`: each of `../x.epub`, `/etc/x.epub`, `a\\b.epub`, `C:x.epub`, `a//b.epub`, `./a.epub`, `.sync/x.epub`, `notes.txt`, `""`, `"a\x00.epub"` → `ZipRefused` 400.
  - `test_duplicate_path_once`: same path twice → one entry.
  - `test_too_large`: monkeypatch file sizes via a fake stat or `ZIP_MAX = 100` module constant (introduce `ZIP_MAX = 0xFFFFFFFF`, `ZIP_MAX_ENTRIES = 65535`) → 413 with the exact text.
  - `test_old_and_far_times`: `os.utime` to 1970 → entry date `0x0021`, time 0.
  - `test_changed_file_breaks`: an `out` object whose `write` truncates the book on first call → `ZipBroken`; same with rewriting the same size + `os.utime(..., ns=(t, t + 10**9))` → `ZipBroken`.
  - `test_file_names`: `zip_file_name("Holiday") == "Holiday.zip"`, `("a/b:c") == "a_b_c.zip"`, `("...") == "Folder.zip"`, `(" ? ") == "_.zip"`, 150 × `x` → 100 × `x` + `.zip`; `zip_disposition("Ünder.zip") == "attachment; filename=\"_nder.zip\"; filename*=UTF-8''%C3%9Cnder.zip"` and is pure ASCII.

- [ ] **Step 2: Run them, expect failures**
  Run: `python3 -m pytest tests/test_folder_zip.py -q`
  Expected: FAIL (`AttributeError: module 'library_sync' has no attribute 'zip_plan'`)

- [ ] **Step 3: Implement** the interfaces above in `launchers/library_sync.py`.
  Path checks (400) before any file access: reject empty, NUL, `\`, `:`, leading `/`, any segment `""`, `.`, `..`, `is_private("/" + path)`, not ending in `.epub` (case-insensitive). Then `os.path.join(root, *segments)`; `os.stat` (follows links) and `stat.S_ISREG` → entry, else (incl. `OSError`, `ValueError`) → missing. File name: replace `\/:*?"<>|` and chars < 0x20 with `_`, strip spaces and dots at both ends, cut to 100 characters, then strip again; empty → `Folder`. ASCII fallback: every char > 0x7E and `"` → `_`; `filename*` via `urllib.parse.quote(name, safe="")`.
  Writer: open each book, read exactly `size` in `ZIP_PIECE` pieces (short read → `ZipBroken`), one more `read(1)` must be empty, then `os.stat` again: size and `st_mtime_ns` must match the plan, else `ZipBroken` — all before that entry's descriptor is written.

- [ ] **Step 4: Run the tests, expect a pass**
  Run: `python3 -m pytest tests/test_folder_zip.py -q`
  Expected: all pass.

- [ ] **Step 5: Commit** — `git add launchers/library_sync.py tests/test_folder_zip.py && git commit -m "Folder ZIP: the archive plan and writer (Python)"`

### Task 2: `/__zip` on the Python servers

**Files:**
- Modify: `launchers/library_sync.py` (`handle_zip`, and `serve()`'s `do_POST`)
- Modify: `launchers/Open Library.sh`, `launchers/Open Library (network).sh` (their `do_POST`)
- Test: covered by Task 3's contract; one smoke test here in `tests/test_folder_zip.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: `handle_zip(handler, root: str) -> None` — answers a `POST /__zip` completely on `handler` (a `BaseHTTPRequestHandler`).

- [ ] **Step 1: Write the failing test** `test_dev_server_answers_zip` in `tests/test_folder_zip.py`: start `library_sync.py --serve <lib> --port 0` (read the port from the `Library:` line, as `tests/reader/folders.mjs` does), POST `name=Holiday&book=a.epub` (form-encoded) → 200, `Content-Type: application/zip`, `Content-Length` == body length, `Content-Disposition` starts `attachment; filename="Holiday.zip"`, `Cache-Control: no-store`, the body opens with `zipfile`.
- [ ] **Step 2: Run it** — `python3 -m pytest tests/test_folder_zip.py -q -k dev_server` → FAIL (405).
- [ ] **Step 3: Implement `handle_zip`**: Content-Length as in `respond` (bad → 400, over `BODY_LIMIT` → 413 page and `close_connection = True`); `urllib.parse.parse_qsl(body.decode("utf-8", "strict"), keep_blank_values=True, errors="strict")` (decode error → 400); `name` = first `name` value, `files` = all `book` values. `ZipRefused` → an HTML error page (`<!doctype html><meta charset=utf-8><title>Library</title><p>{message}</p><p><a href="./">Back to the library</a></p>`, HTML-escaped) with its status and `Cache-Control: no-store`. `ZIP_SLOTS.acquire(blocking=False)` fails → 503 page. Else send the 200 headers above, then `write_zip(plan, handler.wfile)` in `try/finally: ZIP_SLOTS.release()`; on `ZipBroken`, `BrokenPipeError`, `ConnectionResetError`, `ConnectionAbortedError`, `OSError`: `handler.close_connection = True` and return quietly.
  Route `self.path.split("?")[0] == "/__zip"` in `do_POST` of `serve()`, `Open Library.sh` and `Open Library (network).sh` (in the network one, before the `405`; the gate already ran in `parse_request`). Docstring of `library_sync.py`: add the route.
- [ ] **Step 4: Run** — `python3 -m pytest tests/test_folder_zip.py tests/test_sync_servers.py -q` → pass.
- [ ] **Step 5: Commit** — `"Folder ZIP: POST /__zip on the Python servers"`

### Task 3: ZIP contract against every Python server

**Files:**
- Create: `tests/zip_contract.py` (importable + runnable: `python3 tests/zip_contract.py URL LIBRARY_DIR [--gated]`, prints `ok`/`FAIL` lines and `all ok`, like `tests/sync_contract.py`)
- Create: `tests/test_folder_zip_servers.py`

**Interfaces:**
- Consumes: Task 2's route.
- Produces: `run_zip_contract(base: str, lib: Path, gated: bool = False) -> list[str]` (failure messages, `[]` = all ok). It writes its fixtures under `lib / "zip-check"` and removes them at the end.

- [ ] **Step 1: Write the contract** with these checks (fixtures: `zip-check/Jane Doe - A Quiet Harbour.epub` 200 KB random; `zip-check/Émile Novak - Ünder the Lindens.epub`; `zip-check/Jane Doe - A #1 & 100% Tale+.epub`; `zip-check/a/Same Name.epub`, `zip-check/b/Same Name.epub`; `zip-check/big.epub` 32 MiB random; `zip-check/notes.txt`):
  1. A ZIP of the five small books: 200, length == `Content-Length`, `testzip()` clean, bytes equal, names incl. `Same Name (2).epub`, `#1 & 100% Tale+` intact; folder name `Ünder Holiday` → `filename*=UTF-8''%C3%9Cnder%20Holiday.zip`.
  2. A missing path → `Not found.txt` with it; only missing → 404 page with the exact text.
  3. `../x.epub`, `.sync/code.txt`, `zip-check/notes.txt` → 400.
  4. Not blocked: a raw socket POSTs `big.epub`, reads 1 byte and stalls; `GET /index.html` answers within 3 s.
  5. Limit: three stalled sockets on `big.epub` → a fourth POST gets 503 with the exact text; close all three; within 3 s a new POST gets 200 (Review Focus 3).
  6. Changing mid-download: read 1 MiB of a `big.epub` ZIP, truncate the file to 1 MiB, read to the end → fewer bytes than `Content-Length` (connection closed); restore the file; then rewrite it at the same size with new bytes and bump its mtime → the same.
  7. Nothing written: the set of paths and sizes under `lib` (excluding `.sync/` and `zip-check/`) is unchanged.
  8. `gated=True`: the same POST with `Host: library.example` and no cookie → 401.
- [ ] **Step 2: Write `tests/test_folder_zip_servers.py`**: parametrize over `"serve"`, `"serve --gate"`, `SH("Open Library.sh")`, `SH("Open Library (network).sh")` (reuse `_library`, `_find`, `_free_port`, `SH` from `tests/test_sync_servers.py` by import), `LIBRARY_NO_BROWSER=1`, add an `index.html`, assert `run_zip_contract(base, lib, gated=...) == []` (gated for `--gate` and the network launcher).
- [ ] **Step 3: Run** — `python3 -m pytest tests/test_folder_zip_servers.py -q` → pass (fix Task 2 if not).
- [ ] **Step 4: Commit** — `"Folder ZIP: the server contract, run against the Python servers"`

### Task 4: the PowerShell twin (plan + C# writer)

**Files:**
- Modify: `launchers/library-sync.ps1` (new section "Folder ZIP"; interface list in the header comment)
- Create: `tests/test_folder_zip_ps.py` (skipped when `shutil.which("powershell")` is None)
- Modify: `tests/test_windows_launchers.py` only if its ASCII/bracket checks need the new here-string allowed

**Interfaces:**
- Consumes: the byte layout above; Python's `zip_plan`/`write_zip` as the reference.
- Produces (PowerShell):
  - `Get-SyncZipPlan [string]$root [string[]]$files` → `@{ Status = 200; Entries = <LibraryZipEntry[]>; Missing = [string[]]; Size = [long] }` or `@{ Status = 400|404|413; Message = <exact text> }`
  - `ConvertFrom-SyncForm [byte[]]$body` → `@{ Name = [string]; Books = [string[]] }` or `$null` (bad UTF-8 / encoding)
  - `Get-SyncZipFileName [string]$folder`, `Get-SyncZipDisposition [string]$fileName` (same results as Python's)
  - `New-SyncZipPage [int]$status [string]$message` → `@{ Status; Type = 'text/html; charset=utf-8'; Body = [byte[]] }`
  - C# (`$global:SyncZipSource`, compiled once with `Add-Type` like `LibrarySyncPbkdf2`): `public sealed class LibraryZipEntry { public string Path, Name; public long Size, MtimeTicks; public ushort Time, Date; public bool Book; public byte[] Data; }` (`Data`: the `Not found.txt` bytes); `public static class LibraryZip { public static bool TryReserve(); public static void Release(); public static void Write(Stream output, LibraryZipEntry[] entries); public static void Start(Stream output, LibraryZipEntry[] entries, IDisposable closer); }` — `TryReserve` = `Interlocked` counter, max 3; `Write` throws `IOException` on a changed file; `Start` runs `Write` on a `Thread { IsBackground = true }`, then always `Release()` and `closer.Dispose()`, swallowing exceptions. Files opened with `FileShare.ReadWrite | FileShare.Delete`; changes detected by `Length` and `LastWriteTimeUtc.Ticks`.

- [ ] **Step 1: Write the failing tests** in `tests/test_folder_zip_ps.py`: build the Task 1 fixtures in `tmp_path`; run `powershell -NoProfile -ExecutionPolicy Bypass -Command ". '<ps1>'; $p = Get-SyncZipPlan '<root>' @(...); $f = [IO.File]::Create('<out>'); [LibraryZip]::Write($f, $p.Entries); $f.Close()"`; assert the bytes equal `library_sync.write_zip(library_sync.zip_plan(root, files))` output, for: the books of `test_archive_opens_and_holds_the_books`, the same-names set, one missing path, the 1970 file. Also: each bad path of `test_bad_paths_are_refused` → `Status 400`; all missing → 404 and the exact text; `Get-SyncZipFileName`/`Get-SyncZipDisposition` equal Python's for the `test_file_names` inputs; a book named `con.epub` in a sub-folder → listed as missing, no exception (Review Focus 5); a C# `Stream` subclass (defined in the test's own `Add-Type`) that truncates the book on its first `Write` → `Write` throws.
- [ ] **Step 2: Run** — on a machine with `powershell`: `python3 -m pytest tests/test_folder_zip_ps.py -q` → FAIL; here (no PowerShell): skipped, and `python3 -m pytest tests/test_windows_launchers.py -q` still passes.
- [ ] **Step 3: Implement** the interfaces. Path checks: the same list as Python, then `[IO.Path]::Combine($root, $rel.Replace('/', '\'))`, `[IO.File]::Exists`, `Test-SyncPrivateFile`; any exception → missing. DOS time from `[IO.File]::GetLastWriteTime` (local). `Not found.txt` bytes via `$global:SyncUtf8`.
- [ ] **Step 4: Run** — the PS tests pass on Windows CI (`windows-latest` job runs all of `tests/`); locally `tests/test_windows_launchers.py` passes.
- [ ] **Step 5: Commit** — `"Folder ZIP: the PowerShell twin, byte-identical to Python"`

### Task 5: `/__zip` in both `.bat` launchers, in the background

**Files:**
- Modify: `launchers/Open Library.bat` (`Serve`: route + hand-off), `launchers/Open Library (network).bat` (`Serve`: route + hand-off; `$reasons` gets `503 = 'Service Unavailable'`)
- Modify: `tests/test_windows_launchers.py` (static: both `.bat` route `'/__zip'`, call `[LibraryZip]::Start`)
- Modify: `tests/windows-sync-checklist.md` (new section "Folder ZIP")

**Interfaces:**
- Consumes: Task 4.

- [ ] **Step 1: Write the failing static test** `test_bats_route_zip`: in `_code_only(_powershell(bat))` of each `.bat`, `'/__zip'` and `[LibraryZip]::Start` appear.
- [ ] **Step 2: Run** — `python3 -m pytest tests/test_windows_launchers.py -q` → FAIL.
- [ ] **Step 3: Implement.** Both: `POST` to path `/__zip` → read the body (limit as `ServeSync`), `ConvertFrom-SyncForm` (`$null` → 400 page), `Get-SyncZipPlan` (not 200 → `New-SyncZipPage`), `[LibraryZip]::TryReserve()` false → 503 page; else send `200`, `Content-Type: application/zip`, exact `Content-Length`, `Content-Disposition`, `Cache-Control: no-store`, then `[LibraryZip]::Start(<stream>, $plan.Entries, <closer>)` and mark the request handed off so `Serve`'s `finally` does not close it (if sending the headers throws, `Release()` and close as usual).
  `Open Library.bat`: stream `$res.OutputStream`, closer `$res` (`$res.SendChunked = $false`, `ContentLength64` set). The route goes before the `GET`/`HEAD`-only `405`.
  `Open Library (network).bat`: after `Gate`, before the generic `POST`→405; stream `$rq.Stream`, closer `$client`; set `$client.SendTimeout = 60000` (per write) before handing off; `Seen $ip $ua '__zip'` and one `Say "v $ip · $(DeviceKind $ua) — ZIP of $($plan.Entries.Count) books"` line.
  Checklist section: for each `.bat`, (1) in the catalog open a folder, ⋯ → Download as ZIP: the browser shows a percentage, the file opens in Explorer and 7-Zip; (2) `python3 tests/zip_contract.py http://127.0.0.1:<port> <library>` → `all ok` (network: from another computer with `--gated`, the 401 check); (3) while a big folder downloads on the phone, the catalog opens on the computer at once; (4) the library folder has no new files afterwards.
- [ ] **Step 4: Run** — `python3 -m pytest tests/test_windows_launchers.py -q` → pass.
- [ ] **Step 5: Commit** — `"Folder ZIP: POST /__zip in the Windows launchers, sent in the background"`

### Task 6: the catalog's menu item

**Files:**
- Modify: `make_server.py` (`#folderMenuItems` markup; ⋯ title/label in `renderFolders`; `openMenu`; the `#folderMenu` click handler; the arrow-key handler skips `[hidden]`/`:disabled` items; `#folderMenu [role=menuitem]` gets `display:flex; align-items:center; gap:8px` for the icon and a `:disabled` style with `color: var(--muted)`)
- Modify: `tests/reader/folders.mjs` (new part 17, numbered in its header comment)
- Modify: `README.md` (one line where folders are described: "download a folder's books as one ZIP (from the library's server)")

**Interfaces:**
- Consumes: `POST /__zip` with fields `name`, `book` (repeated); `folderBooks(map, f)`, `shelves()`, `liveFolders()`, `menuFor`, `closeMenu()` in the catalog script.
- Produces: `postZip(name: string, files: string[]) -> void` in the catalog script.

- [ ] **Step 1: Write the failing check** (part 17 of `tests/reader/folders.mjs`, on its own served library; add `zip-check`-style books whose names contain `#`, `&`, `%`, `+`, non-ASCII):
  - the menu's items in order: `rename`, `zip`, `delete`; the zip item's text `Download as ZIP`; ⋯ title `Rename, download or delete`;
  - an empty folder: the zip item is `disabled`, title `No books in this folder`;
  - a folder of 2 books: replace `HTMLFormElement.prototype.submit` to capture the form → `method` `post`, action ends with `/__zip`, `name` = the folder name, the `book` values = those books' `file`s; the menu is closed and the form removed from the page afterwards;
  - in the page, `fetch("__zip", { method: "POST", body: new URLSearchParams(<the captured fields>) })` → 200, `application/zip`, and the ZIP's entry names (read with the `jszip.min.js` the reader ships, loaded from `reader/`) equal the books' file names (Review Focus 1);
  - the catalog opened as `file://<LIB>/index.html`: the zip item is `hidden`.
- [ ] **Step 2: Run** — `node tests/reader/folders.mjs` → part 17 FAILs.
- [ ] **Step 3: Implement.** Markup: `<button type="button" role="menuitem" data-act="zip"><svg class="ic" aria-hidden="true"><use href="#i-download"/></svg>Download as ZIP</button>` between Rename and Delete; `hidden` set once at start when `!/^https?:$/.test(location.protocol)`. `openMenu(id)` for a folder sets `disabled` and `title` from `folderBooks(shelves(), {id}).length`. Click `zip`: `closeMenu(); postZip(menuFolderName(), folderBooks(shelves(), {id}).map(b => b.file))` (read the name and books before closing). `postZip`: a `form` (`method=post`, `action=new URL("__zip", location.href)`, `hidden`), one `input type=hidden name=name`, one `name=book` per file, append to `document.body`, `submit()`, remove.
- [ ] **Step 4: Run** — `node tests/reader/folders.mjs` → `ALL OK`; `python3 -m pytest tests -q --ignore=tests/test_engine.py` → pass.
- [ ] **Step 5: Commit** — `"Catalog: Download as ZIP in a folder's menu"`

### Task 7: whole-feature check

- [ ] **Step 1:** `python3 -m pytest -q tests` and `bash tests/reader/run.sh "<one book under Out/>"` → all pass; `node --test tests/sync/*.test.mjs` → pass.
- [ ] **Step 2:** By hand with `sh "launchers/Open Library.sh"` on a built test library: a folder of a few books downloads with a percentage in Chrome, opens in the system's archive tool.
- [ ] **Step 3:** Tell the owner the Windows checklist section (Task 5) is to be done by hand on Windows.
