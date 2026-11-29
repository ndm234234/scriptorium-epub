# Favorites Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A built-in folder "Favorites" (id `~fav`), first in the strip, filled from a star in the
top-right corner of every cover; it can't be renamed or deleted.

**Architecture:** `~fav` is an ordinary entry of the shelves map, so sync, counts, the Folders
sheet and Download as ZIP come from the folder code. `reader/shelves.js` gets the constant, a
`star()` edit and guards; `reader/sync-merge.js` never lets `~fav` be deleted; the catalog
(`make_server.py`) draws the star, the gold chip and a ⋯ with Download as ZIP only.

**Tech Stack:** plain JS (ES5 style in `reader/*.js`, modern JS in the catalog script inside
`make_server.py`), Node 22 `node:test`, CDP checks in `tests/reader/*.mjs`.

**Spec:** `docs/superpowers/specs/2026-11-29-favorites-design.md`

## Global Constraints

- Reserved id exactly `~fav`; shown name exactly `Favorites` (whatever name is stored).
- UI copy (exact): star labels `Add to Favorites` / `Remove from Favorites`; Favorites ⋯ title `Download`, label `Download "Favorites"`.
- No server changes. No change for people who never star a book (strip hidden as today when there are no folders and no favorites).
- `reader/*.js` keep their ES5 style (`var`, `function`), as the files are.
- Docs, code, comments, UI copy and commits in English; made-up book names in tests.
- Commit straight to `main`; end each commit message with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A star tapped quickly twice (on, off) must leave the book out, on this device and after sync (later time wins; equal time: out wins, as for folders). (Task 1 merge test.)
2. A device with an older cached catalog deleting "Favorites": after the next sync the current catalog still shows Favorites with the books starred later. (Task 1 merge test.)
3. The star must not open the book page or the reader (it sits on the cover link). (Task 2 check.)
4. In dark theme the empty star must still be visible on a dark cover. (Task 2: the star sits on the same light round background as the cloud.)
5. A person whose only "folder" is Favorites: the strip shows Favorites, Unfiled and All, and Unfiled counts the books with no star. (Task 2 check.)

---

### Task 1: Favorites in the shelves helpers and the merge

**Files:**
- Modify: `reader/shelves.js`
- Modify: `reader/sync-merge.js` (`mergeFolder`, `mergeShelves`)
- Test: `tests/sync/shelves.test.mjs`, `tests/sync/merge.test.mjs`

**Interfaces:**
- Produces (on `globalThis.LibraryShelves`):
  - `FAV = '~fav'`, `FAV_NAME = 'Favorites'`
  - `star(map, bookId, on, now) -> map` — creates `~fav` as `{name: 'Favorites', named: now, created: now, books: {}}` when it is missing or a tombstone, then sets the book entry as `setBook` does
  - `list(...)`: `~fav` (when live) comes **first**, with `name: 'Favorites'`; the rest sorted as today
  - `checkName(...)`: a name equal (by `compare`) to `Favorites` is `{error: 'taken'}` whether or not `~fav` exists; `~fav`'s stored name is never compared
  - `rename(map, '~fav', ...) -> {error: 'fixed'}`; `remove(map, '~fav', now) -> ` an unchanged clone
- Produces (sync-merge): for the id `~fav`, `mergeFolder` drops tombstones; if only tombstones are left the result is `{name: 'Favorites', named: 0, created: 0, books: {}}`.

- [ ] **Step 1: Write the failing tests**
  - `shelves.test.mjs`: `star on an empty map creates Favorites first`: `S.star({}, BOOK, true, 5)` → `S.list(m, all, compare)[0]` is `{id: '~fav', name: 'Favorites', books: [BOOK]}`; with a user folder "Holiday", Favorites is still first; `star off` → `S.has(m, '~fav', BOOK) === false` and the entry is `{time, out: true}`; `star on a tombstone revives`: `S.star({'~fav': {deleted: 3}}, BOOK, true, 5)` → has; `Favorites is a taken name`: `S.create({}, 'favorites', 1, compare).error === 'taken'`; `S.rename(S.star({}, BOOK, true, 1), '~fav', 'X', 2, compare).error === 'fixed'`; `S.remove(m, '~fav', 9)` deepEquals `m`; a stored name "Renamed" on `~fav` lists as `Favorites`.
  - `merge.test.mjs`: `shelves: Favorites can't be deleted`: A has `~fav` live with BOOK `{time: 5}`, B has `~fav: {deleted: 9}` → merged `~fav` is live and holds BOOK; both sides only tombstones → `{name: 'Favorites', named: 0, created: 0, books: {}}`; `star on then off at the same time on two devices`: `{time: 5}` vs `{time: 5, out: true}` → out wins (Review Focus 1).
- [ ] **Step 2: Run** — `node --test tests/sync/shelves.test.mjs tests/sync/merge.test.mjs` → the new tests FAIL.
- [ ] **Step 3: Implement** the interfaces above. `mergeShelves` passes the id to `mergeFolder`.
- [ ] **Step 4: Run** — `node --test tests/sync/*.test.mjs` → all pass.
- [ ] **Step 5: Commit** — `"Folders: Favorites, a folder that can't be renamed or deleted"`

### Task 2: the star and the Favorites chip in the catalog

**Files:**
- Modify: `make_server.py` (CSS near `.where`; `#i-star` SVG symbol near `#i-download`; `card()`; `cardFolders`; `renderFolders` / `chipLabel`; `openMenu` and the `#folderMenu` items; README not needed)
- Create: `tests/reader/favorites.mjs` (built like `tests/reader/folders.mjs`: its own library from `Out/`, its own `library_sync.py --serve`; header comment listing its parts)
- Modify: `tests/reader/run.sh` (run `favorites.mjs` next to `folders.mjs`)

**Interfaces:**
- Consumes: Task 1 (`Shelves.FAV`, `Shelves.FAV_NAME`, `Shelves.star`, `list` order).

- [ ] **Step 1: Write the failing check** `tests/reader/favorites.mjs` on a phone:
  1. no stars, no folders: no star chip, the strip hidden; every cover has a star button `aria-pressed="false"`, label `Add to Favorites`, ≥ 40 px hit area (incl. its `::after`), in the top-right corner, the cloud still bottom-right;
  2. tap a star: it is `aria-pressed="true"`, label `Remove from Favorites`; the strip shows `Favorites` first with count 1, then Unfiled (count = books − 1) and All (Review Focus 5); the page did not navigate and no book page opened (Review Focus 3);
  3. open Favorites: only the starred book; untap its star: the list is empty with the empty-folder text, the Favorites chip still there while open; tap All: the chip and the strip are gone;
  4. star two books, open Favorites, ⋯: only `Download as ZIP` (no Rename, no Delete), ⋯ title `Download`;
  5. the book page's Folders sheet lists `Favorites` first, ticked for a starred book; unticking there clears the star on the card;
  6. a card's folder line never names Favorites; a user folder named `favorites` is refused with the "already used" message;
  7. two phones on one account: a star on A shows on B after sync; A unstars, B (offline) stars another book; both synced: Favorites holds only B's book on both;
  8. dark theme: the empty star's background is the same light round as the cloud's (computed style equal).
- [ ] **Step 2: Run** — `node tests/reader/favorites.mjs` → FAILs.
- [ ] **Step 3: Implement.**
  - Star: `el("button", {class: "fav", type: "button", "aria-pressed", "aria-label", title: <same>, on: e => { e.preventDefault(); e.stopPropagation(); saveShelves(Shelves.star(shelves(), b.id, !on, Date.now())); }}, icon("star"))` appended to `.shelf` for every card when `Shelves` exists; CSS like `.where` but `top: 7px` instead of `bottom`; filled gold (`--fav` token, light and dark) when pressed, outline when not.
  - Strip: the Favorites chip (star icon, `Favorites`, count, class `ffav`, gold when pressed) comes from `liveFolders` (first); drop it from the strip when its count is 0 and it isn't the open folder; the strip shows when anything but Unfiled/All is left.
  - ⋯ on the open Favorites: hide `rename` and `delete` items, title/label as in Global Constraints; for other folders the menu stays as today.
  - `cardFolders`: leave `Shelves.FAV` out.
- [ ] **Step 4: Run** — `node tests/reader/favorites.mjs` and `node tests/reader/folders.mjs` and `node tests/reader/book-folders.mjs` → `ALL OK`; `python3 -m pytest -q tests --ignore=tests/test_engine.py` → pass.
- [ ] **Step 5: Commit** — `"Catalog: a star on every cover puts the book in Favorites"`
