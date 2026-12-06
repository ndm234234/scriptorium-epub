// The catalog's "Open file" shows the file dialog at once; the file chosen opens in the reader
// straight away, without the reader's start screen and a second "Choose file". A reload of the
// reader then shows the start screen (the file was handed over once).
//   node tests/reader/openfile-catalog.mjs [base] <book under Job/Publish/>
// The check builds a library of its own (the book under a made-up name, a catalog made by
// make_server.py, served by its own library_sync.py on a free port); [base] is not used.
import { mkdtempSync, mkdirSync, copyFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { launch, sleep } from "./cdp.mjs";
const [, BOOK] = process.argv.slice(2);
const ROOT = ".";
let fails = 0;
const ok = (c, msg) => { console.log((c ? "  ok   " : "  FAIL ") + msg); if (!c) fails++; };

const LIB = mkdtempSync(join(tmpdir(), "epub-openfile-"));
mkdirSync(join(LIB, "Jane Doe"));
copyFileSync(join(ROOT, "Job/Publish", BOOK), join(LIB, "Jane Doe", "Jane Doe - A Quiet Harbour.epub"));
const server = spawn("python3", [join(ROOT, "launchers/library_sync.py"), "--serve", LIB, "--port", "0"],
                     { stdio: ["ignore", "pipe", "ignore"] });
process.on("exit", () => { try { server.kill("SIGKILL"); } catch {} try { rmSync(LIB, { recursive: true, force: true }); } catch {} });
ok(spawnSync("python3", [join(ROOT, "make_server.py"), LIB], { encoding: "utf8" }).status === 0, "catalog built for the check");
const PORT = await new Promise(res => {
  let out = "";
  server.stdout.on("data", d => { out += d; const m = /Library: http:\/\/127\.0\.0\.1:(\d+)\//.exec(out); if (m) res(+m[1]); });
  server.on("exit", () => res(0));
});
if (!PORT) { console.log("FAIL: library_sync.py did not start"); process.exit(1); }

const p = await launch({ width: 1280, height: 800, touch: false });
await p.goto(`http://127.0.0.1:${PORT}/index.html`);
await p.waitFor("document.querySelectorAll('#list .book').length > 0", 20000);
// the file dialog: taken over by the check, which chooses the book in it
await p.send("Page.setInterceptFileChooserDialog", { enabled: true });
let dialogs = 0;
p.on(async m => {
  if (m.method !== "Page.fileChooserOpened") return;
  dialogs++;
  await p.send("DOM.setFileInputFiles", { backendNodeId: m.params.backendNodeId, files: [resolve(ROOT, "Job/Publish", BOOK)] });
});
// the start screen's "Choose file" button, watched from the reader's first frame
await p.send("Page.addScriptToEvaluateOnNewDocument", { source: `
  window.__pickSeen = 0;
  (function frame() {
    const b = document.getElementById("pickBtn"), s = document.getElementById("start");
    if (b && s && !s.classList.contains("hidden") && b.offsetParent && getComputedStyle(b).visibility !== "hidden"
        && !b.classList.contains("hidden")) window.__pickSeen++;
    if (!(window.rendition && window.rendition.location)) requestAnimationFrame(frame);
  })();` });
const box = await p.eval("(r => [r.x + r.width / 2, r.y + r.height / 2])(document.getElementById('openFile').getBoundingClientRect())");
await p.click(box[0], box[1]);
await p.waitFor("location.pathname.endsWith('/reader.html') && typeof rendition !== 'undefined' && rendition && rendition.location && rendition.location.start", 30000)
  .then(() => ok(true, "Open file: the book chosen in the dialog opens in the reader"),
        () => ok(false, "Open file: the book chosen in the dialog opens in the reader"));
ok(dialogs === 1, `the file dialog came at once, on the catalog's button (${dialogs} time(s))`);
ok(await p.eval("window.__pickSeen") === 0, "no start screen with a second Choose file");
ok(await p.eval("location.hash") === "#from=catalog", "the hand-off is taken out of the address");
ok(await p.eval("(e => !e.classList.contains('hidden'))(document.getElementById('back'))"), "the Catalog button is there");
p.close();

// opened again with the hand-off in the address: the file was taken once, so the start screen
const q = await launch({ width: 1280, height: 800, touch: false });
await q.goto(`http://127.0.0.1:${PORT}/index.html`);
await q.waitFor("document.querySelectorAll('#list .book').length > 0", 20000);
const reader = await q.eval("document.getElementById('openFile').href");
await q.goto(reader + "&file=handoff");
await q.waitFor("document.readyState === 'complete'");
await sleep(800);
ok(await q.eval("(b => !b.classList.contains('hidden') && !!b.offsetParent)(document.getElementById('pickBtn'))"),
   "nothing handed over: the start screen with Choose file, as before");
q.close();
console.log(fails ? `${fails} FAILED` : "ALL OK");
process.exit(fails ? 1 : 0);
