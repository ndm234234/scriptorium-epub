// The Share button on every catalog card, in headless Chrome.
//   node tests/reader/share.mjs [base]
// The check builds a library of its own (4 books copied from Job/Publish/ under made-up names, a catalog
// made by make_server.py, served by its own library_sync.py on a free port), so [base] is not
// needed and not used; it is accepted so the check can be called like the others. For the https
// parts the same server sits behind a throwaway self-signed https proxy (Chrome is started with
// --ignore-certificate-errors).
//   1. on http: no card has a Share button
//   2. on https: every card has Read, the star, Share, Save in that order; Share is labelled "Share", uses
//      #i-share, and a tap neither opens the book page nor changes the address
//   3. a phone with navigator.share: it gets the exact title, text and link; a cancelled share does
//      nothing (no toast, no copy)
//   4. a computer: no share call, the clipboard holds the link alone, the toast says "Link copied"
//   5. a computer where copying fails: the toast says "Couldn't copy the link"
//   6. a link #book=<id> opens that book's page and leaves no mark in the address; Back closes the
//      page; a reload does not open it again
//   7. a link pasted into an already open catalog (hashchange) opens the book the same way
//   8. with a folder remembered in the tab: the page opens, Back goes to the folder, one more Back
//      does not open the book again
//   9. an unknown id or garbage (#book=%E0): the toast "This book is no longer in the library.", no page, no errors
//  10. the sign-in gate: the link shows the form, after signing in the book's page is open
import { mkdtempSync, mkdirSync, copyFileSync, readdirSync, readFileSync, statSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { createServer } from "node:https";
import { request } from "node:http";
import { launch, sleep } from "./cdp.mjs";
const ROOT = ".";
let fails = 0;
const ok = (c, msg) => { console.log((c ? "  ok   " : "  FAIL ") + msg); if (!c) fails++; };

// ---- a library of its own
const epubs = dir => readdirSync(dir).flatMap(n => { const f = join(dir, n);
  return statSync(f).isDirectory() ? epubs(f) : n.endsWith(".epub") ? [f] : []; });
const LIB = mkdtempSync(join(tmpdir(), "epub-share-"));
const NAMES = [];
epubs(join(ROOT, "Job/Publish")).slice(0, 4).forEach((src, i) => {
  const name = `Jane Doe/Jane Doe - A Quiet Harbour ${String(i + 1).padStart(2, "0")}.epub`;
  mkdirSync(join(LIB, "Jane Doe"), { recursive: true }); copyFileSync(src, join(LIB, name)); NAMES.push(name);
});
const server = spawn("python3", [join(ROOT, "launchers/library_sync.py"), "--serve", LIB, "--port", "0"], { stdio: ["ignore", "pipe", "ignore"] });
const proxies = [];
process.on("exit", () => { try { server.kill("SIGKILL"); } catch {} proxies.forEach(p => { try { p.close(); } catch {} });
  try { rmSync(LIB, { recursive: true, force: true }); } catch {} });
if (NAMES.length < 4) { console.log("FAIL: Job/Publish/ has too few books"); process.exit(1); }
const built = spawnSync("python3", [join(ROOT, "make_server.py"), LIB], { encoding: "utf8" });
ok(built.status === 0, "catalog built for the check");
const PORT = await new Promise(res => {
  let out = "";
  server.stdout.on("data", x => { out += x; const m = /Library: http:\/\/127\.0\.0\.1:(\d+)\//.exec(out); if (m) res(+m[1]); });
  server.on("exit", () => res(0));
});
if (!PORT) { console.log("FAIL: library_sync.py did not start"); process.exit(1); }

// ---- an https front for the library: a throwaway certificate, every request passed on as it is
const https = async port => {
  const dir = mkdtempSync(join(tmpdir(), "epub-share-cert-"));
  try {
    const made = spawnSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=127.0.0.1", "-days", "1",
      "-keyout", join(dir, "key.pem"), "-out", join(dir, "cert.pem")], { stdio: "ignore" });
    if (made.status !== 0) throw new Error("openssl failed");
    const srv = createServer({ key: readFileSync(join(dir, "key.pem")), cert: readFileSync(join(dir, "cert.pem")) }, (req, res) => {
      const up = request({ host: "127.0.0.1", port, method: req.method, path: req.url, headers: req.headers }, r => {
        res.writeHead(r.statusCode, r.headers); r.pipe(res); });
      up.on("error", () => { res.writeHead(502); res.end(); });
      req.pipe(up);
    });
    await new Promise(r => srv.listen(0, "127.0.0.1", r));
    proxies.push(srv);
    return { origin: `https://127.0.0.1:${srv.address().port}`, close: () => srv.close() };
  } finally { rmSync(dir, { recursive: true, force: true }); }
};
const H = await https(PORT);
const HTTP = `http://127.0.0.1:${PORT}/index.html`, HTTPS = `${H.origin}/index.html`;
const FLAGS = { args: ["--ignore-certificate-errors"] };

// ---- helpers
const LISTED = "document.querySelectorAll('#list .book').length > 0 || !!document.querySelector('#list .empty')";
const catalog = async (d, url) => { await d.goto("about:blank"); await d.goto(url); await d.waitFor(LISTED, 20000); };
const spot = (d, sel) => d.eval(`(e => { if (!e) return null; e.scrollIntoView({ block: "center" });
  const r = e.getBoundingClientRect(); return r.width ? [r.left + r.width / 2, r.top + r.height / 2] : null; })(${sel})`);
const shareSel = "document.querySelector('#list .book .act.share')";
const press = async d => {   // a tap on a phone, a click on a computer
  const at = await spot(d, shareSel);
  if (!at) { ok(false, "the Share button is on the screen"); return; }
  await (d.touch ? d.tap(...at) : d.click(...at)); await sleep(300);
};
const toastNow = d => d.eval("(t => t.hidden ? null : t.textContent)(document.getElementById('toast'))");
const stubClipboard = (d, fail) => d.eval(`window.__clip = []; window.__shared = [];
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: t => ${fail ? "Promise.reject(new Error('no'))" : "(__clip.push(t), Promise.resolve())"} } });
  ${fail ? "document.execCommand = () => false;" : ""} 0`);
// the first card on the page is not always books[0] (the catalog sorts); find the card's book by its href
const cardBook = d => d.eval(`(a => { const b = books.find(b => b.href === a.dataset.key); return { title: b.title, authors: b.authors.length ? b.authors.join(', ') : 'Unknown Author', id: b.id }; })(document.querySelector('#list .book'))`);

// ======== 1. http: no button
const P = await launch({ width: 390, height: 844, touch: true, ...FLAGS });
P.touch = true;
await catalog(P, HTTP);
ok(await P.eval("document.querySelectorAll('#list .book').length") === 4, "http: 4 books");
ok(await P.eval("document.querySelectorAll('#list .act.share').length") === 0, "http: no card has a Share button");
await P.eval("document.querySelector('#list .book .cover').click(); 0");
await P.waitFor("!document.getElementById('detail').hidden", 5000);
ok(await P.eval("!document.getElementById('pageShare')"), "http: no Share on the book page");
await P.eval("history.back(); 0"); await sleep(500);

// ======== 2. https: the button
await catalog(P, HTTPS);
ok(await P.eval("location.protocol") === "https:", "the catalog is open over https");
const order = await P.eval("[...document.querySelectorAll('#list .book')].map(a => [...a.querySelector('.actions').children].map(c => c.className.split(' ').filter(x => x !== 'act').join('.')).join(','))");
ok(order.length === 4 && order.every(o => o === "go,fav,fold,share,save"), `every card: Read, the star, Folders, Share, Save (${order[0]})`);
const fit = await P.eval("[...document.querySelectorAll('#list .book')].map(a => (r => [r.scrollWidth, r.clientWidth, Math.round(r.lastElementChild.getBoundingClientRect().right - a.getBoundingClientRect().right)])(a.querySelector('.actions')))");
ok(fit.every(([sw, cw, out]) => sw <= cw && out <= 0), `phone: the five buttons fit in every card (${JSON.stringify(fit[0])})`);
await P.shot("share-card.png");
for (const width of [360, 320]) {   // the narrower phones
  await P.send("Emulation.setDeviceMetricsOverride", { width, height: 800, deviceScaleFactor: 2, mobile: true }); await sleep(300);
  const f = await P.eval("[...document.querySelectorAll('#list .book')].map(a => (r => r.scrollWidth <= r.clientWidth && r.lastElementChild.getBoundingClientRect().right <= a.getBoundingClientRect().right)(a.querySelector('.actions')))");
  ok(f.every(x => x), `phone ${width} px: the five buttons fit in every card`);
}
await P.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true }); await sleep(300);
const attrs = await P.eval("(b => b && [b.getAttribute('aria-label'), b.title, b.tagName, b.querySelector('use') && b.querySelector('use').getAttribute('href')])(document.querySelector('#list .act.share'))");
ok(JSON.stringify(attrs) === JSON.stringify(["Share", "Share", "BUTTON", "#i-share"]), `label, title, icon (${JSON.stringify(attrs)})`);
const url0 = await P.eval("location.href");
await P.eval("window.__shared = []; Object.defineProperty(navigator, 'share', { configurable: true, value: d => (__shared.push(d), Promise.resolve()) }); 0");
await press(P);
ok(await P.eval("location.href") === url0 && await P.eval("document.getElementById('detail').hidden"), "a tap on Share: no navigation, no book page");

// ======== 3. a phone with navigator.share
await catalog(P, HTTPS);
const b = await cardBook(P);
await P.eval(`window.__shared = []; window.__clip = [];
  Object.defineProperty(navigator, "share", { configurable: true, value: d => (__shared.push(d), Promise.resolve()) });
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: t => (__clip.push(t), Promise.resolve()) } }); 0`);
await press(P);
const sent = await P.eval("__shared");
ok(sent.length === 1 && JSON.stringify(sent[0]) === JSON.stringify({ title: b.title, text: `${b.title} — ${b.authors}`,
  url: `${H.origin}/index.html#book=${encodeURIComponent(b.id)}` }), `share called once with the title, text and link (${JSON.stringify(sent)})`);
ok(await P.eval("__clip.length") === 0 && await toastNow(P) === null, "a share that went through: nothing copied, no toast");
await P.eval(`window.__shared = []; Object.defineProperty(navigator, "share", { configurable: true, value: d => (__shared.push(d), Promise.reject(new DOMException("", "AbortError"))) }); 0`);
await press(P);
ok(await P.eval("__shared.length") === 1 && await P.eval("__clip.length") === 0 && await toastNow(P) === null, "a cancelled share: nothing copied, no toast");
await P.eval(`window.__shared = []; Object.defineProperty(navigator, "share", { configurable: true, value: d => (__shared.push(d), Promise.reject(new Error("x"))) }); 0`);
await press(P);
ok(await P.eval("__shared.length") === 1 && JSON.stringify(await P.eval("__clip")) === JSON.stringify([`${H.origin}/index.html#book=${encodeURIComponent(b.id)}`])
  && await toastNow(P) === "Link copied", `a share that failed (not cancelled): copied, "Link copied" (${await toastNow(P)})`);

// ---- 3b. the book page's Share, after the star
await P.eval("document.querySelector('#list .book .cover').click(); 0");
await P.waitFor("!document.getElementById('detail').hidden", 5000); await sleep(500);
ok(await P.eval("(s => !!s && s.previousElementSibling === document.getElementById('pageStar') && s.getAttribute('aria-label') === 'Share')(document.getElementById('pageShare'))"),
  "book page: Share right after the star");
// the installed app adds its offline button: six in all; a copy of Folders stands in for it
await P.eval("(f => f.after(Object.assign(f.cloneNode(true), { id: 'fakeOffline' })))(document.getElementById('folderBtn')); 0");
for (const width of [390, 320]) {   // the phone's bar of buttons still fits
  await P.send("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 2, mobile: true }); await sleep(300);
  const bar = await P.eval("(r => [r.scrollWidth, r.clientWidth, Math.round(r.lastElementChild.getBoundingClientRect().right), innerWidth, [...r.children].map(c => Math.round(c.getBoundingClientRect().width))])(document.querySelector('#detail .dact'))");
  ok(bar[0] <= bar[1] && bar[2] <= bar[3], `book page ${width} px: six buttons fit (${JSON.stringify(bar)})`);
}
await P.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true }); await sleep(300);
await P.eval("document.getElementById('fakeOffline').remove(); 0");
await P.eval(`window.__shared = []; Object.defineProperty(navigator, "share", { configurable: true, value: d => (__shared.push(d), Promise.resolve()) }); 0`);
const ps = await spot(P, "document.getElementById('pageShare')");
if (ps) await P.tap(...ps); await sleep(300);
const sent2 = await P.eval("__shared");
ok(sent2.length === 1 && sent2[0].url === `${H.origin}/index.html#book=${encodeURIComponent(b.id)}`, `book page: Share sends this book's link (${JSON.stringify(sent2.map(x => x.url))})`);
await P.eval("toast('Link copied'); 0"); await sleep(200);
ok(await P.eval("document.getElementById('toast').getBoundingClientRect().bottom <= document.querySelector('#detail .dact').getBoundingClientRect().top"), "book page: the toast shows above the pinned buttons");
await P.shot("share-page.png");
P.close();

// ======== 4. a computer: copy
const D = await launch({ width: 1200, height: 800, touch: false, ...FLAGS });
D.touch = false;
await catalog(D, HTTPS);
const bd = await cardBook(D);
await stubClipboard(D, false);
await D.eval(`Object.defineProperty(navigator, "share", { configurable: true, value: d => (__shared.push(d), Promise.resolve()) }); 0`);
await press(D);
ok(await D.eval("__shared.length") === 0, "a computer: navigator.share is not called");
ok(JSON.stringify(await D.eval("__clip")) === JSON.stringify([`${H.origin}/index.html#book=${encodeURIComponent(bd.id)}`]), `the clipboard holds the link alone (${JSON.stringify(await D.eval("__clip"))})`);
ok(await toastNow(D) === "Link copied", `the toast says "Link copied" (${await toastNow(D)})`);

// ======== 5. a computer: copy fails
await catalog(D, HTTPS);
await stubClipboard(D, true);
await press(D);
ok(await toastNow(D) === "Couldn't copy the link", `the toast says "Couldn't copy the link" (${await toastNow(D)})`);
D.close();

// ======== 6-9. shared links, on http (the opening does not depend on the protocol)
const opened = d => d.eval("!document.getElementById('detail').hidden");
const dtitle = d => d.eval("document.querySelector('#detail .dtitle').textContent");
const bookAt = (d, i) => d.eval(`(b => ({ id: b.id, href: b.href, title: b.title }))(books[${i}])`);
const noErrors = d => { const errs = []; d.on(m => { if (m.method === "Runtime.exceptionThrown") errs.push(1); }); return errs; };
const L = await launch({ width: 1200, height: 800, touch: false });
const errs = noErrors(L);
await catalog(L, HTTP);
const b3 = await bookAt(L, 2);
const link = id => `${HTTP}#book=${encodeURIComponent(id)}`;

// 6. a link on load
await L.goto("about:blank"); await L.goto(link(b3.id));
await L.waitFor("!document.getElementById('detail').hidden", 20000).catch(() => {});
ok(await opened(L) && await dtitle(L) === b3.title, `6. the link opens the book's page (${await dtitle(L).catch(() => "-")})`);
ok(await L.eval("location.hash") === "" && await L.eval("history.state && history.state.book") === b3.href, "6. no mark left in the address, the history step is the book's");
await L.eval("history.back()"); await sleep(500);
ok(!(await opened(L)) && await L.eval("document.querySelectorAll('#list .book').length") === 4, "6. Back: the page is closed, the list is shown");
await L.eval("location.reload()"); await sleep(1500); await L.waitFor(LISTED, 20000);
ok(!(await opened(L)), "6. a reload does not open the book again");

// 7. a link pasted into an open catalog
await L.eval(`location.hash = "#book=" + encodeURIComponent(${JSON.stringify(b3.id)}); 0`);
await L.waitFor("!document.getElementById('detail').hidden", 5000).catch(() => {});
ok(await opened(L) && await dtitle(L) === b3.title && await L.eval("location.hash") === "", "7. a hash set in an open catalog opens the book, the mark goes");
// 7b. in a folder, with another book page open: the folder stays, the entry the browser made is reused
await catalog(L, HTTP);
const fid7 = await L.eval(`(() => { const r = Shelves.create(shelves(), "Shelf", Date.now(), nameColl.compare);
  saveShelves(Shelves.setBook(r.map, r.id, books[0].id, true, Date.now())); return r.id; })()`);
await sleep(300);
await L.eval(`document.querySelector('#folders button.fchip[data-folder="${fid7}"]').click(); 0`); await sleep(400);
const bA = await L.eval(`(b => ({ id: b.id, href: b.href, title: b.title }))(books.find(b => b.id !== ${JSON.stringify(b3.id)} && document.querySelector('#list .book[data-key="' + CSS.escape(b.href) + '"]') ) || books[0])`);
await L.eval(`showDetail(books.find(b => b.href === ${JSON.stringify(bA.href)})); 0`); await sleep(500);
const len0 = await L.eval("history.length");
await L.eval(`location.hash = "#book=" + encodeURIComponent(${JSON.stringify(b3.id)}); 0`); await sleep(600);
ok(await opened(L) && await dtitle(L) === b3.title && await L.eval("location.hash") === "" && await L.eval("folderId") === fid7
  && await L.eval("localStorage.getItem(FOLDER)") === fid7, "7. in a folder with a book page open: the other book's page opens, the folder stays");
ok(await L.eval("history.length") === len0 + 1 && await L.eval("history.state.book") === b3.href && await L.eval("history.state.folder") === fid7, "7. one history step added (the browser's own), holding the book and the folder");
await L.eval("document.querySelector('#detail .dback').click()"); await sleep(700);
ok(await opened(L) && await dtitle(L) === bA.title, `7. Catalog goes to the page that was open before (${await dtitle(L)})`);
await L.eval("document.querySelector('#detail .dback').click()"); await sleep(700);
ok(!(await opened(L)) && await L.eval("folderId") === fid7, "7. one more: the folder's list, no book page");
// the same book again, and an unknown id, by hashchange
await L.eval(`showDetail(books.find(b => b.href === ${JSON.stringify(bA.href)})); 0`); await sleep(500);
await L.eval(`location.hash = "#book=" + encodeURIComponent(${JSON.stringify(bA.id)}); 0`); await sleep(500);
ok(await opened(L) && await dtitle(L) === bA.title && await L.eval("location.hash") === "" && await L.eval("folderId") === fid7, "7. the book already open: stays open, the mark goes");
const len1 = await L.eval("history.length");
await L.eval(`location.hash = "#book=nope"; 0`); await sleep(800);
ok(await toastNow(L) === "This book is no longer in the library." && await L.eval("folderId") === fid7 && await opened(L) && await dtitle(L) === bA.title
  && await L.eval("location.hash") === "" && await L.eval("history.state.book") === bA.href, "7. an unknown id in a folder: the toast, folder and page kept, the extra step dropped");

// 8. a folder remembered in the tab
await catalog(L, HTTP);
const fid = await L.eval(`(() => { const r = Shelves.create(shelves(), "To read", Date.now(), nameColl.compare);
  saveShelves(Shelves.setBook(r.map, r.id, books[0].id, true, Date.now())); return r.id; })()`);
await sleep(300);
await L.eval(`document.querySelector('#folders button.fchip[data-folder="${fid}"]').click(); 0`); await sleep(500);
await L.goto("about:blank"); await L.goto(link(b3.id));
await L.waitFor("!document.getElementById('detail').hidden", 20000).catch(() => {});
ok(await opened(L) && await dtitle(L) === b3.title && await L.eval("location.hash") === "", "8. with a folder remembered: the page opens");
await L.eval("history.back()"); await sleep(600);
ok(!(await opened(L)) && await L.eval("folderId") === fid && await L.eval("history.state && history.state.folder") === fid, "8. Back: the list of that folder");
await L.eval("history.back()"); await sleep(1000);
ok(!(await opened(L)) && await L.eval("location.hash") === "" && await L.eval("folderId") === null, "8. one more Back: All books, the book is not opened again");

// 9. a book that is gone, garbage
for (const tail of ["nope", "%E0"]) {
  await catalog(L, HTTP);
  await L.eval(`location.hash = "#book=${tail}"; 0`); await sleep(500);
  ok(await toastNow(L) === "This book is no longer in the library." && !(await opened(L)) && await L.eval("location.hash") === "", `9. #book=${tail}: the toast, no page`);
}
ok(errs.length === 0, "9. no errors on the page");
L.close();

// ======== 10. through the sign-in gate
{
  const gate = spawn("python3", [join(ROOT, "launchers/library_sync.py"), "--serve", LIB, "--port", "0", "--gate"], { stdio: ["ignore", "pipe", "ignore"] });
  process.on("exit", () => { try { gate.kill("SIGKILL"); } catch {} });
  let out = "";
  const GP = await new Promise(res => { gate.stdout.on("data", x => { out += x; const m = /Library: http:\/\/127\.0\.0\.1:(\d+)\//.exec(out); if (m && /Code: *\S+/.test(out)) res(+m[1]); }); gate.on("exit", () => res(0)); });
  const CODE = (/Code: *(\S+)/.exec(out) || [])[1];
  ok(!!GP && !!CODE, "10. the gated library started");
  if (GP && CODE) {
    const ORIGIN = `http://library.test:${GP}`;
    const G = await launch({ args: ["--host-resolver-rules=MAP library.test 127.0.0.1", `--unsafely-treat-insecure-origin-as-secure=${ORIGIN}`] });
    const login = `jane.doe+${Date.now().toString(36)}@example.com`, pw = "quiet-harbour-1";
    await G.goto(`${ORIGIN}/index.html#book=${encodeURIComponent(b3.id)}`);
    await G.waitFor("!!document.getElementById('signin')", 20000).catch(() => {});
    ok(await G.eval("!!document.getElementById('signin')") && await G.eval("location.hash") !== "", "10. the link shows the sign-in form");
    await G.eval("document.querySelector('#signin [data-tab=create]').click()"); await sleep(100);
    await G.eval(`(v => { for (const [k, x] of Object.entries(v)) { const e = document.querySelector('#signin [name=' + k + ']');
      e.value = x; e.dispatchEvent(new Event("input", { bubbles: true })); } return 0; })(${JSON.stringify({ login, password: pw, password2: pw, code: CODE })})`);
    await G.eval("document.querySelector('#signin form').requestSubmit(); 0");
    await G.waitFor("!!document.getElementById('detail') && !document.getElementById('detail').hidden", 20000).catch(() => {});
    ok(await opened(G) && await dtitle(G) === b3.title, `10. after signing in the book's page is open (${await dtitle(G).catch(() => "-")})`);
    G.close();
  }
}

console.log(fails ? `${fails} FAILED` : "ALL OK");
process.exit(fails ? 1 : 0);
