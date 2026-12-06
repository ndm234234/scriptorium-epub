// Favorites in the catalog: a star on every cover, and the Favorites folder in the strip, in headless
// Chrome on a phone.
//   node tests/reader/favorites.mjs [base]
// The check builds a library of its own (6 books copied from Job/Publish/ under made-up names, a catalog
// made by make_server.py, served by its own library_sync.py on a free port), so [base] is not
// needed and not used; it is accepted so the check can be called like the others.
//   1. no stars, no folders: no chip, the strip hidden; every card has an empty star (label "Add to
//      Favorites", finger-sized) under the cover right after Read, the cloud still bottom right on the cover
//   2. a tap on a star: pressed, "Remove from Favorites"; the strip shows Favorites first (1), Unfiled,
//      All; the page did not navigate and no book page opened
//   3. Favorites open: only the starred book; unstar it: the empty text, the chip stays while open;
//      All books: the chip and the strip are gone
//   4. Favorites open with books: its ⋯ has only Download as ZIP (title "Download")
//   5. the book page's Folders sheet lists Favorites first, ticked for a starred book; unticking
//      clears the star on the card
//  5b. the book page has a star after Folders (the phone's bar still fits at 390 and 320 px): a tap
//      stars the book (the page stays, its Favorites chip appears, the card's star follows), a second clears it
//   6. a card's folder line never names Favorites; a folder named "favorites" is refused
//   7. two phones, one account: a star on A shows on B; A unstars, B (offline) stars another book:
//      after both sync, Favorites holds only B's book on both
//   9. the keyboard: Space and Enter on a star keep the focus on that star (no book page); unstarred inside
//      Favorites the focus goes to the next card's star, else the previous one's, else the Favorites chip
//  11. before any star the Folders sheet lists Favorites (unticked; ticking stars the card); with an older cached
//      shelves.js (no FAV, no star) the page has no stars and the strip is as folders were, no errors
//   9b. starred inside Unfiled the card leaves: the focus goes to the next card's star (across author groups),
//      else the previous, else the Unfiled chip
//  10. an empty open Favorites: its ⋯ menu takes the focus and Esc closes it; opened as file://, Favorites has no ⋯
//   8. dark theme: a starred book's star is filled with the dark gold, an empty one is an outline
//  12. a card's Folders button (next to the star): the same Folders box without opening the book page; on a
//      phone a sheet (Back closes it), a new folder made there holds the book, untick and tick; on a computer
//      a popover under the button, moved to another card's button, Esc gives the focus back; unticked inside
//      the open folder the card leaves and the box stays
import { mkdtempSync, mkdirSync, copyFileSync, readdirSync, readFileSync, statSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { launch, sleep } from "./cdp.mjs";
const ROOT = ".";
let fails = 0;
const ok = (c, msg) => { console.log((c ? "  ok   " : "  FAIL ") + msg); if (!c) fails++; };

// ---- a library of its own
const epubs = dir => readdirSync(dir).flatMap(n => { const f = join(dir, n);
  return statSync(f).isDirectory() ? epubs(f) : n.endsWith(".epub") ? [f] : []; });
const LIB = mkdtempSync(join(tmpdir(), "epub-favorites-"));
const NAMES = [];
epubs(join(ROOT, "Job/Publish")).slice(0, 6).forEach((src, i) => {
  const name = `Jane Doe/Jane Doe - A Quiet Harbour ${String(i + 1).padStart(2, "0")}.epub`;
  mkdirSync(join(LIB, "Jane Doe"), { recursive: true }); copyFileSync(src, join(LIB, name)); NAMES.push(name);
});
const server = spawn("python3", [join(ROOT, "launchers/library_sync.py"), "--serve", LIB, "--port", "0"], { stdio: ["ignore", "pipe", "ignore"] });
process.on("exit", () => { try { server.kill("SIGKILL"); } catch {} try { rmSync(LIB, { recursive: true, force: true }); } catch {} });
if (NAMES.length < 6) { console.log("FAIL: Job/Publish/ has too few books"); process.exit(1); }
const built = spawnSync("python3", [join(ROOT, "make_server.py"), LIB], { encoding: "utf8" });
ok(built.status === 0, "catalog built for the check");
const PORT = await new Promise(res => {
  let out = "";
  server.stdout.on("data", x => { out += x; const m = /Library: http:\/\/127\.0\.0\.1:(\d+)\//.exec(out); if (m) res(+m[1]); });
  server.on("exit", () => res(0));
});
if (!PORT) { console.log("FAIL: library_sync.py did not start"); process.exit(1); }
const CAT = `http://127.0.0.1:${PORT}/index.html`;

// ---- helpers
const LISTED = "document.querySelectorAll('#list .book').length > 0 || !!document.querySelector('#list .empty')";
const catalog = async d => { await d.goto("about:blank"); await d.goto(CAT); await d.waitFor(LISTED, 20000); };
const cards = d => d.eval("document.querySelectorAll('#list .book').length");
const chips = d => d.eval("[...document.querySelectorAll('#folders button.fchip')].map(b => [...b.childNodes].map(n => n.textContent.trim()).filter(Boolean).join(' '))");
const stored = d => d.eval("JSON.parse(localStorage.getItem('epubLibrary:shelves') || '{}')");
const spot = (d, sel) => d.eval(`(e => { if (!e) return null; e.scrollIntoView({ block: "center" });
  const r = e.getBoundingClientRect(); return r.width ? [r.left + r.width / 2, r.top + r.height / 2] : null; })(${sel})`);
const tapAt = async (d, sel, what) => { const at = await spot(d, sel); if (!at) { ok(false, `${what} is on the screen`); return; } await d.tap(...at); };
const fileSel = n => `[...document.querySelectorAll('#list .book')].find(a => decodeURIComponent(a.dataset.key).endsWith(${JSON.stringify(n)}))`;
const book = n => `Jane Doe - A Quiet Harbour ${String(n).padStart(2, "0")}.epub`;
const starSel = n => `(a => a && a.querySelector('.fav'))(${fileSel(book(n))})`;
const tapStar = async (d, n) => { await tapAt(d, starSel(n), `the star of book ${n}`); await sleep(300); };
const pressed = (d, n) => d.eval(`(b => b && b.getAttribute('aria-pressed'))(${starSel(n)})`);
const tapChip = (d, id) => tapAt(d, `document.querySelector('#folders button.fchip[data-folder="${id}"]')`, `chip ${id}`);
const shown = async (d, n) => { try { await d.waitFor(`document.querySelectorAll('#list .book').length === ${n}`, 3000); } catch {} };
const openBook = async (d, n) => {
  await tapAt(d, `(a => a && a.querySelector('.cover'))(${fileSel(book(n))})`, `the cover of book ${n}`);
  try { await d.waitFor("!document.getElementById('detail').hidden", 3000); } catch {}
  await sleep(500);
};
const back = async d => { await d.eval("setTimeout(() => history.back())"); await sleep(600); };
const keys = d => d.eval("[...document.querySelectorAll('#list .book')].map(a => decodeURIComponent(a.dataset.key).split('/').pop()).sort().join()");
const key = (d, k, code, vk, text) => d.send("Input.dispatchKeyEvent", { type: "keyDown", key: k, code, windowsVirtualKeyCode: vk, ...(text ? { text } : {}) })
  .then(() => d.send("Input.dispatchKeyEvent", { type: "keyUp", key: k, code, windowsVirtualKeyCode: vk }));
const space = d => key(d, " ", "Space", 32, " "), enter = d => key(d, "Enter", "Enter", 13, "\r");
const focusStar = (d, n) => d.eval(`${starSel(n)}.focus()`);
const onStar = (d, n) => d.eval(`document.activeElement === ${starSel(n)}`);
const PICK = "!document.getElementById('folderPick').hidden";
const tapFolders = async d => { await tapAt(d, "document.getElementById('folderBtn')", "the Folders button"); try { await d.waitFor(PICK, 2000); } catch {} };
const rows = d => d.eval("[...document.querySelectorAll('#folderPick label')].map(l => [l.textContent.trim(), l.querySelector('input[type=checkbox]').checked])");

const d = await launch({ width: 390, height: 844, touch: true });
// a phone that is "the installed app" (navigator.standalone), where the cloud (offline) button is on the covers
const appCatalog = async () => {
  const c = await launch({ width: 390, height: 844, touch: true });
  await c.send("Page.addScriptToEvaluateOnNewDocument", { source: "Object.defineProperty(navigator, 'standalone', { get: () => true });" });
  await c.goto(CAT); await c.waitFor(LISTED, 20000);
  await c.waitFor("!!document.querySelector('#list .where')", 10000);
  return c;
};

// ======== 1. no stars
await catalog(d);
ok(await d.eval("localStorage.getItem('epubLibrary:shelves')") === null, "nothing stored");
ok(await d.eval("document.getElementById('folders').hidden"), "no stars, no folders: the strip is hidden");
ok(await d.eval("!document.querySelector('#folders .ffav')"), "no Favorites chip");
ok(await cards(d) === 6, "6 books");
const C = await appCatalog();
const geo = await C.eval(`(() => [...document.querySelectorAll('#list .book')].map(a => {
  const s = a.querySelector('.shelf').getBoundingClientRect(), f = a.querySelector('.actions .fav'), w = a.querySelector('.where');
  if (!f) return null;
  const r = f.getBoundingClientRect(), wr = w && w.getBoundingClientRect(), row = [...f.parentNode.children];
  return { pressed: f.getAttribute('aria-pressed'), label: f.getAttribute('aria-label'), title: f.title,
    size: [r.width, r.height], save: (q => q && [q.width, q.height])(a.querySelector('.act.save') && a.querySelector('.act.save').getBoundingClientRect()), below: r.top >= s.bottom, afterRead: row.indexOf(f) === 1 && row[0].classList.contains('go'),
    onCover: !!a.querySelector('.shelf .fav'), cloudBottom: wr ? s.bottom - wr.bottom : null, cloudRight: wr ? s.right - wr.right : null };
}))()`);
ok(geo.every(g => g), "every card has a star button in its buttons row");
ok(geo.every(g => g.pressed === "false" && g.label === "Add to Favorites" && g.title === "Add to Favorites"), "each star: not pressed, label and title 'Add to Favorites'");
ok(geo.every(g => g.size[1] >= 30 && g.save && Math.abs(g.size[0] - g.save[0]) < 2 && g.size[1] === g.save[1]), `each star is a button the size of Save (${geo[0].size} vs ${geo[0].save})`);
ok(geo.every(g => g.below && g.afterRead && !g.onCover), "the star is under the cover, right after Read, none on the cover");
ok(geo.every(g => g.cloudBottom !== null && g.cloudBottom < 14 && g.cloudRight < 14), `the cloud stays bottom right (${geo[0].cloudBottom}, ${geo[0].cloudRight})`);

// ======== 2. a star
const href0 = await d.eval("location.href");
await tapStar(d, 2);
ok(await pressed(d, 2) === "true", "tap: the star is pressed");
ok(await d.eval(`${starSel(2)}.getAttribute('aria-label')`) === "Remove from Favorites", "label: Remove from Favorites");
ok(await d.eval("location.href") === href0 && await d.eval("document.getElementById('detail').hidden"), "the page did not navigate, no book page opened");
ok(JSON.stringify(await chips(d)) === JSON.stringify(["Favorites 1", "Unfiled 5", "All"]), `strip: Favorites 1, Unfiled 5, All (${(await chips(d)).join(" | ")})`);
ok(await d.eval("!document.getElementById('folders').hidden"), "the strip is shown");
ok(await d.eval("document.querySelector('#folders .fchip').dataset.folder") === "~fav", "Favorites is first");
ok(await cards(d) === 6, "All books still shows 6");
const gold = await d.eval(`getComputedStyle(${starSel(2)}.querySelector('.ic')).fill`);
ok(gold !== "none" && gold !== "rgba(0, 0, 0, 0)", `a starred star is filled (${gold})`);

// ======== 3. Favorites open
await tapChip(d, "~fav"); await shown(d, 1);
ok(await cards(d) === 1 && await keys(d) === book(2), `Favorites open: only book 2 (${await keys(d)})`);
ok(await d.eval("document.getElementById('count').textContent") === "1 book in Favorites", "count: 1 book in Favorites");
ok(await d.eval("document.querySelector('#folders .fopen .flabel').textContent") === "Favorites", "its chip is named Favorites");
await tapStar(d, 2);
await shown(d, 0);
ok(await cards(d) === 0 && await d.eval("!!document.querySelector('#list .empty')"), "unstarred inside Favorites: the list is empty with the empty-folder text");
ok(await d.eval("document.querySelector('#list .empty').textContent.trim()") === "Tap the star under a cover to add a book here."
  && await d.eval("!!document.querySelector('#list .empty svg use[href=\"#i-star\"], #list .empty .ic-star')"), "the empty Favorites: its own text, with the star icon");
ok(JSON.stringify(await chips(d)) === JSON.stringify(["Favorites 0", "Unfiled 6", "All"]) && await d.eval("!document.getElementById('folders').hidden"), `the chip stays while open (${(await chips(d)).join(" | ")})`);
await tapAt(d, "document.querySelector('#folders button.fmore')", "the empty Favorites' ⋯");
try { await d.waitFor("!document.getElementById('folderMenu').hidden", 2000); } catch {}
ok(await d.eval("document.activeElement.id") === "folderMenuItems", "empty Favorites: the menu takes the focus");
await key(d, "Escape", "Escape", 27);
ok(await d.eval("document.getElementById('folderMenu').hidden"), "empty Favorites: Esc closes the menu");
await tapChip(d, ""); await shown(d, 6);
ok(await cards(d) === 6, "All books: 6");
ok(await d.eval("document.getElementById('folders').hidden") && await d.eval("!document.querySelector('#folders .ffav')"), "All books: the chip and the strip are gone");

// ======== 4. the ⋯ of Favorites
await d.eval(`localStorage.setItem("epubLibrary:shelves", JSON.stringify({ f1: { name: "To read", named: 1, created: 1, books: {} } }))`);
await catalog(d);
await tapStar(d, 1); await tapStar(d, 3);
await tapChip(d, "~fav"); await shown(d, 2);
await tapAt(d, "document.querySelector('#folders button.fmore')", "Favorites' ⋯");
try { await d.waitFor("!document.getElementById('folderMenu').hidden", 2000); } catch {}
ok(await d.eval("document.querySelector('#folders button.fmore').title") === "Download", "⋯ title: Download");
ok(await d.eval("document.querySelector('#folders button.fmore').getAttribute('aria-label')") === 'Download "Favorites"', "⋯ label: Download \"Favorites\"");
const items = await d.eval("[...document.querySelectorAll('#folderMenu [role=menuitem]')].filter(e => e.offsetParent).map(e => e.textContent.trim())");
ok(JSON.stringify(items) === JSON.stringify(["Download as ZIP"]), `the menu: only Download as ZIP (${items})`);
ok(await d.eval("document.activeElement.dataset.act") === "zip", "the focus is on Download as ZIP");
await d.eval("document.querySelector('#folders button.fmore').click()");
// a user folder keeps its full menu, with no reload since Favorites' menu hid Rename and Delete
await tapChip(d, "f1");
await tapAt(d, "document.querySelector('#folders button.fmore')", "the user folder's ⋯");
try { await d.waitFor("!document.getElementById('folderMenu').hidden", 2000); } catch {}
ok(JSON.stringify(await d.eval("[...document.querySelectorAll('#folderMenu [role=menuitem]')].filter(e => e.offsetParent).map(e => e.dataset.act)")) === JSON.stringify(["rename", "zip", "delete"]),
   "another folder: Rename, Download as ZIP, Delete folder as before");
ok(await d.eval("document.querySelector('#folders button.fmore').title") === "Rename, download or delete", "another folder: ⋯ title as before");
await d.eval("document.querySelector('#folders button.fmore').click()");

// ======== 5. the book page's Folders sheet
await tapChip(d, ""); await shown(d, 6);
await openBook(d, 1);
await tapFolders(d);
const r5 = await rows(d);
ok(r5[0] && r5[0][0] === "Favorites" && r5[0][1] === true, `Folders: Favorites first, ticked (${JSON.stringify(r5)})`);
await tapAt(d, "[...document.querySelectorAll('#folderPick label')][0]", "the Favorites row");
await sleep(300);
ok((await rows(d))[0][1] === false, "unticked in the sheet");
await back(d); await back(d);
ok(await pressed(d, 1) === "false", "the card's star is clear after the untick");
ok(JSON.stringify(await chips(d)) === JSON.stringify(["Favorites 1", "To read 0", "Unfiled 5", "All"]), `strip: Favorites 1 (book 3), To read 0 (${(await chips(d)).join(" | ")})`);

// ======== 5b. the star on the book page
const PSTAR = "document.getElementById('pageStar')";
const pstar = d => d.eval(`(s => s && [s.getAttribute('aria-pressed'), s.getAttribute('aria-label'), s.title])(${PSTAR})`);
await openBook(d, 1);
ok(JSON.stringify(await pstar(d)) === JSON.stringify(["false", "Add to Favorites", "Add to Favorites"]), `book page: a clear star next to Folders (${await pstar(d)})`);
ok(await d.eval(`${PSTAR}.previousElementSibling === document.getElementById('folderBtn')`), "book page: the star right after Folders");
for (const width of [390, 320]) {   // the phone's bar of buttons still fits
  await d.send("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 2, mobile: true }); await sleep(300);
  ok(await d.eval("(r => r.scrollWidth <= r.clientWidth)(document.querySelector('#detail .dact'))"), `book page ${width} px: the buttons fit`);
}
await d.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true }); await sleep(300);
await tapAt(d, PSTAR, "the book page's star"); await sleep(300);
ok((await pstar(d))[0] === "true" && (await pstar(d))[1] === "Remove from Favorites", "book page: a tap stars the book");
ok(!(await d.eval("document.getElementById('detail').hidden")), "book page: still open");
ok(await d.eval("!!document.querySelector('#detail .dfolders .ftag[data-folder=\"~fav\"]')"), "book page: the Favorites chip appears");
await back(d);
ok(await pressed(d, 1) === "true", "the card's star is pressed too");
ok((await chips(d))[0] === "Favorites 2", `strip: Favorites 2 (${(await chips(d)).join(" | ")})`);
await openBook(d, 1);
await tapAt(d, PSTAR, "the book page's star"); await sleep(300);
ok((await pstar(d))[0] === "false", "book page: a second tap clears it");
await back(d);
ok(await pressed(d, 1) === "false" && (await chips(d))[0] === "Favorites 1", "the card's star is clear again, Favorites 1");

// ======== 6. the card's folder line, the name
await d.eval(`(() => { const m = JSON.parse(localStorage.getItem("epubLibrary:shelves")); m.f1.books[books.find(b => b.file.endsWith(${JSON.stringify(book(3))})).id] = { time: 5 };
  localStorage.setItem("epubLibrary:shelves", JSON.stringify(m)); })()`);
await catalog(d);
const line = await d.eval(`(a => { const l = a.querySelector('.bfolders'); return l ? [l.textContent.trim(), l.title] : null; })(${fileSel(book(3))})`);
ok(line && line[0] === "To read" && !/Favorites/.test(line[1]), `book 3 is starred and in To read: its line names only To read (${JSON.stringify(line)})`);
await tapChip(d, "~fav"); await shown(d, 1);
await tapChip(d, ""); await shown(d, 6);
await tapPlusAndName(d, "favorites");
async function tapPlusAndName(dd, name) {
  await tapAt(dd, "document.querySelector('#folders button.fadd')", "＋");
  try { await dd.waitFor("!document.getElementById('folderMenu').hidden", 2000); } catch {}
  await dd.eval(`(() => { const e = document.getElementById('folderMenuName'); e.value = ${JSON.stringify(name)}; e.dispatchEvent(new Event('input'));
    e.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })); })()`);
  await sleep(300);
}
const err = await d.eval("document.getElementById('folderMenuErr').textContent");
ok(/already have a folder/i.test(err), `a folder named "favorites" is refused (${err})`);
ok(Object.values(await stored(d)).filter(f => !f.deleted && /^favorites$/i.test(f.name)).length === 1, "no second Favorites made");
await d.eval("document.querySelector('#folders button.fadd').click()");

// ======== 9. the keyboard
{
  const nobook = () => d.eval("document.getElementById('detail').hidden");
  await tapChip(d, ""); await shown(d, 6);
  await focusStar(d, 5); await space(d); await sleep(300);
  ok(await pressed(d, 5) === "true" && await onStar(d, 5) && await nobook(), "Space on a star: starred, the focus stays on it, no book page");
  await enter(d); await sleep(300);
  ok(await pressed(d, 5) === "false" && await onStar(d, 5) && await nobook(), "Enter on a star: unstarred, the focus stays on it, no book page");
  await space(d); await sleep(300);   // Favorites: books 3 and 5
  await tapChip(d, "~fav"); await shown(d, 2);
  await focusStar(d, 3); await space(d); await sleep(300);
  ok(await cards(d) === 1 && await onStar(d, 5), "unstar inside Favorites: the focus goes to the next card's star");
  await space(d); await sleep(300);
  ok(await cards(d) === 0 && await d.eval("document.activeElement === document.querySelector('#folders .fchip[data-folder=\"~fav\"]')"), "the last one: the focus goes to the Favorites chip");
  await tapChip(d, ""); await shown(d, 6);
  await focusStar(d, 3); await space(d); await sleep(300); await focusStar(d, 5); await space(d); await sleep(300);
  await tapChip(d, "~fav"); await shown(d, 2);
  await focusStar(d, 5); await space(d); await sleep(300);
  ok(await cards(d) === 1 && await onStar(d, 3), "unstar the last card inside Favorites: the focus goes to the previous card's star");
  await space(d); await sleep(300);
  await tapChip(d, ""); await shown(d, 6);
}

// ======== 9b. starred inside Unfiled: the card leaves, the focus goes on (groups by author crossed)
{
  // books 4-6 get another author, so "Group by author" makes two groups: 1, 2 | 4, 5, 6 (3 is in a folder)
  await d.eval(`books.forEach((b, i) => { if (i >= 3) b.authors = ["Zed Writer"]; }); 0`);
  await tapChip(d, ""); await shown(d, 6);
  await d.eval("document.getElementById('sort').value = 'title'; document.getElementById('sort').dispatchEvent(new Event('change')); document.getElementById('group').click(); 0");
  await tapChip(d, "~unfiled"); await sleep(300);
  const order = () => d.eval("[...document.querySelectorAll('#list .book')].map(a => +decodeURIComponent(a.dataset.key).slice(-7, -5))");
  const o = await order(), gs = await d.eval("[...document.querySelectorAll('#list .grid')].map(g => g.children.length)");
  ok(o.length === 5 && gs.length >= 2, `Unfiled, grouped: several groups (${gs}, ${o})`);
  const last1 = o[gs[0] - 1], first2 = o[gs[0]];   // the group's last card, the next group's first
  await focusStar(d, last1); await space(d); await sleep(300);
  ok(await cards(d) === 4 && await onStar(d, first2), "starred in Unfiled: the card is gone, the focus goes to the next card's star across the author groups");
  const o2 = await order(), tail = o2[o2.length - 1], before = o2[o2.length - 2];
  await focusStar(d, tail); await space(d); await sleep(300);
  ok(await onStar(d, before), "the last card of the last group: the focus goes to the previous card's star");
  for (const n of await order()) { await focusStar(d, n); await space(d); await sleep(300); }
  ok(await cards(d) === 0 && await d.eval(`document.activeElement === document.querySelector('#folders .fchip[data-folder="~unfiled"]')`), "the last unfiled card: the focus goes to the Unfiled chip");
  await d.eval("document.getElementById('group').click(); 0");
  await tapChip(d, "~fav"); await shown(d, 5);
  for (const n of [1, 2, 4, 5, 6]) { await focusStar(d, n); await space(d); await sleep(200); }
  await tapChip(d, ""); await shown(d, 6);
}

// ======== 11. the Folders sheet before any star; an older cached shelves.js
{
  const E = await launch({ width: 390, height: 844, touch: true });
  await catalog(E);
  ok(await E.eval("localStorage.getItem('epubLibrary:shelves')") === null, "fresh phone: nothing stored");
  await openBook(E, 1);
  await tapFolders(E);
  const r = await rows(E);
  ok(r.length === 1 && r[0][0] === "Favorites" && r[0][1] === false, `no star yet: the Folders sheet lists Favorites, unticked (${JSON.stringify(r)})`);
  await tapAt(E, "[...document.querySelectorAll('#folderPick label')][0]", "the Favorites row");
  await sleep(300);
  const r2 = await rows(E);
  ok(r2.length === 1 && r2[0][0] === "Favorites" && r2[0][1] === true, `ticked: still one Favorites row, ticked (${JSON.stringify(r2)})`);
  await back(E); await back(E);
  ok(await pressed(E, 1) === "true", "ticking it in the sheet starred the card");
  E.close();

  // the new catalog, the old shelves.js: no FAV, no star (the service worker serves it cache-first)
  const O = await launch({ width: 390, height: 844, touch: true });
  await O.send("Page.addScriptToEvaluateOnNewDocument", { source: `window.__errs = []; addEventListener("error", e => __errs.push(String(e.message)));
    Object.defineProperty(globalThis, "LibraryShelves", { configurable: true, get() {}, set(v) { delete v.FAV; delete v.FAV_NAME; delete v.star;
      Object.defineProperty(globalThis, "LibraryShelves", { value: v, writable: true, configurable: true }); } });` });
  await O.goto("about:blank"); await O.goto(CAT);
  await O.eval(`localStorage.setItem("epubLibrary:shelves", JSON.stringify({ f1: { name: "To read", named: 1, created: 1, books: {} } }))`);
  await O.goto("about:blank"); await O.goto(CAT); await O.waitFor(LISTED, 20000);
  ok(await O.eval("!!LibraryShelves && !LibraryShelves.star && !LibraryShelves.FAV"), "old shelves.js in place: no star, no FAV");
  ok(await cards(O) === 6 && await O.eval("document.querySelectorAll('#list .fav').length") === 0, "old shelves.js: 6 covers, no star buttons");
  ok(JSON.stringify(await chips(O)) === JSON.stringify(["To read 0", "Unfiled 6", "All"]), `old shelves.js: the strip as folders were (${(await chips(O)).join(" | ")})`);
  await openBook(O, 1); await tapFolders(O);
  ok(JSON.stringify((await rows(O)).map(x => x[0])) === JSON.stringify(["To read"]), "old shelves.js: the sheet lists only the user's folders");
  ok((await O.eval("__errs")).length === 0, `old shelves.js: no errors (${await O.eval("__errs")})`);
  O.close();
}

// ======== 8. dark theme
await C.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }] });
await C.goto("about:blank"); await C.goto(CAT); await C.waitFor("!!document.querySelector('#list .fav')", 20000);
const dark = await C.eval(`(() => { const e = document.querySelector('#list .fav'), was = e.getAttribute('aria-pressed');
  const ic = () => getComputedStyle(e.querySelector('.ic'));
  e.setAttribute('aria-pressed', 'false'); const empty = [ic().fill, getComputedStyle(e).color];
  e.setAttribute('aria-pressed', 'true'); const fill = ic().fill; e.setAttribute('aria-pressed', was);   // the look of each state, nothing saved
  return { dark: document.documentElement.dataset.theme, fill, empty,
    fav: getComputedStyle(document.documentElement).getPropertyValue('--fav').trim() }; })()`);
ok(dark.dark === "dark" && dark.fav === "#ffc83d", `dark: its own gold (${dark.fav})`);
ok(dark.fill === "rgb(255, 200, 61)", `dark: a starred book's star is filled gold (${dark.fill})`);
ok(dark.empty && dark.empty[0] === "none", `dark: an empty star is an outline (${dark.empty})`);
C.close();

// ======== 7. two phones, one account
{
  const CODE = readFileSync(join(LIB, ".sync", "code.txt"), "utf8").trim();
  const A = await launch({ width: 390, height: 844, touch: true }), B = await launch({ width: 390, height: 844, touch: true });
  await A.goto(CAT);
  const LOGIN = "favorites" + Math.floor(Math.random() * 1e9) + "@example.com";
  const reg = JSON.parse(await A.eval(`LibrarySync.register(${JSON.stringify(LOGIN)}, "secret-pw", ${JSON.stringify(CODE)}).then(JSON.stringify)`));
  ok(reg.ok, `A: account created (${JSON.stringify(reg)})`);
  await B.goto(CAT);
  ok(await B.eval(`LibrarySync.login(${JSON.stringify(LOGIN)}, "secret-pw").then(r => r.ok)`), "B: signed in to the same account");
  await catalog(A); await catalog(B);
  const sync = x => x.eval("LibrarySync.syncNow()");
  await tapStar(A, 1);
  ok(await sync(A) === "ok" && await sync(B) === "ok", "A starred book 1; both synced");
  await sleep(300);
  ok(JSON.stringify(await chips(B)) === JSON.stringify(["Favorites 1", "Unfiled 5", "All"]), `B: Favorites 1 came (${(await chips(B)).join(" | ")})`);
  await tapChip(B, "~fav"); await shown(B, 1);
  ok(await keys(B) === book(1), "B: Favorites holds book 1");
  await tapChip(B, ""); await shown(B, 6);
  await A.send("Network.enable");
  await A.send("Network.emulateNetworkConditions", { offline: true, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  await tapStar(B, 4);                       // B stars book 4 ...
  ok(await sync(B) === "ok", "B: starred book 4, synced");
  await tapChip(A, "~fav"); await shown(A, 1);
  await tapStar(A, 1);                       // ... A, offline, takes book 1 out
  ok(await sync(A) === "offline", "A, offline: unstarred book 1, not sent yet");
  await A.send("Network.emulateNetworkConditions", { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  ok(await sync(A) === "ok", "A, online again: synced");
  ok(await sync(B) === "ok", "B: synced");
  await sleep(300);
  for (const [x, who] of [[A, "A"], [B, "B"]]) {
    await catalog(x);
    ok(JSON.stringify(await chips(x)) === JSON.stringify(["Favorites 1", "Unfiled 5", "All"]), `${who}: Favorites 1 (${(await chips(x)).join(" | ")})`);
    await tapChip(x, "~fav"); await shown(x, 1);
    ok(await keys(x) === book(4), `${who}: Favorites holds only book 4 (${await keys(x)})`);
  }
  A.close(); B.close();
}
// ======== 10b. opened as a file: no ZIP, so Favorites has no ⋯
{
  const F = await launch({ width: 390, height: 844, touch: true });
  await F.goto("file://" + join(LIB, "index.html"));
  await F.waitFor(LISTED, 20000);
  await F.eval(`localStorage.setItem("epubLibrary:shelves", JSON.stringify({ "~fav": { name: "Favorites", named: 1, created: 1, books: Object.fromEntries(books.slice(0, 1).map(b => [b.id, { time: 1 }])) } }))`);
  await F.goto("about:blank"); await F.goto("file://" + join(LIB, "index.html")); await F.waitFor(LISTED, 20000);
  await tapChip(F, "~fav");
  await sleep(300);
  ok(await F.eval("!!document.querySelector('#folders .ffav[aria-pressed=true]')"), "file://: Favorites opens");
  ok(await F.eval("!document.querySelector('#folders .fmore')"), "file://: the open Favorites has no ⋯");
  F.close();
}
// ======== 12. the card's Folders button
{
  const foldSel = n => `(a => a && a.querySelector('.act.fold'))(${fileSel(book(n))})`;
  const line = (x, n) => x.eval(`(a => (l => l ? l.textContent.trim() : "")(a.querySelector('.bfolders')))(${fileSel(book(n))})`);
  const P = await launch({ width: 390, height: 844, touch: true });
  await catalog(P);
  const href = await P.eval("location.href");
  const order = await P.eval(`[...${fileSel(book(2))}.querySelector('.actions').children].map(c => c.className.split(' ').filter(x => x !== 'act').join('.')).join()`);
  ok(order === "go,fav,fold,save", `card: Read, the star, Folders, Save (${order})`);
  ok(await P.eval(`(b => b.getAttribute('aria-label') === "Folders" && b.getAttribute('aria-expanded') === "false")(${foldSel(2)})`), "card Folders: label, not expanded");
  await tapAt(P, foldSel(2), "the card's Folders button");
  try { await P.waitFor(PICK, 2000); } catch {}
  ok(await P.eval(PICK) && await P.eval("document.getElementById('detail').hidden"), "phone: the Folders sheet opens, no book page");
  ok(await P.eval("!document.getElementById('folderDim').hidden"), "phone: a backdrop behind the sheet");
  ok(JSON.stringify(await rows(P)) === JSON.stringify([["Favorites", false]]), `sheet: Favorites, unticked (${JSON.stringify(await rows(P))})`);
  await tapAt(P, "document.getElementById('folderNew')", "＋ New folder"); await sleep(200);
  await P.eval("document.getElementById('folderNewName').value = 'Shelf A'; document.getElementById('folderNewGo').click(); 0"); await sleep(300);
  ok(JSON.stringify(await rows(P)) === JSON.stringify([["Favorites", false], ["Shelf A", true]]), `a new folder from the card holds the book (${JSON.stringify(await rows(P))})`);
  ok(await line(P, 2) === "Shelf A", `the card's folder line: Shelf A (${await line(P, 2)})`);
  await tapAt(P, "[...document.querySelectorAll('#folderPick label')][1]", "the Shelf A row"); await sleep(300);
  ok(await line(P, 2) === "", "untick: the card's folder line is gone");
  await tapAt(P, "[...document.querySelectorAll('#folderPick label')][1]", "the Shelf A row"); await sleep(300);
  await tapAt(P, "[...document.querySelectorAll('#folderPick label')][0]", "the Favorites row"); await sleep(300);
  ok(await line(P, 2) === "Shelf A" && await pressed(P, 2) === "true", "tick again, and Favorites: the line and the star");
  await back(P);
  ok(!(await P.eval(PICK)) && await P.eval("location.href") === href && await P.eval("document.getElementById('detail').hidden"), "Back closes the sheet, the catalog stays");
  P.close();

  const W = await launch({ width: 1280, height: 900, touch: false });
  await catalog(W);
  const clickOn = async sel => { const at = await spot(W, sel); if (at) await W.click(...at); else ok(false, `${sel} is on the screen`); await sleep(300); };
  await clickOn(foldSel(3));
  const near = n => W.eval(`(b => { const r = b.getBoundingClientRect(), p = document.getElementById('folderPick').getBoundingClientRect();
    return Math.abs(p.top - r.bottom - 8) < 2 || Math.abs(r.top - 8 - p.bottom) < 2; })(${foldSel(n)})`);
  ok(await W.eval(PICK) && await near(3) && await W.eval("document.getElementById('folderDim').hidden"), "computer: a popover by the card's button, no backdrop");
  ok(await W.eval(`${foldSel(3)}.getAttribute('aria-expanded')`) === "true", "computer: the button is expanded");
  await W.eval("document.getElementById('folderNew').click(); 0"); await sleep(200);
  await W.eval("document.getElementById('folderNewName').value = 'Desk'; document.getElementById('folderNewGo').click(); 0"); await sleep(300);
  await clickOn(foldSel(4));
  ok(await W.eval(PICK) && await near(4) && JSON.stringify(await rows(W)) === JSON.stringify([["Favorites", false], ["Desk", false]]),
    `another card's button: the box moves there, for that book (${JSON.stringify(await rows(W))})`);
  ok(await W.eval(`${foldSel(3)}.getAttribute('aria-expanded') === "false" && ${foldSel(4)}.getAttribute('aria-expanded') === "true"`), "expanded moves with it");
  await W.eval("document.querySelector('#folderPick input').focus(); 0");
  await key(W, "Escape", "Escape", 27);
  await sleep(200);
  ok(!(await W.eval(PICK)) && await W.eval(`document.activeElement === ${foldSel(4)}`), "Esc closes it, the focus back on the card's button");
  await clickOn(foldSel(4));
  ok(await W.eval(PICK), "a second click on the same button: open");
  await clickOn(foldSel(4));
  ok(!(await W.eval(PICK)), "a third: closed");
  const desk = Object.keys(await stored(W)).find(k => k !== "~fav"); await tapChip(W, desk); await sleep(300);
  ok(await cards(W) === 1, `Desk open: book 3 (${await cards(W)})`);
  await clickOn(foldSel(3));
  await W.eval("[...document.querySelectorAll('#folderPick label input')][1].click(); 0"); await sleep(300);
  ok(await cards(W) === 0 && await W.eval(PICK), "unticked inside the open folder: the card leaves, the box stays");
  await clickOn("document.querySelector('#list .empty')");
  ok(!(await W.eval(PICK)), "a click elsewhere closes it");
  W.close();
}
console.log(fails ? `${fails} FAILED` : "ALL OK");
process.exit(fails ? 1 : 0);
