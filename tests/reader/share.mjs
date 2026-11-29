// The Share button on every catalog card, in headless Chrome.
//   node tests/reader/share.mjs [base]
// The check builds a library of its own (4 books copied from Out/ under made-up names, a catalog
// made by make_server.py, served by its own library_sync.py on a free port), so [base] is not
// needed and not used; it is accepted so the check can be called like the others. For the https
// parts the same server sits behind a throwaway self-signed https proxy (Chrome is started with
// --ignore-certificate-errors).
//   1. on http: no card has a Share button
//   2. on https: every card has Read, Share, Save in that order; Share is labelled "Share", uses
//      #i-share, and a tap neither opens the book page nor changes the address
//   3. a phone with navigator.share: it gets the exact title, text and link; a cancelled share does
//      nothing (no toast, no copy)
//   4. a computer: no share call, the clipboard holds "title — authors link", the toast says "Link copied"
//   5. a computer where copying fails: the toast says "Couldn't copy the link"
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
epubs(join(ROOT, "Out")).slice(0, 4).forEach((src, i) => {
  const name = `Jane Doe/Jane Doe - A Quiet Harbour ${String(i + 1).padStart(2, "0")}.epub`;
  mkdirSync(join(LIB, "Jane Doe"), { recursive: true }); copyFileSync(src, join(LIB, name)); NAMES.push(name);
});
const server = spawn("python3", [join(ROOT, "launchers/library_sync.py"), "--serve", LIB, "--port", "0"], { stdio: ["ignore", "pipe", "ignore"] });
const proxies = [];
process.on("exit", () => { try { server.kill("SIGKILL"); } catch {} proxies.forEach(p => { try { p.close(); } catch {} });
  try { rmSync(LIB, { recursive: true, force: true }); } catch {} });
if (NAMES.length < 4) { console.log("FAIL: Out/ has too few books"); process.exit(1); }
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

// ======== 2. https: the button
await catalog(P, HTTPS);
ok(await P.eval("location.protocol") === "https:", "the catalog is open over https");
const order = await P.eval("[...document.querySelectorAll('#list .book')].map(a => [...a.querySelector('.actions').children].map(c => c.className.split(' ').filter(x => x !== 'act').join('.')).join(','))");
ok(order.length === 4 && order.every(o => o === "go,share,save"), `every card: Read, Share, Save (${order[0]})`);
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
ok(JSON.stringify(await D.eval("__clip")) === JSON.stringify([`${bd.title} — ${bd.authors} ${H.origin}/index.html#book=${encodeURIComponent(bd.id)}`]), `the clipboard holds the title, authors and link (${JSON.stringify(await D.eval("__clip"))})`);
ok(await toastNow(D) === "Link copied", `the toast says "Link copied" (${await toastNow(D)})`);

// ======== 5. a computer: copy fails
await catalog(D, HTTPS);
await stubClipboard(D, true);
await press(D);
ok(await toastNow(D) === "Couldn't copy the link", `the toast says "Couldn't copy the link" (${await toastNow(D)})`);
D.close();

console.log(fails ? `${fails} FAILED` : "ALL OK");
process.exit(fails ? 1 : 0);
