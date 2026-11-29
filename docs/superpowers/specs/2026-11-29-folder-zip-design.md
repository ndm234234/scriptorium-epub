# Folder ZIP: download all books of a folder as one file

## Intent

A person who has put books into a folder ("Holiday", "For the kids") wants to take them along in
one go: onto another device, an e-reader, a stick. Saving them one by one from each book page is
tedious. The open folder's **⋯** menu (today: Rename, Delete folder) gets **Download as ZIP**: the
library's server packs every book of that folder into one `.zip` and the browser downloads it.

The owner's concern: ZIP files must not pile up on the library computer. They don't: the archive
is never written to disk. The server builds it **while sending it**, book after book, straight
into the answer; nothing is left over, even when a download is cut off.

## Goals

- **Download as ZIP** in the ⋯ menu of an open folder, between Rename and Delete folder.
- One `.zip` with all books of the folder (the same books the grid shows for it), named after the
  folder: `Holiday.zip`.
- The browser shows **exact progress** (percent, time left): the server sends the exact size
  first (`Content-Length`).
- Works on every server the library ships: the Python dev server (`library_sync.py --serve`), both
  `.sh` launchers, both `.bat` launchers; on the phone as on the computer; behind the sign-in gate
  as everything else is.
- No file is written on the library computer, ever. Nothing to clean up.
- While one device downloads a ZIP, the library keeps answering everyone else (on Windows too).

## Non-goals

- ZIP of **All** or **Unfiled** (the owner: folders only). Those chips keep having no ⋯.
- Compression. Books go in **as they are** ("stored", ZIP method 0). An EPUB is already compressed
  inside, so deflating it again saves 1–5 %; the owner chose exact progress over that (with
  compression the size is not known before the end).
- Archives of 4 GiB or more, or of more than 65 535 entries (that needs ZIP64). Refused with a
  plain message instead (see below).
- Resuming a broken download (`Range`). Start again.
- Download from the reader, from the book page, of several chosen books, or from the device's
  offline cache when the server can't be reached.

## Anti-goals (a failure even if it "works")

- Any file left on the library computer (temp archives, partial files).
- The library hanging for other devices, or for the same phone's catalog, during a download.
- A ZIP that downloads to 100 % but is broken, or holds a book cut short or mixed up with another.
  When a book can't be sent as promised, the download must fail visibly instead.
- A book of the folder silently missing from the archive.
- A way to read any file of the computer through this route (`..`, absolute paths, `.sync/`,
  files that aren't books).
- The catalog getting busier for people who don't use folders.

## Constraints found in the code

- **Folders are not known to the server.** They are lists in the browser and the account's sync
  document (`epubLibrary:shelves`, see `2026-11-27-folders-design.md`). So the catalog sends the
  list of the folder's books (their `file` paths from the catalog data, relative to the library
  root) and the server packs those.
- **Two server code bases**, as with sync: Python (`launchers/library_sync.py`, used by
  `Open Library.sh`, `Open Library (network).sh` and the dev server) and PowerShell
  (`launchers/library-sync.ps1`, used by `Open Library.bat` and `Open Library (network).bat`).
  The ZIP writer goes into each shared file once; the launchers only route to it.
- **The Windows launchers answer one request at a time** (`Open Library.bat`: an `HttpListener`
  loop; `Open Library (network).bat`: its own loop over `TcpClient`s). Today that is invisible
  (a book is sent in a moment); a ZIP takes minutes over Wi-Fi. The owner chose: on Windows the
  ZIP is sent **in the background**, the main loop goes on at once.
- `library-sync.ps1` already compiles C# with `Add-Type` (PBKDF2). CRC-32 in plain PowerShell is
  far too slow; it must be C#.
- The `.bat` launchers send files with `ReadAllBytes`; the ZIP must not: books are read and sent
  in pieces (e.g. 64 KiB), whole books never held in memory, on any server.
- The service worker (`reader/sw.js`) ignores non-GET requests and paths starting with `/__`; it
  doesn't get in the way.
- The catalog opened as a file (`file://`) has no server.

## Approaches (decided with the owner)

- **A. Built on the fly into the answer — chosen.** No file on disk, so nothing to delete; the
  download starts at once.
- B. Built into a temp file in `.sync/`, sent, then deleted (plus a sweep of leftovers at start) —
  dropped: a wait before the download starts, disk space for a copy, and clean-up that can fail.
  Its one advantage (exact progress) A gets too, because the books go in uncompressed.
- C. Built in the browser (JSZip is in `reader/`) — dropped: the owner asked for the server, and a
  big folder doesn't fit in a phone's memory.

Compression: the owner first asked for maximum, then chose **no compression with exact progress**
once it was clear the two exclude each other (an "approximate" `Content-Length` breaks the
download: the browser waits for missing bytes or cuts the file).

Windows: the owner chose **sending in the background** over "the library is busy while a ZIP
downloads".

## How it works

### The request

`POST /__zip`, an ordinary HTML form post (`application/x-www-form-urlencoded`), so the
**browser's own download manager** takes the answer (progress, works on phones, nothing held in
the page's memory):

- `name` — the folder's name, for the file name.
- `book` — repeated, one per book: its `file` (the catalog's relative path, `/`-separated, not
  URL-encoded). The catalog sends each distinct file once.

The form goes to the current window (no `target`); an attachment answer doesn't leave the
catalog. An error answer is a small HTML page (see below) with a link back to the library.

Body limit: the sync routes' 8 MiB (`BODY_LIMIT`); over it, 413.

The gate: `/__zip` is not one of the open posts; from another device it needs a signed-in device
(the `libsess` cookie, sent with a same-site form post). This computer itself passes, as today.

### What the server checks, before sending anything

For each `book`:

1. The path, normalised **as text** against the library root, must stay inside it (no `..`, no
   absolute path, no drive letter, no backslash, no empty segment). Links are not followed for
   this check (no `realpath`): a book the owner linked into the library is served today by the
   static servers and goes into the ZIP too (*my call*, both servers the same). It must not be private (`.sync` segment: the existing
   `is_private` / `Test-SyncPrivate(File)`), must end in `.epub` (any case), and must be a regular
   file. A path failing 1 is **refused**: the whole request gets 400 (the catalog never sends
   such paths; this is someone poking).
2. A file that is simply **not there** (deleted or renamed since the catalog was built) is left
   out of the archive and named in a text file inside it, `Not found.txt` (UTF-8, one file path
   per line, CRLF). So no book goes missing silently.
3. The same file twice: once.

If no book is left: 404 with a page "None of the books of this folder were found on the library
computer. Rebuild the catalog."

Then the server stats every file once (size, modification time) and computes the archive's exact
size. Total 4 GiB or more, or more than 65 535 entries: 413 with a page "This folder is too large
for one ZIP (4 GB at most). Split it into smaller folders."

### The archive

Plain ZIP (APPNOTE 6.3), no ZIP64, method 0 (stored), one entry per book, in the order sent
(the catalog's order is fine):

- Entry name: the book's file name (last part of its path), UTF-8, general-purpose flag bit 11
  set. A name already used in this archive (case-insensitive) gets ` (2)`, ` (3)` ... before
  `.epub`. No folders inside the ZIP.
- Modification time: the file's, as DOS date/time in the computer's local time.
- CRC-32 is computed **while sending**, so each entry has a data descriptor (flag bit 3) after
  its data. The local header carries the real sizes (known from the stat) and CRC 0; the data
  descriptor (with signature `PK\7\8`) and the central directory carry the real CRC. *Builder
  check:* that the ZIPs open in Windows Explorer, 7-Zip, macOS Archive Utility and Python's
  `zipfile`; if one of them refuses stored entries with a data descriptor, fall back to a first
  pass that computes the CRCs before the headers are sent (two reads of each book) and drop bit 3.
- `Not found.txt` (when needed) is the last entry, stored, its CRC known up front.
- Central directory, end-of-central-directory record, no archive comment.

Both servers must produce **byte-identical** archives for the same files (same order, same
headers, same times), so a single test checks them against each other.

### The answer

- `200`, `Content-Type: application/zip`, `Content-Length:` the exact size,
  `Cache-Control: no-store`,
  `Content-Disposition: attachment; filename="<ASCII fallback>"; filename*=UTF-8''<percent-encoded>`.
- File name: the folder name with `\ / : * ? " < > |` and control characters replaced by `_`,
  trimmed of spaces and dots, at most 100 characters, then `.zip`; empty: `Folder.zip`. The
  ASCII fallback has every non-ASCII character replaced by `_`.
- Each book is read in pieces and sent as it is read, exactly the size the stat gave. If a file
  turns out shorter, longer, or can't be opened halfway (changed during the download), the server
  **stops and closes the connection**: the browser shows the download as failed. It never sends
  a different number of bytes than promised, and never pads. After each book its size and
  modification time are read again; if they differ from the stat (a book rewritten at the same
  size during the download), the connection is closed too, before that entry's data descriptor
  (*my call*: so an archive never holds half of one version and half of another).
- A client that goes away ends the sending quietly (no error in the launcher's window beyond one
  line, if the launcher logs downloads at all).

### Windows: in the background

`library-sync.ps1` gets a small C# class (compiled with `Add-Type`, like PBKDF2) that writes the
ZIP to a `Stream` on a **background thread**: CRC-32, the headers, the reading in pieces, closing
the connection at the end or on error. The PowerShell side does the request reading, the gate,
the checks and the plan (entries, sizes, times, names, total size), sends the answer's headers,
then hands the plan and the connection's stream to the class and returns to its loop at once.
(*Builder's choice:* a C# thread or a PowerShell runspace; the C# thread is the suggestion,
because no PowerShell code then runs off the main thread.)

- `Open Library.bat` (`HttpListener`): the listener context's response is closed by the
  background writer, not by `Serve`'s `finally`.
- `Open Library (network).bat` (`TcpClient`): the client is closed by the background writer; the
  launcher's send timeout must not cut a long download (a timeout per write, not per answer).
- At most **3** ZIPs at once per server; a fourth gets 503 "The library is sending other ZIP
  files right now. Try again in a minute." (Python servers: the same limit, for the same answer.)

The Python servers are threaded already (`ThreadingHTTPServer`); the ZIP is written in the
handler's own thread.

### The catalog

- The ⋯ menu of the open folder: **Download as ZIP** (a menuitem like the others, with the
  download icon the book page uses), between Rename and Delete folder. The ⋯ button's title and
  label become "Rename, download or delete".
- Not shown when the page isn't served over `http:`/`https:` (`file://`).
- The folder has no books: the item is shown disabled, titled "No books in this folder".
- A tap: the menu closes, a hidden form (built for the moment, then removed) posts `name` and the
  `book`s of `folderBooks(shelves(), folder)` to `/__zip` (resolved against the page's address,
  so a library served under a sub-path works too). Two files with the same book id are both in
  the folder, so both go.
- No progress of its own in the page: the browser shows it.

## Tests

Today no test starts a `.bat` server: `tests/test_windows_launchers.py` only reads their text and
`tests/windows-sync-checklist.md` covers them by hand (the build machine has no PowerShell). *My
call:* the same split here.

- **Automatic, on the `windows-latest` CI job:** a test that loads `library-sync.ps1` in
  `powershell.exe` (dot-sourced, no launcher, no browser), builds the ZIP of a fixture set into a
  `MemoryStream` / file through the same C# writer and plan code the launchers use, and compares
  it byte for byte with the Python writer's output; plus the checks and the error cases at the
  function level. Skipped where `powershell.exe` is missing.
- **By hand:** a new section in `tests/windows-sync-checklist.md` for both `.bat` launchers: a
  folder downloads in the browser with progress, the contract script (below) passes against the
  running launcher, and the catalog opens on another device while a ZIP downloads.
- **Server contract** (a new part next to `tests/sync_contract.py`, run automatically against
  `library_sync --serve` and both `.sh` launchers as the sync contract is, and runnable by hand
  against a `.bat` launcher with a URL, as `sync_contract.py` is): the answer's `Content-Length` equals the body's length; the body opens with
  `zipfile`, `testzip()` is clean, every entry equals its source file byte for byte; non-ASCII
  file names (fictional ones) and folder name come through; duplicate file names get ` (2)`;
  a missing file gives `Not found.txt`; nothing missing gives 404; `..`, an absolute path,
  `.sync/...`, a non-EPUB file give 400; from another device without sign-in: 401; the
  library's folder has no new files afterwards.
- **Not blocked** (Python servers automatically, `.bat` by hand): while a ZIP is being read
  slowly by one client, another request (`/index.html`) is answered at once.
- **A file changing mid-download** (Python automatically; the C# writer at the function level):
  truncating a book, or rewriting it at the same size, while it is being sent makes the
  connection close before `Content-Length` bytes arrive.
- **Catalog** (`tests/reader/folders.mjs`): the item is in the ⋯ menu, posts the folder's books
  and name, is absent on `file://`, disabled for an empty folder.

## Left to the builder

- C# thread vs runspace on Windows (C# thread suggested).
- Piece size, the exact wording of log lines in the launchers' windows (if any).
- Where in `library_sync.py` / `library-sync.ps1` the code sits, and how the launchers route to it.
- The order of the archive's entries (the catalog's order is fine).
