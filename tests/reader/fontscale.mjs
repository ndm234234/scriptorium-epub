// The size of a book's own text (reader/fontscale.js): the sizes the book's styles give its text,
// worked out without showing it, and the reader's size divided by the size of most of it — so
// "120%" is the same size in a book that makes its text 80% as in one that doesn't. Books made here.
// node fontscale.mjs <base>
import { launch, sleep } from "./cdp.mjs";
const [BASE] = process.argv.slice(2);
let fails = 0;
const ok = (c, msg) => { console.log((c ? "  ok   " : "  FAIL ") + msg); if (!c) fails++; };
const p = await launch({ width: 390, height: 844 });
await p.goto(`${BASE}/reader/reader.html`);
await p.waitFor("document.readyState === 'complete' && window.FontScale");

// ---- 1. sizes from styles, without showing the text
const LONG = "Тихая гавань спала под низкими облаками, и только маяк на мысу мерно мигал. ".repeat(4);
const cases = [
  // [what, css, body, the size of most text, scale]
  ["p 80%: all text smaller", "p { font-size: 80% }", `<p>${LONG}</p><p>${LONG}</p>`, "0.80", 1.25],
  ["footnotes at 70% (div p) stay out of the main size", "p { font-size: 80% } div p { font-size: 70% }",
   `<p>${LONG}</p><p>${LONG}</p><div><p>Сноска.</p></div>`, "0.80", 1.25],
  ["a more specific rule beats a later one", ".t p { font-size: 90% } p { font-size: 50% }",
   `<div class="t"><p>${LONG}</p></div>`, "0.90", 1.111],
  ["!important beats a more specific rule", "p { font-size: 80% !important } .x { font-size: 100% }",
   `<p class="x">${LONG}</p>`, "0.80", 1.25],
  ["style=\"\" beats the stylesheet", "p { font-size: 80% }", `<p style="font-size: 100%">${LONG}</p>`, "1.00", 1],
  ["em nests: 0.9em in 0.9em", "div { font-size: 0.9em }", `<div><div>${LONG}</div></div>`, "0.81", 1.235],
  ["html 80%: the reader's size on body is a share of it", "html { font-size: 80% }", `<p>${LONG}</p>`, "0.80", 1.25],
  ["a plain body rule loses to the reader's own size", "body { font-size: 80% }", `<p>${LONG}</p>`, "1.00", 1],
  ["text in px doesn't follow the reader: left as it is", "p { font-size: 12px }", `<p>${LONG}</p>`, "abs 0.75", 1],
  ["code isn't counted (the browser shows it smaller)", "", `<pre><code>${LONG}${LONG}</code></pre><p>${LONG}</p>`, "1.00", 1],
  ["@media that applies counts", "@media screen { p { font-size: 80% } }", `<p>${LONG}</p>`, "0.80", 1.25],
  ["@media print doesn't", "@media print { p { font-size: 80% } }", `<p>${LONG}</p>`, "1.00", 1],
  ["within 5% of the reader's size: left as it is", "p { font-size: 97% }", `<p>${LONG}</p>`, "0.97", 1],
  ["at most twice the reader's size", "p { font-size: 30% }", `<p>${LONG}</p>`, "0.30", 2],
  ["small/sub/sup and headings by the browser's own sizes", "",
   `<h1>${LONG}</h1><p>Abc<small>${"x".repeat(10)}</small></p>`, "2.00", 0.6],
];
for (const [what, css, body, top, scale] of cases) {
  const r = JSON.parse(await p.eval(`(() => {
    const doc = new DOMParser().parseFromString('<html xmlns="http://www.w3.org/1999/xhtml"><head></head><body>' + ${JSON.stringify(body)} + '</body></html>', "application/xhtml+xml");
    const h = FontScale.histogram(doc, [${JSON.stringify(css)}]);
    let t = null; for (const k in h) if (t === null || h[k] > h[t]) t = k;
    return JSON.stringify({ top: t, scale: FontScale.scaleOf(h), h });
  })()`));
  ok(r.top === top && Math.abs(r.scale - scale) < 0.002, `${what}: ${r.top} → ×${r.scale} (${JSON.stringify(r.h)})`);
}

// ---- 2. in the reader: a book of its own making, opened from a file
const book = (title, css) => `(async () => {
  const z = new JSZip(), x = (b) => '<?xml version="1.0" encoding="utf-8"?>' + b;
  z.file("mimetype", "application/epub+zip", { compression: "STORE" });
  z.file("META-INF/container.xml", x('<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'));
  z.file("OEBPS/style.css", ${JSON.stringify(css)});
  const ids = [1, 2, 3, 4];
  for (const i of ids) z.file("OEBPS/c" + i + ".xhtml", x('<html xmlns="http://www.w3.org/1999/xhtml"><head><title>' + i + '</title><link rel="stylesheet" type="text/css" href="style.css"/></head><body><h2>Глава ' + i + '</h2>' + ('<p>' + ${JSON.stringify(LONG)} + '</p>').repeat(12) + '<div class="note"><p>Сноска к главе.</p></div></body></html>'));
  z.file("OEBPS/content.opf", x('<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">fontscale-test-${title}</dc:identifier><dc:title>${title}</dc:title><dc:language>ru</dc:language></metadata><manifest>' + ids.map(i => '<item id="c' + i + '" href="c' + i + '.xhtml" media-type="application/xhtml+xml"/>').join("") + '<item id="css" href="style.css" media-type="text/css"/></manifest><spine>' + ids.map(i => '<itemref idref="c' + i + '"/>').join("") + '</spine></package>'));
  window.__book = await z.generateAsync({ type: "arraybuffer" });
  return 1;
})()`;
const open = async (title, css) => {
  await p.eval(book(title, css));
  await p.eval(`openBook(window.__book.slice(0), ${JSON.stringify(title + ".epub")}).then(() => 1)`);
  await p.waitFor("rendition && rendition.location && rendition.location.start", 20000);
  await sleep(300);
};
const shown = () => p.eval(`(() => { const d = rendition.getContents()[0].document, q = d.querySelector("p");
  return JSON.stringify({ body: d.body.style.fontSize, p: getComputedStyle(q).fontSize, scale: bookScale, counting: scaleCount !== null }); })()`);
await p.eval("localStorage.clear(); prefs.font = 120; savePrefs(); 1");

ok(await p.eval(`localStorage.getItem("epubReader:fontScale:fontscale-test-Smaller")`) === null, "nothing kept before the first opening");
await open("Smaller", "p { font-size: 80% } div.note p { font-size: 70% }");
await p.waitFor("locationsReady && scaleCount === null", 30000);  await sleep(800);
let s = JSON.parse(await shown());
ok(s.body === "150%" && s.p === "19.2px" && s.scale === 1.25, `counted: body 150%, its text 19.2px = 120% of 16px (${JSON.stringify(s)})`);
const saved = await p.eval(`localStorage.getItem("epubReader:fontScale:fontscale-test-Smaller")`);
ok(saved === '{"v":1,"scale":1.25}', `kept for the book (${saved})`);
const note = await p.eval(`getComputedStyle(rendition.getContents()[0].document.querySelector(".note p")).fontSize`);
ok(note === "16.8px", `its footnote keeps the book's 70%: 16.8px (${note})`);

await open("Plain", "h2 { color: #333 }");
await p.waitFor("locationsReady && scaleCount === null", 30000); await sleep(800);
s = JSON.parse(await shown());
ok(s.body === "120%" && s.p === "19.2px" && s.scale === 1, `a book without sizes: as before, 120% (${JSON.stringify(s)})`);

await open("Smaller", "p { font-size: 80% } div.note p { font-size: 70% }");
s = JSON.parse(await shown());
ok(s.body === "150%" && s.p === "19.2px" && !s.counting, `opened again: the kept size at once, nothing counted (${JSON.stringify(s)})`);
await p.eval("setFont(10); 1"); await sleep(800);
s = JSON.parse(await shown());
ok(s.body === "162.5%" && s.p === "20.8px", `the reader's size changed to 130%: its text 130% of 16px (${JSON.stringify(s)})`);
await p.eval("setFont(-10); 1");

console.log(fails ? `${fails} FAILED` : "ALL OK");
process.exit(fails ? 1 : 0);
