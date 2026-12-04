// The size of a book's own text. Some books make all their text smaller or larger with their own
// styles (p { font-size: 80% }), so the reader's "120%" came out as 96% in one book and 120% in
// another. Here the book's chapters are read once, without showing them: each piece of text gets the
// size the book's styles give it (the cascade worked out with the browser's own selector matching),
// the characters are counted per size, and the size of most of the text is the book's main text.
// The reader then sets its size divided by that, so the main text of every book is the size chosen,
// and footnotes, quotes and headings keep the proportions the book gave them.
(function () {
  "use strict";
  var KEYWORDS = { "xx-small": 9, "x-small": 10, small: 13, medium: 16, large: 18, "x-large": 24, "xx-large": 32, "xxx-large": 48 };
  var HEADINGS = { h1: 2, h2: 1.5, h3: 1.17, h4: 1, h5: 0.83, h6: 0.67 };   // the browser's own sizes
  var FONT_ATTR = [0, 10, 13, 16, 18, 24, 32, 48];                          // <font size="1".."7">
  var ABSOLUTE = { px: 1, pt: 4 / 3, pc: 16, in: 96, cm: 96 / 2.54, mm: 96 / 25.4, q: 96 / 101.6 };
  // not counted: code and the like (the browser shows monospaced text smaller of itself, and it is
  // never a book's main text), scripts and styles, the text of pictures and formulas
  var SKIP = "pre, code, kbd, samp, tt, script, style, svg, math";
  var IMPORT = /@import\s+(?:url\()?\s*["']?([^"')\s;]+)["']?\s*\)?[^;]*;/g;

  // "h1, p.x:not(.y, .z)" → ["h1", "p.x:not(.y, .z)"]
  function splitSelectors(s) {
    var out = [], depth = 0, cur = "";
    for (var i = 0; i < s.length; i++) {
      var ch = s[i];
      if (ch === "(" || ch === "[") depth++;
      else if (ch === ")" || ch === "]") depth--;
      if (ch === "," && depth === 0) { out.push(cur.trim()); cur = ""; } else cur += ch;
    }
    if (cur.trim()) out.push(cur.trim());
    return out;
  }
  function cmpSpec(x, y) { return x[0] - y[0] || x[1] - y[1] || x[2] - y[2]; }
  // [ids, classes + attributes + pseudo-classes, types]
  function specificity(sel) {
    var a = 0, b = 0, c = 0;
    sel = sel.replace(/"[^"]*"|'[^']*'/g, "");
    sel = sel.replace(/:where\((?:[^()]|\([^()]*\))*\)/g, "");   // counts nothing
    sel = sel.replace(/:(not|is|has|matches)\(((?:[^()]|\([^()]*\))*)\)/g, function (m, f, inner) {
      var best = splitSelectors(inner).map(specificity).sort(cmpSpec).pop() || [0, 0, 0];
      a += best[0]; b += best[1]; c += best[2];
      return "";
    });
    a += (sel.match(/#[\w-]+/g) || []).length;
    b += (sel.match(/\.[\w-]+|\[[^\]]*\]|:(?!:)[\w-]+(\([^)]*\))?/g) || []).length;
    c += (sel.replace(/\[[^\]]*\]/g, "").match(/(^|[\s>+~(])([a-zA-Z][\w-]*)/g) || []).length;
    c += (sel.match(/::[\w-]+/g) || []).length;
    return [a, b, c];
  }

  // A font-size value with the parent's size: { px, scales } (scales: follows the reader's size,
  // which it sets on <body>); null when it isn't understood (calc(), vw: the parent's size is kept)
  function resolve(v, parent, rootPx) {
    v = v.trim().toLowerCase();
    if (v === "inherit" || v === "unset") return parent;
    if (v === "initial") return { px: 16, scales: false };
    if (KEYWORDS[v]) return { px: KEYWORDS[v], scales: false };
    if (v === "smaller") return { px: parent.px / 1.2, scales: parent.scales };
    if (v === "larger") return { px: parent.px * 1.2, scales: parent.scales };
    var m = v.match(/^(-?[\d.]+)(%|em|ex|ch|rem|px|pt|pc|in|cm|mm|q)?$/);
    if (!m) return null;
    var n = +m[1], u = m[2] || "px";
    if (u === "%") return { px: parent.px * n / 100, scales: parent.scales };
    if (u === "em") return { px: parent.px * n, scales: parent.scales };
    if (u === "ex" || u === "ch") return { px: parent.px * n / 2, scales: parent.scales };
    if (u === "rem") return { px: rootPx * n, scales: false };   // the reader sets <body>, not the root
    return { px: n * ABSOLUTE[u], scales: false };
  }

  // The font-size rules of a stylesheet's text, once per text (most books repeat the same <style>
  // in every chapter): [{ sels: [[selector, specificity]], value, important }]
  var parsed = new Map();
  function sizeRules(text) {
    var hit = parsed.get(text);
    if (hit) return hit;
    var out = [], sheet = new CSSStyleSheet();
    try { sheet.replaceSync(text.replace(IMPORT, "")); } catch (e) { parsed.set(text, out); return out; }
    (function walk(rules) {
      for (var i = 0; i < rules.length; i++) {
        var r = rules[i];
        if (r instanceof CSSStyleRule) {
          var v = r.style.getPropertyValue("font-size");
          // every rule takes a place in the order, with a font size or without
          var rule = { sels: [], value: v, important: r.style.getPropertyPriority("font-size") === "important" };
          if (v) splitSelectors(r.selectorText).forEach(function (s) {
            if (!/::|:(before|after|first-letter|first-line)\b/.test(s)) rule.sels.push([s, specificity(s)]);
          });
          out.push(rule);
        } else if (r instanceof CSSMediaRule) {
          if (window.matchMedia(r.media.mediaText).matches) walk(r.cssRules);
        } else if (window.CSSSupportsRule && r instanceof CSSSupportsRule) {
          if (CSS.supports(r.conditionText)) walk(r.cssRules);
        } else if (r.cssRules) walk(r.cssRules);
      }
    })(sheet.cssRules);
    if (parsed.size > 200) parsed.clear();
    parsed.set(text, out);
    return out;
  }

  // The chapter's stylesheets in order, as text: <link>ed files (and what they @import) and <style>s.
  // load(path) gives a file of the book as text; texts: a Map of the files already read.
  async function sheetsOf(doc, docUrl, load, texts) {
    var out = [];
    async function add(href, base, seen) {
      var abs = /^[a-z][\w+.-]*:/i.test(base), u = new URL(href, abs ? base : "http://x" + base);
      var path = abs ? u.href : u.pathname;   // still %-encoded: epub.js decodes it
      if (seen.has(path)) return;
      seen.add(path);
      var t = texts.get(path);
      if (t === undefined) {
        try { t = await load(path); } catch (e) { t = null; }
        if (typeof t !== "string") t = null;
        texts.set(path, t);
      }
      if (t === null) return;
      for (var m of t.matchAll(IMPORT)) await add(m[1], path, seen);
      out.push(t);
    }
    var els = doc.querySelectorAll("link, style");
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      if (el.localName === "link") {
        if (/(^|\s)stylesheet(\s|$)/i.test(el.getAttribute("rel") || "") && el.getAttribute("href"))
          await add(el.getAttribute("href"), docUrl, new Set());
      } else {
        for (var m of el.textContent.matchAll(IMPORT)) await add(m[1], docUrl, new Set());
        out.push(el.textContent);
      }
    }
    return out;
  }

  var styleBox = document.createElement("div");
  function inlineSize(el) {   // an element's own style="font-size: …": [value, important] or null
    var st = el.getAttribute("style");
    if (!st || !/font/i.test(st)) return null;
    styleBox.setAttribute("style", st);
    var v = styleBox.style.getPropertyValue("font-size");
    return v ? [v, styleBox.style.getPropertyPriority("font-size") === "important"] : null;
  }

  // Characters of the chapter's text per size: { "1.00": 51234, "0.80": 312 } — sizes relative to
  // the reader's size; text that doesn't follow it (sizes in px, pt, rem) under "abs 0.75" etc.
  function histogram(doc, cssTexts) {
    var hist = {}, body = doc.body || doc.querySelector("body");
    if (!body) return hist;
    var best = new Map(), order = 0;   // element → [important, specificity, order, value]
    cssTexts.forEach(function (text) {
      sizeRules(text).forEach(function (rule) {
        order++;
        rule.sels.forEach(function (s) {
          var els;
          try { els = doc.querySelectorAll(s[0]); } catch (e) { return; }
          var cand = [rule.important ? 1 : 0, s[1], order, rule.value];
          for (var i = 0; i < els.length; i++) {
            var cur = best.get(els[i]);
            if (!cur || cur[0] < cand[0] || cur[0] === cand[0] && (cmpSpec(cur[1], cand[1]) < 0 ||
                cmpSpec(cur[1], cand[1]) === 0 && cur[2] < cand[2])) best.set(els[i], cand);
          }
        });
      });
    });
    function own(el) {   // the winning value: !important rule > style="" > other rules
      var rule = best.get(el), inl = inlineSize(el);
      if (inl && (inl[1] || !rule || !rule[0])) return inl[0];
      return rule ? rule[3] : null;
    }
    var root = doc.documentElement, rootSize = { px: 16, scales: false }, rv = own(root);
    if (rv) rootSize = resolve(rv, rootSize, 16) || rootSize;
    var rootPx = rootSize.px;
    // The reader writes its size on <body> (style="font-size: 120%" of the root's size, not
    // important): only an !important rule of the book's beats it, and then the reader's size is lost
    var bodySize = { px: rootPx, scales: true }, br = best.get(body);
    if (br && br[0]) bodySize = { px: (resolve(br[3], bodySize, rootPx) || bodySize).px, scales: false };
    (function visit(el, parent) {
      for (var c = el.firstChild; c; c = c.nextSibling) {
        if (c.nodeType === 3) {
          var len = c.data.replace(/\s+/g, "").length;
          if (len) {
            var key = (parent.scales ? "" : "abs ") + (parent.px / 16).toFixed(2);   // the reader at 100%
            hist[key] = (hist[key] || 0) + len;
          }
        } else if (c.nodeType === 1 && !c.matches(SKIP)) {
          var s, v = own(c), tag = c.localName;
          if (v) s = resolve(v, parent, rootPx) || parent;
          else if (HEADINGS[tag]) s = { px: parent.px * HEADINGS[tag], scales: parent.scales };
          else if (tag === "small" || tag === "sub" || tag === "sup") s = { px: parent.px / 1.2, scales: parent.scales };
          else if (tag === "big") s = { px: parent.px * 1.2, scales: parent.scales };
          else if (tag === "font" && c.getAttribute("size")) {
            var a = c.getAttribute("size").trim(), n = /^[+-]/.test(a) ? 3 + +a : +a;
            s = { px: FONT_ATTR[Math.max(1, Math.min(7, Math.round(n) || 3))], scales: false };
          } else s = parent;
          visit(c, s);
        }
      }
    })(body, bodySize);
    return hist;
  }

  // The reader's size is multiplied by this: 1 / the size of most of the book's text. 1 when that is
  // within 5% of the reader's own size or doesn't follow it at all (px); at most 0.6..2.
  function scaleOf(hist) {
    var top = null;
    for (var k in hist) if (top === null || hist[k] > hist[top]) top = k;
    if (top === null || /^abs/.test(top)) return 1;
    var scale = 1 / +top;
    if (!isFinite(scale) || Math.abs(scale - 1) < 0.05) return 1;
    return Math.round(Math.min(2, Math.max(0.6, scale)) * 1000) / 1000;
  }

  function add(into, h) { for (var k in h) into[k] = (into[k] || 0) + h[k]; return into; }

  // A book's measurement: chapter() for each chapter as it is read (any order, any number of times),
  // then result(sections) reads the chapters not seen yet itself and gives the scale.
  //   load(path) → a file of the book as text (its stylesheets);  open(section) → its document
  function measure(load, open) {
    var hists = new Map(), pending = new Map(), texts = new Map();
    function chapter(doc, section) {
      if (!section || hists.has(section.index) || pending.has(section.index)) return pending.get(section.index);
      var p = sheetsOf(doc, section.url, load, texts)
        .then(function (css) { hists.set(section.index, histogram(doc, css)); })
        .catch(function () { hists.set(section.index, {}); })
        .finally(function () { pending.delete(section.index); });
      pending.set(section.index, p);
      return p;
    }
    async function result(sections, stillWanted) {
      for (var i = 0; i < sections.length; i++) {
        var s = sections[i];
        if (stillWanted && !stillWanted()) return null;
        if (hists.has(s.index)) continue;
        if (pending.has(s.index)) { await pending.get(s.index); continue; }
        var doc = null;
        try { doc = await open(s); } catch (e) {}
        if (doc && doc.documentElement) await chapter(doc, s); else hists.set(s.index, {});
        if (i % 5 === 4) await new Promise(function (r) { setTimeout(r); });   // keep the page responsive
      }
      await Promise.all(pending.values());
      var all = {};
      hists.forEach(function (h) { add(all, h); });
      return scaleOf(all);
    }
    return { chapter: chapter, result: result };
  }

  window.FontScale = { measure: measure, histogram: histogram, scaleOf: scaleOf, sheetsOf: sheetsOf,
                       specificity: specificity, VERSION: 1 };
})();
