// Aa: tabs Size / Font / Layout; on a phone a sheet from the top, under the toolbar: every tab whole,
// without scrolling (even on a small phone), and the book's text still seen below it.
import { launch, sleep } from "./cdp.mjs";
const [BASE, BOOK] = process.argv.slice(2);
let fails = 0;
const ok = (c, msg) => { console.log((c ? "  ok   " : "  FAIL ") + msg); if (!c) fails++; };
const R = sel => `JSON.stringify(document.querySelector('${sel}').getBoundingClientRect())`;
const VISIBLE = "[...document.querySelectorAll('#typo [data-pane]')].filter(e => e.offsetParent).map(e => e.dataset.pane).join()";
for (const [W, H, phone] of [[390, 844, true], [360, 640, true], [1280, 800, false]]) {
  const p = await launch({ width: W, height: H, touch: phone });
  await p.goto(`${BASE}/reader/reader.html#book=${encodeURIComponent("../Job/Publish/" + BOOK)}`);
  await p.waitFor("typeof rendition !== 'undefined' && rendition && rendition.location && rendition.location.start");
  await sleep(1200);
  console.log(phone ? `phone ${W}x${H}` : "desktop");
  if (phone) await p.tap(W / 2, 300);
  await p.eval("document.getElementById('typoBtn').click()"); await sleep(500);
  ok(await p.eval("document.querySelectorAll('#typo [role=tab]').length") === 3, "three tabs");
  ok(await p.eval(VISIBLE) === "size", "Size shown first: " + await p.eval(VISIBLE));
  await p.eval("document.querySelector('#typo [data-tab=font]').click()"); await sleep(200);
  ok(await p.eval(VISIBLE) === "font", "Font tab shows only the fonts");
  ok(await p.eval("getComputedStyle(document.getElementById('typo')).backgroundColor").then(c => !/\/ 0\.|rgba/.test(c)), "not see-through");
  const t = JSON.parse(await p.eval(R("#typo"))), h = JSON.parse(await p.eval(R("header")));
  if (phone) {
    ok(Math.abs(t.top - h.bottom) <= 1 && t.left === 0 && t.width === W, `sheet under the toolbar, full width (${JSON.stringify([t.top, h.bottom, t.left, t.width])})`);
    ok(H - t.bottom >= 180, `the book's text seen below it (${Math.round(H - t.bottom)}px)`);
    for (const tab of ["size", "font", "layout"]) {
      await p.eval(`document.querySelector('#typo [data-tab=${tab}]').click()`); await sleep(150);
      const [sh, ch, sw, cw] = JSON.parse(await p.eval("(e => JSON.stringify([e.scrollHeight, e.clientHeight, e.scrollWidth, e.clientWidth]))(document.getElementById('typo'))"));
      ok(sh <= ch + 1, `${tab}: all of it seen without scrolling (${sh} of ${ch})`);
      ok(sw <= cw + 1, `${tab}: nothing past the screen's edge (${sw} of ${cw})`);
      const b = JSON.parse(await p.eval(R("#typo")));
      ok(H - b.bottom >= 180, `${tab}: the book's text seen below it (${Math.round(H - b.bottom)}px)`);
    }
    await p.eval("document.querySelector('#typo [data-tab=font]').click()"); await sleep(150);
    if (H === 844) await p.shot("phone-sheet.png");
  } else ok(t.width < 400 && t.right > W - 20, "desktop: popover on the right as before");
  // closes, and opens again on the tab used last
  await p.eval("document.getElementById('typoBtn').click()"); await sleep(400);
  ok(!(await p.eval("document.getElementById('typo').classList.contains('open')")), "closes");
  await p.eval("document.getElementById('typoBtn').click()"); await sleep(400);
  ok(await p.eval(VISIBLE) === "font", "opens on the last tab");
  await p.eval("document.querySelector('#typo [data-tab=size]').click()"); await sleep(100);
  // the number between the A buttons: back to 100% in one press
  const pct = () => p.eval("document.getElementById('fontPct').textContent");
  ok(await p.eval("document.getElementById('fontPct').disabled"), "at 100% the number does nothing");
  await p.eval("document.getElementById('bigger').click()"); await sleep(300);
  await p.eval("document.getElementById('bigger').click()"); await sleep(300);
  ok(await pct() === "120%", "two steps bigger: " + await pct());
  await p.eval("document.getElementById('fontPct').click()"); await sleep(300);
  ok(await pct() === "100%" && await p.eval("JSON.parse(localStorage.getItem('epubReader:prefs')).font") === 100,
     "the number: back to 100% (" + await pct() + ")");
  // the theme button stands first, left of Aa
  const x = id => p.eval(`document.getElementById('${id}').getBoundingClientRect().left`);
  ok(await x("themeBtn") < await x("typoBtn"), "the theme button left of Aa");
  p.close();
}
console.log(fails ? `${fails} FAILED` : "ALL OK");
process.exit(fails ? 1 : 0);
