// Favorites in the catalog: a star on every cover, and the Favorites folder in the strip, in headless
// Chrome on a phone.
//   node tests/reader/favorites.mjs [base]
// The check builds a library of its own (6 books copied from Out/ under made-up names, a catalog
// made by make_server.py, served by its own library_sync.py on a free port), so [base] is not
// needed and not used; it is accepted so the check can be called like the others.
//   1. no stars, no folders: no chip, the strip hidden; every cover has an empty star (label "Add to
//      Favorites", a finger target of 40 px or more) in the top right, the cloud still bottom right
//   2. a tap on a star: pressed, "Remove from Favorites"; the strip shows Favorites first (1), Unfiled,
//      All; the page did not navigate and no book page opened
//   3. Favorites open: only the starred book; unstar it: the empty text, the chip stays while open;
//      All books: the chip and the strip are gone
//   4. Favorites open with books: its ⋯ has only Download as ZIP (title "Download")
//   5. the book page's Folders sheet lists Favorites first, ticked for a starred book; unticking
//      clears the star on the card
//   6. a card's folder line never names Favorites; a folder named "favorites" is refused
//   7. two phones, one account: a star on A shows on B; A unstars, B (offline) stars another book:
//      after both sync, Favorites holds only B's book on both
//   9. the keyboard: Space and Enter on a star keep the focus on that star (no book page); unstarred inside
//      Favorites the focus goes to the next card's star, else the previous one's, else the Favorites chip
//  10. an empty open Favorites: its ⋯ menu takes the focus and Esc closes it; opened as file://, Favorites has no ⋯
//   8. dark theme: the empty star's background is the cloud's (computed style equal)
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
epubs(join(ROOT, "Out")).slice(0, 6).forEach((src, i) => {
  const name = `Jane Doe/Jane Doe - A Quiet Harbour ${String(i + 1).padStart(2, "0")}.epub`;
  mkdirSync(join(LIB, "Jane Doe"), { recursive: true }); copyFileSync(src, join(LIB, name)); NAMES.push(name);
});
const server = spawn("python3", [join(ROOT, "launchers/library_sync.py"), "--serve", LIB, "--port", "0"], { stdio: ["ignore", "pipe", "ignore"] });
process.on("exit", () => { try { server.kill("SIGKILL"); } catch {} try { rmSync(LIB, { recursive: true, force: true }); } catch {} });
if (NAMES.length < 6) { console.log("FAIL: Out/ has too few books"); process.exit(1); }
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
  const s = a.querySelector('.shelf').getBoundingClientRect(), f = a.querySelector('.fav'), w = a.querySelector('.where');
  if (!f) return null;
  const r = f.getBoundingClientRect(), af = getComputedStyle(f, '::after'), wr = w && w.getBoundingClientRect();
  return { pressed: f.getAttribute('aria-pressed'), label: f.getAttribute('aria-label'), title: f.title,
    area: [parseFloat(af.width), parseFloat(af.height)],
    top: r.top - s.top, right: s.right - r.right, cloudBottom: wr ? s.bottom - wr.bottom : null, cloudRight: wr ? s.right - wr.right : null };
}))()`);
ok(geo.every(g => g), "every cover has a star button");
ok(geo.every(g => g.pressed === "false" && g.label === "Add to Favorites" && g.title === "Add to Favorites"), "each star: not pressed, label and title 'Add to Favorites'");
ok(geo.every(g => g.area[0] >= 40 && g.area[1] >= 40), `each star's hit area is 40 px or more (${geo[0].area})`);
ok(geo.every(g => g.top >= 0 && g.top < 14 && g.right >= 0 && g.right < 14), `the star is in the top right corner (${geo[0].top}, ${geo[0].right})`);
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
ok(await d.eval("document.querySelector('#list .empty').textContent.trim().length") > 0, "the empty text is not blank");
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

// ======== 8. dark theme
await C.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }] });
await C.goto("about:blank"); await C.goto(CAT); await C.waitFor("!!document.querySelector('#list .where')", 20000);
const dark = await C.eval(`(() => { const a = document.querySelector('#list .book'), f = a.querySelector('.fav:not([aria-pressed=true])') || a.querySelector('.fav'), w = a.querySelector('.where');
  a.classList.remove('here', 'busy');   // the cloud as it is for a book not on the device
  const g = e => { const c = getComputedStyle(e); return [c.backgroundColor, c.backdropFilter, c.boxShadow].join('|'); };
  return { dark: document.documentElement.dataset.theme, f: g(f), w: g(w), fav: getComputedStyle(document.documentElement).getPropertyValue('--fav').trim() }; })()`);
ok(dark.dark === "dark" && dark.f === dark.w, `dark ${dark.dark}: the star's background is the cloud's (${dark.f})`);
ok(dark.fav === "#ffc83d", `dark: its own gold (${dark.fav})`);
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
console.log(fails ? `${fails} FAILED` : "ALL OK");
process.exit(fails ? 1 : 0);
