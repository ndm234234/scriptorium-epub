# Share: a link to one book, for people with an account

## Intent

A person wants to send a book of the library to someone else who has an account in it (family,
friends): "look at this one". Books are shared by the whole library, folders and Favorites are
each person's own, so sharing is just **pointing at a book**: the link opens that book's page in
the other person's catalog, and they put it into their Favorites or a folder themselves.

## Goals (the owner's)

- A **Share** button on **every book card**, next to Read and Save (mockup option A).
- Shown **only when the catalog is open on an `https:` address** (the library's public address,
  where a link works for someone else); never on `http:` (localhost, a home IP) or `file:`.
- The icon is the **standard Android share icon** (Material "share": three dots joined by two
  lines).
- The link opens the book for a person with an account; they can add it to Favorites or a folder.

## Non-goals

- Links that work without an account (the library stays behind its sign-in).
- Saying who shared, a list of "shared with me", notifications.
- Any server change.

## Approaches (decided with the owner)

- **A. A `#book=<id>` mark on the catalog's own address, handled by the catalog — chosen.** No
  server change: the part after `#` never reaches a server, so it passes the sign-in gate and the
  service worker untouched (`signin.html` reloads the same address after signing in).
- B. A short server address `/b/<id>` redirecting to the catalog — dropped: a new route in all
  five servers (Python and the PowerShell twin) and the sign-in page, for a slightly shorter link.

## How it works

- **The link.** `location.origin + location.pathname + "#book=" + encodeURIComponent(b.id)`
  (the book's catalog id: survives renames and moves, like folders). Any other `#…` the page had
  is dropped.
- **Sharing.** A tap: if `navigator.share` exists, it is called with
  `{title: <book title>, text: "<title> — <author line>", url: <link>}`; a cancelled share does
  nothing. Otherwise the link alone is copied (*changed by the owner after trying it: the link alone pastes straight into an address bar*) with the clipboard and
  a short "Link copied" note shows for about 2 s (the catalog's existing note/toast if it has
  one). Copy failing: the note says "Couldn't copy the link".
- **The button.** In the card's actions row between Read and Save, the same size as Save, the
  share icon (`#i-share`, Material share shape), `aria-label`/`title` "Share". Absent when
  `location.protocol !== "https:"`.
- **Opening a link.** At start (after the catalog data is ready) and on `hashchange`: a
  `#book=<id>` that matches a book opens its book page as a click on its cover does (a history
  step, so Back returns to the catalog), then the mark is removed from the address with
  `history.replaceState` so a reload doesn't reopen it. Two files with the same id: the first in
  the catalog's data. No match: the catalog opens and a note says "This book is no longer in the
  library." (shown once).
- **Not signed in.** The gate's sign-in page keeps the address, `#book=` included; after signing
  in, the page reloads it and the catalog opens the book.

## Tests

- `tests/reader/share.mjs` (like `tests/reader/favorites.mjs`: its own library, its own server):
  on `http:` no Share button; on a real `https:` page (the dev server behind a throwaway
  self-signed certificate, Chrome started with `--ignore-certificate-errors`; *builder's choice
  how, but the check must load the real catalog over https*), every card has Share between Read
  and Save; `navigator.share` stubbed: called once with the exact title/text/url; without it: the
  clipboard holds the text and link, "Link copied" shows; opening `index.html#book=<id>`: that
  book's page is open, the hash is gone, Back shows the catalog; an unknown id: the note; a
  `hashchange` to another book opens it.
- The sign-in round trip: through the gated dev server (`library_sync.py --serve --gate`), a
  not-signed-in page at `#book=<id>` signs in and lands on the book page.

## Left to the builder

- The exact SVG path of the Material share icon (drawn in the catalog's icon style: stroke or
  fill as the other icons).
- Where the note is shown (reuse an existing catalog note if one fits).
