# Favorites: a built-in folder, a star on every cover

## Intent

Folders sort the library, but the books a person loves or is reading now deserve one tap, not a
trip to the book page and a folder list. **Favorites** is a folder that always exists, comes
first, and is filled from the **star on each book's cover** in the catalog grid.

## Goals (the owner's)

- Favorites behaves as an ordinary folder: its count, the ⋯ menu with **Download as ZIP**, a row
  in the book page's **Folders** sheet — but it **can't be renamed or deleted**.
- It comes **first** in the folder strip, before the person's folders.
- A **star in the top corner of every cover** (the owner chose option A of the mockups): one tap
  puts the book in Favorites (a filled gold star), the next takes it out (an empty star).
- The **Favorites chip shows only while Favorites holds a book**; nothing changes for people who
  never use it.

## Non-goals

- Favorites shared between people; an order of its own; a star in the reader.
- Anything on the servers (the shelves stay an opaque part of the sync document).

## Anti-goals

- A starred book losing its star on another device, or an unstarred one coming back.
- The catalog getting busier for people who never star a book.
- Favorites renamed or deleted from the current catalog.

## Approaches (decided with the owner)

- **A. A reserved folder inside the shelves map — chosen.** The folder under the fixed id
  `~fav` (user folders have ids `<base36>-<6 base36>`, and the catalog's own `~unfiled` view uses
  the same `~` style, so no clash) gets sync, merging, tombstone rules, counts, ZIP and the
  Folders sheet from the code that already does them for folders. Cost: a device still showing
  an older cached catalog sees it as a plain folder "Favorites" (and could rename or delete it)
  until the page reloads.
- B. A separate `favorites` part of the sync document — dropped: new merge code, and an older
  page's merge drops top-level parts it doesn't know (`KNOWN_TOP` in `reader/sync-merge.js`), so
  one old device could wipe Favorites on every device.
- C. A per-book flag in the prefs — dropped: Favorites would not be a folder.

## How it works

- **Storage.** `~fav` is a normal entry of `epubLibrary:shelves`
  (`{name, named, created, books: {bookId: {time} | {time, out: true}}}`), created on the first
  star. Starring and unstarring use the same per-book entries (with `time`, and `out: true` to
  take out) as ticking a folder, so the newest action wins across devices, as for folders.
- **Name.** The catalog always shows **"Favorites"**, whatever name is stored (an old page may
  have renamed it). A person's own folder can't be named "Favorites" (any case): the usual
  "name already used" message.
- **Not deletable.** The current catalog never offers Rename or Delete for `~fav`, and the shelves
  helpers refuse both for it. Today's merge keeps a deleted folder deleted forever, so one
  tombstone from an old cached page would end Favorites for a year: the merge
  (`reader/sync-merge.js`) **ignores tombstones for `~fav`** (it merges only its live copies; a
  tombstone alone gives an empty live Favorites), and a star on a missing `~fav` creates it
  (*my call, found while planning*).
- **The strip.** The Favorites chip — star icon, "Favorites", its count, gold — is first, shown
  while Favorites holds at least one book of this library, **or while it is the open folder**
  (unstarring the last book inside Favorites leaves the person on its empty view instead of
  jumping to All books; *my call*). The strip itself shows when the Favorites chip or any folder
  is there (today: any folder). Opening, Back, and "remembered as the open folder" work as for a
  folder.
- **Its ⋯.** The open Favorites chip gets ⋯ with **Download as ZIP** only (no Rename, no Delete);
  its title "Download".
- **The star.** *(Changed later the same day by the owner: the star moved under the cover, into the card's buttons row, Read | star | Share | Save, the size of Save; on phones up to 374 px wide Read shows its icon alone so the row fits.)* Originally: a round button in the cover's top right corner (the offline cloud stays bottom
  right), like the cloud in size and finger target.
  `aria-pressed` and a label "Add to Favorites" / "Remove from Favorites". It works everywhere
  the grid shows (All, a folder, Unfiled, grouped by author, search results), also on `file://`
  and without an account (like folders: this device only, joined to the account at sign-in).
  Inside the open Favorites, unstarring takes the book out of the list at once.
- **The book page.** The **Folders** sheet lists Favorites first, with the same tick as folders.
  The page's folder chips include Favorites (its chip opens it).
- **The card's folder line** ("in folders: …") leaves Favorites out: the star already says it.
- **Unfiled** ("books not in any folder"): Favorites counts as a folder, so a starred book is not
  unfiled (*my call*: it is "an ordinary folder").

## Tests

- `tests/sync/shelves.test.mjs`: the reserved id can't be created, renamed or removed through
  the folder functions the catalog uses for user folders; starring a tombstoned `~fav` revives
  it; two devices' stars and unstars merge by time.
- `tests/reader/folders.mjs` (or a new `favorites.mjs` next to it): no star tapped → no chip, the
  strip as before; a star → the chip appears first with count 1; unstar → gone; Favorites open:
  only starred books, unstar removes from the list and the empty view stays; ⋯ shows only
  Download as ZIP; the Folders sheet lists Favorites first; the card line leaves it out; a
  folder named "favorites" is refused; phone tap target ≥ 40 px; two phones on one account: a
  star on A shows on B after sync.

## Left to the builder

- Exact star icon (an SVG `#i-star` like the other icons), colours in the theme tokens (light
  and dark), the gold.
- Whether the shelves helpers get a small `FAV` constant and guards, or the catalog guards alone.
