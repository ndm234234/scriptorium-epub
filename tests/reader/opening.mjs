// A book opened from the catalog (reader.html#book=…) shows "Opening…" from the first frame:
// the "Choose EPUB file…" screen never flashes before it. Opened on its own, the reader shows it.
// node opening.mjs <base> <book under Job/Publish/>
import { launch, sleep } from "./cdp.mjs";
import { readFileSync } from "node:fs";
const [BASE, BOOK] = process.argv.slice(2);
let fails = 0;
const ok = (c, msg) => { console.log((c ? "  ok   " : "  FAIL ") + msg); if (!c) fails++; };

// Before every frame is drawn: is the file chooser on screen? (runs before the page's own scripts)
const watch = `
  window.__frames = 0; window.__pickSeen = 0;
  (function frame() {
    const b = document.getElementById("pickBtn"), s = document.getElementById("start");
    if (b && s) {
      window.__frames++;
      if (!s.classList.contains("hidden") && getComputedStyle(b).display !== "none"
          && getComputedStyle(b).visibility !== "hidden" && b.offsetParent) window.__pickSeen++;
    }
    if (!(window.rendition && window.rendition.location)) requestAnimationFrame(frame);
  })();`;

// The browser draws what it has of a page while it waits: on a phone over Wi-Fi it drew the start
// screen before the reader's script, at the end of the page, had come. Here the wait is made
// certain: a script that takes a second to come stands right before the reader's script.
const page = readFileSync(new URL("../../reader/reader.html", import.meta.url), "utf8")
  .replace("<script>\n", '<script src="slow-line.js"></script>\n<script>\n');
let p = await launch({ width: 390, height: 844 });
await p.send("Page.addScriptToEvaluateOnNewDocument", { source: watch });
await p.send("Fetch.enable", { patterns: [{ urlPattern: "*/reader/reader.html*" }, { urlPattern: "*/slow-line.js" }] });
p.on(async m => {
  if (m.method !== "Fetch.requestPaused") return;
  const slow = m.params.request.url.endsWith("/slow-line.js");
  if (slow) await sleep(1000);
  await p.send("Fetch.fulfillRequest", {
    requestId: m.params.requestId, responseCode: 200,
    responseHeaders: [{ name: "Content-Type", value: slow ? "text/javascript" : "text/html; charset=utf-8" }],
    body: Buffer.from(slow ? "" : page).toString("base64"),
  });
});
await p.goto(`${BASE}/reader/reader.html#book=${encodeURIComponent("../Job/Publish/" + BOOK)}`);
await p.waitFor("typeof rendition !== 'undefined' && rendition && rendition.location && rendition.location.start", 30000);
const frames = await p.eval("window.__frames"), seen = await p.eval("window.__pickSeen");
ok(frames > 10, `frames drawn while opening, the reader's script held back a second (${frames})`);
ok(seen === 0, `from the catalog: no "Choose EPUB file" while opening (seen in ${seen} frame(s))`);
p.close();

p = await launch({ width: 390, height: 844 });
await p.goto(`${BASE}/reader/reader.html`);
await p.waitFor("document.readyState === 'complete'");
await sleep(300);
ok(await p.eval("(b => getComputedStyle(b).display !== 'none' && !!b.offsetParent)(document.getElementById('pickBtn'))"),
   "on its own: the Choose EPUB file button is there");
ok(await p.eval("document.getElementById('startText').offsetParent !== null"), "on its own: the text about choosing a file");
p.close();
console.log(fails ? `${fails} FAILED` : "ALL OK");
process.exit(fails ? 1 : 0);
