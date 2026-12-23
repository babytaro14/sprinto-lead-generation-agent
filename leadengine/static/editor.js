"use strict";
/* The email editor: the choices, and the cleaner every edited message passes through here. The server cleans it again. */
(() => {
const FONTS = [['Sans Serif', '"Instrument Sans", sans-serif'], ['Serif', '"times new roman", serif'], ['Fixed Width', 'monospace'], ['Wide', '"arial black", sans-serif'], ['Narrow', '"arial narrow", sans-serif'],
  ['Comic Sans MS', '"comic sans ms", sans-serif'], ['Garamond', 'garamond, "times new roman", serif'], ['Georgia', 'georgia, serif'], ['Tahoma', 'tahoma, sans-serif'], ['Trebuchet MS', '"trebuchet ms", sans-serif'], ['Verdana', 'verdana, sans-serif']];
const SIZES = [['Small', 2, 0.8125], ['Normal', 3, 1], ['Large', 4, 1.125], ['Huge', 6, 2]];
const ALIGNS = [['Left', 'justifyLeft'], ['Center', 'justifyCenter'], ['Right', 'justifyRight']];
const HUES = ['red', 'orange', 'yellow', 'green', 'teal', 'blue', 'purple', 'pink'];
const COLORS = [['#000000', 'Black'], ['#444444', 'Dark gray 3'], ['#666666', 'Dark gray 2'], ['#999999', 'Dark gray 1'], ['#cccccc', 'Gray'], ['#eeeeee', 'Light gray 1'], ['#f3f3f3', 'Light gray 2'], ['#ffffff', 'White']].concat(
  ...[['Bright', '#ff0000 #ff9900 #ffff00 #00ff00 #00ffff #0000ff #9900ff #ff00ff'], ['Pale', '#f4cccc #fce5cd #fff2cc #d9ead3 #d0e0e3 #cfe2f3 #d9d2e9 #ead1dc'], ['Soft', '#e06666 #f6b26b #ffd966 #93c47d #76a5af #6fa8dc #8e7cc3 #c27ba0'],
    ['Strong', '#cc0000 #e69138 #f1c232 #6aa84f #45818e #3d85c6 #674ea7 #a64d79'], ['Dark', '#990000 #b45f06 #bf9000 #38761d #134f5c #0b5394 #351c75 #741b47']].map(([n, row]) => row.split(' ').map((c, i) => [c, n + ' ' + HUES[i]])));
const EMOJI = [['🙂', 'Smile'], ['😀', 'Grin'], ['😄', 'Happy'], ['😂', 'Laughing'], ['😉', 'Wink'], ['😊', 'Blush'], ['😍', 'Heart eyes'], ['🤔', 'Thinking'], ['😅', 'Relieved'], ['😎', 'Cool'], ['🙌', 'Raised hands'], ['👏', 'Clapping'], ['👍', 'Thumbs up'], ['👋', 'Wave'], ['🙏', 'Thank you'], ['🤝', 'Handshake'],
  ['💪', 'Strong'], ['✅', 'Check mark'], ['❌', 'Cross mark'], ['⭐', 'Star'], ['🔥', 'Fire'], ['🎉', 'Party'], ['🚀', 'Rocket'], ['💡', 'Idea'], ['📅', 'Calendar'], ['📎', 'Paper clip'], ['📈', 'Chart up'], ['📞', 'Phone'], ['✉️', 'Envelope'], ['🔒', 'Lock'], ['⏰', 'Alarm clock'], ['❤️', 'Heart']];
const POP_W = { font: 200, size: 160, align: 140, color: 366, emoji: 286, link: 330 };
const QUOTE_CSS = 'margin:0 0 0 .8ex;border-left:1px solid #ccc;padding-left:1ex';
const esc = (x) => x.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const toHtml = (text) => text.split('\n').map((x) => '<div>' + (esc(x) || '<br>') + '</div>').join('');
const safeUrl = (raw) => {
  const u = raw.trim();
  if (!u || /\s/.test(u)) return '';
  if (/^(https?:\/\/|mailto:)\S+$/i.test(u)) return u;
  if (/^[^@/:]+@[^@/:]+\.[^@/:]+$/.test(u)) return 'mailto:' + u;
  return /^[\w-]+(\.[\w-]+)+(:\d+)?([/?#]\S*)?$/.test(u) ? 'https://' + u : '';
};
const KEEP = new Set(['B', 'STRONG', 'I', 'EM', 'U', 'S', 'STRIKE', 'DEL', 'A', 'SPAN', 'DIV', 'P', 'BR', 'UL', 'OL', 'LI', 'BLOCKQUOTE']);
const DROP = new Set(['SCRIPT', 'STYLE', 'TITLE', 'META', 'LINK', 'IFRAME', 'OBJECT', 'EMBED', 'SVG', 'MATH', 'TEMPLATE', 'NOSCRIPT', 'TEXTAREA', 'SELECT']);
const STYLES = ['color', 'background-color', 'font-weight', 'font-style', 'text-decoration-line', 'text-align'];
const WORDS = { 'x-small': 0.8125, small: 0.8125, medium: 1, large: 1.125, 'x-large': 1.5, 'xx-large': 2, 'xxx-large': 2 };
// Keeps only the formatting the toolbar can make. Sizes become em so an email looks the same in every panel.
const clean = (html) => {
  if (typeof DOMParser === 'undefined') return html;
  const doc = new DOMParser().parseFromString(html, 'text/html');
  const walk = (from, to, scale) => from.childNodes.forEach((n) => {
    if (n.nodeType === 3) return void to.appendChild(doc.createTextNode(n.data));
    if (n.nodeType !== 1 || DROP.has(n.tagName.toUpperCase())) return;
    const heading = /^H[1-6]$/.test(n.tagName);
    if (!KEEP.has(n.tagName) && !heading) return walk(n, to, scale);
    const out = doc.createElement(heading ? 'div' : n.tagName);
    const css = [];
    let now = scale;
    if (n.style) {
      STYLES.forEach((k) => { const v = n.style.getPropertyValue(k); if (v && !/url|var|expression/i.test(v)) css.push(k.replace('-line', '') + ':' + v); });
      const f = n.style.fontFamily;
      if (f && !/instrument/i.test(f)) css.push('font-family:' + f.replace(/[^\w\s,"'-]/g, ''));
      const z = n.style.fontSize;
      const want = z in WORDS ? WORDS[z] : /em$/.test(z) && !/rem$/.test(z) ? parseFloat(z) * scale : /px$/.test(z) ? parseFloat(z) / 16 : /pt$/.test(z) ? parseFloat(z) / 12 : 0;
      if (want) { now = Math.min(2, Math.max(0.75, want)); if (Math.abs(now / scale - 1) > 0.01) css.push('font-size:' + +(now / scale).toFixed(4) + 'em'); else now = scale; }
    }
    if (heading) css.push('font-weight:bold');
    if (n.tagName === 'BLOCKQUOTE') css.push(isIndent(n) ? 'margin:0 0 0 40px;border:none;padding:0' : QUOTE_CSS);
    if (n.tagName === 'P') css.push('margin:0 0 1em');
    if (n.tagName === 'A') {
      const u = safeUrl(n.getAttribute('href') || '');
      if (!u) return walk(n, to, scale);
      out.setAttribute('href', u); out.setAttribute('target', '_blank'); out.setAttribute('rel', 'noopener noreferrer');
    }
    if (css.length) out.setAttribute('style', css.join(';'));
    walk(n, out, now);
    if (out.tagName === 'SPAN' && !css.length) while (out.firstChild) to.appendChild(out.firstChild); else to.appendChild(out);
  });
  const box = doc.createElement('div');
  walk(doc.body, box, 1);
  return box.innerHTML;
};
const isIndent = (n) => n.style.marginLeft === '40px';
const $ = (s) => document.querySelector(s);
const dlg = $("#editor"), write = $("#write"), tools = $("#tools"), pop = $("#pop"), subject = $("#ed-subject");
const swatch = (kind) => COLORS.map(([css, say], i) => `<button type="button" data-${kind}="${i}" aria-label="${say}" title="${say}" style="background:${css}"></button>`).join("");
let menu = "", menuFrom = null, range = null, linkNode = null, linkWas = "", before = null, onSave = null, busy = false, fmt = {};

const inside = () => { const s = window.getSelection(); return s && s.rangeCount && write.contains(s.anchorNode) ? s : null; };
function around(css) {                         // the nearest element of one kind around the caret, inside the message only
  const s = inside(); if (!s) return null;
  const n = s.anchorNode.nodeType === 1 ? s.anchorNode : s.anchorNode.parentElement, hit = n && n.closest(css);
  return hit && hit !== write && write.contains(hit) ? hit : null;
}
function readFormat() {
  const s = inside(); if (!s || !dlg.open) return;
  range = s.getRangeAt(0).cloneRange();
  const on = (c) => document.queryCommandState(c), val = (c) => String(document.queryCommandValue(c) || "");
  const first = (f) => f.split(",")[0].replace(/["']/g, "").trim().toLowerCase(), q = around("blockquote");
  const font = FONTS.find((f) => first(f[1]) === first(val("fontName"))), size = SIZES.find((z) => String(z[1]) === val("fontSize"));
  fmt = { bold: on("bold"), italic: on("italic"), underline: on("underline") && !around("a"), strike: on("strikeThrough"), ol: on("insertOrderedList"), ul: on("insertUnorderedList"),
    quote: !!q && !isIndent(q), link: !!around("a"), font: font ? font[0] : "Sans Serif", size: size ? size[0] : "Normal", align: on("justifyCenter") ? "Center" : on("justifyRight") ? "Right" : "Left" };
  for (const k of ["bold", "italic", "underline", "strike", "ol", "ul", "quote", "link"]) {
    const b = tools.querySelector(`[data-act="${k}"]`); b.classList.toggle("on", fmt[k]); if (k !== "link") b.setAttribute("aria-pressed", fmt[k]);
  }
  $("#ed-font").textContent = fmt.font; $("#ed-size").textContent = fmt.size; $("#ed-ink").style.borderBottomColor = val("foreColor") || "#171717";
}
function aim() {                               // puts the caret back where it was if a menu or field took it
  if (document.activeElement !== write) write.focus();
  if (inside() && !range) return;
  const s = window.getSelection(); if (range) { s.removeAllRanges(); s.addRange(range); }
}
function run(cmd, value = null, css = false) {
  aim(); document.execCommand("styleWithCSS", false, css); document.execCommand(cmd, false, value); shut(false); check(); readFormat();
}
const act = { undo: () => run("undo"), redo: () => run("redo"), bold: () => run("bold"), italic: () => run("italic"), underline: () => run("underline"), strike: () => run("strikeThrough"),
  ol: () => run("insertOrderedList"), ul: () => run("insertUnorderedList"), indent: () => run("indent"), outdent: () => run("outdent"), clear: () => run("removeFormat"),
  quote: () => { aim(); const q = around("blockquote"); run("formatBlock", q && !isIndent(q) ? "div" : "blockquote"); } };

const options = (kind, all, now, css) => all.map((x, i) => `<button type="button" role="menuitemradio" aria-checked="${x[0] === now}" class="opt${x[0] === now ? " on" : ""}" data-${kind}="${i}" style="${esc(css(x))}">${esc(x[0])}</button>`).join("");
const MENUS = {
  font: () => ["menu", "Font", options("font", FONTS, fmt.font, (x) => "font-family:" + x[1])],
  size: () => ["menu", "Size", options("size", SIZES, fmt.size, (x) => `font-size:${x[2] * 16}px`)],
  align: () => ["menu", "Align", options("align", ALIGNS, fmt.align, () => "")],
  color: () => ["group", "Text and background color", `<div style="display:flex;flex-wrap:wrap;gap:12px 16px;padding:6px"><div><div style="margin-bottom:6px;font-size:13px">Text color</div><div class="sw">${swatch("ink")}</div></div><div><div style="margin-bottom:6px;font-size:13px">Background color</div><div class="sw">${swatch("fill")}</div></div></div>`],
  emoji: () => ["group", "Emoji", `<div class="emo">${EMOJI.map(([c, say], i) => `<button type="button" data-emoji="${i}" aria-label="${say}" title="${say}">${c}</button>`).join("")}</div>`],
  link: () => ["group", "Link", `<div style="display:flex;flex-direction:column;gap:10px;width:300px;max-width:100%;padding:8px"><label class="field" for="lk-text"><span>Text</span><input id="lk-text" class="ctl" type="text" autocomplete="off"></label>
    <label class="field" for="lk-url"><span>Link</span><input id="lk-url" class="ctl" type="text" inputmode="url" autocomplete="off" placeholder="sprinto.com"></label><p id="lk-bad" style="font-size:14px;color:#b3261b" role="alert" hidden>Enter a web address or an email address.</p>
    <div style="display:flex;justify-content:flex-end;gap:8px">${linkNode ? `<button type="button" class="btn" data-link="remove">Remove</button>` : ""}<button type="button" class="btn" data-link="apply">Apply</button></div></div>`],
};
function shut(back) {
  if (menuFrom) menuFrom.setAttribute("aria-expanded", "false");
  menu = ""; pop.innerHTML = ""; if (back) aim();
}
function openMenu(k, b, byKey) {
  if (menu === k) return shut(true);
  shut(false);
  if (k === "link") { aim(); linkNode = around("a"); linkWas = linkNode ? linkNode.textContent : String(window.getSelection()).trim(); }
  const [role, label, html] = MENUS[k](), box = tools.getBoundingClientRect(), r = b.getBoundingClientRect();
  menu = k; menuFrom = b; b.setAttribute("aria-expanded", "true");
  const left = Math.max(12, Math.min(r.left - box.left, box.width - POP_W[k] - 12));
  pop.innerHTML = `<div class="pop" role="${role}" aria-label="${label}" style="left:${left}px;bottom:${box.bottom - r.top + 6}px">${html}</div>`;
  if (k === "link") { $("#lk-text").value = linkWas; $("#lk-url").value = linkNode ? linkNode.getAttribute("href") : ""; $(linkWas ? "#lk-url" : "#lk-text").focus(); }
  else if (byKey) (pop.querySelector(".on") || pop.querySelector("button")).focus();
}
function applyLink() {
  const raw = $("#lk-url").value, url = safeUrl(raw), text = $("#lk-text").value.trim() || raw.trim();
  if (!url) { $("#lk-bad").hidden = false; return; }
  aim(); const s = window.getSelection();
  if (linkNode) { const r = document.createRange(); r.selectNode(linkNode); s.removeAllRanges(); s.addRange(r); range = r.cloneRange(); }
  if (text === linkWas && !s.isCollapsed) run("createLink", url); else run("insertHTML", `<a href="${esc(url)}">${esc(text)}</a>`);
}
function removeLink() {
  aim(); const r = document.createRange(), s = window.getSelection();
  r.selectNodeContents(linkNode); s.removeAllRanges(); s.addRange(r); range = r.cloneRange(); run("unlink");
}
tools.addEventListener("mousedown", (e) => { if (e.target.closest("button") && !e.target.closest("[data-link]")) e.preventDefault(); });   // the message keeps its selection
tools.addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  const d = b.dataset;
  if (d.act) return act[d.act] ? act[d.act]() : openMenu(d.act, b, e.detail === 0);
  if (d.font) return run("fontName", FONTS[d.font][1], true);
  if (d.size) return run("fontSize", SIZES[d.size][1], true);
  if (d.align) return run(ALIGNS[d.align][1], null, true);
  if (d.ink) return run("foreColor", COLORS[d.ink][0], true);
  if (d.fill) return run("hiliteColor", COLORS[d.fill][0], true);
  if (d.emoji) return run("insertText", EMOJI[d.emoji][0]);
  if (d.link) return d.link === "apply" ? applyLink() : removeLink();
});

/* ---- opening, checking and saving ---- */
function check(msg) {
  const bad = !subject.value.trim() || !write.innerText.trim();
  $("#ed-bad").textContent = msg || "Add a subject and a message to save."; $("#ed-bad").hidden = !msg && !bad; $("#ed-save").disabled = bad || busy;
  return !bad;
}
function open({ name, prefix, to, subject: s, body, html, save }) {
  $("#edh").textContent = `Edit email to ${name}`; $("#ed-to").textContent = to; $("#ed-name").textContent = prefix ? `${name} -` : "";
  subject.value = s; write.innerHTML = clean(html || toHtml(body)); before = { subject: s, html: clean(write.innerHTML) };
  onSave = save; range = null; shut(false); check(); dlg.showModal(); write.focus();
  const sel = window.getSelection(); sel.selectAllChildren(write); sel.collapseToEnd(); readFormat();
}
function drop() { onSave = null; shut(false); dlg.close(); }
async function finish() {                      // closing saves, as Gmail does. Only the bin throws the changes away
  if (!onSave || busy) return;
  const now = { subject: subject.value.trim(), html: clean(write.innerHTML), body: write.innerText.trim() };
  if (now.subject === before.subject && now.html === before.html) return drop();
  if (!check()) return;
  busy = true; $("#ed-save").disabled = true; $("#ed-save").textContent = "Saving"; write.contentEditable = "false";
  try { await onSave(now); drop(); } catch (x) { busy = false; check(x.message); }       // what you typed stays, so nothing is lost
  finally { busy = false; write.contentEditable = "true"; $("#ed-save").textContent = "Save draft"; if (onSave) $("#ed-save").disabled = false; }
}
write.contentEditable = "true"; write.spellcheck = true;
write.addEventListener("input", () => { check(); readFormat(); });
write.addEventListener("paste", (e) => {
  e.preventDefault();
  const html = e.clipboardData.getData("text/html"), text = e.clipboardData.getData("text/plain");
  if (html) document.execCommand("insertHTML", false, clean(html)); else document.execCommand("insertText", false, text);
});
write.addEventListener("drop", (e) => e.preventDefault());
write.addEventListener("click", (e) => { if (e.target.closest("a")) e.preventDefault(); });
write.addEventListener("keydown", (e) => {
  if (!(e.metaKey || e.ctrlKey) || e.altKey) return;
  const k = e.shiftKey ? { Digit7: "ol", Digit8: "ul", Digit9: "quote", KeyX: "strike" }[e.code]
    : { KeyB: "bold", KeyI: "italic", KeyU: "underline", KeyK: "link", Backslash: "clear", BracketLeft: "outdent", BracketRight: "indent" }[e.code];
  if (!k) return;
  e.preventDefault(); if (k === "link") openMenu("link", tools.querySelector('[data-act="link"]'), true); else act[k]();
});
subject.addEventListener("input", () => check());
document.addEventListener("selectionchange", readFormat);
dlg.addEventListener("cancel", (e) => { e.preventDefault(); if (menu) shut(true); else finish(); });
dlg.addEventListener("mousedown", (e) => { if (menu && !e.target.closest(".pop,[aria-expanded=true]")) shut(false); });
dlg.addEventListener("keydown", (e) => {
  const box = e.target.closest(".pop"); if (!box) return;
  if (e.key === "Enter" && e.target.tagName === "INPUT") { e.preventDefault(); return applyLink(); }
  const by = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key]; if (!by || e.target.tagName === "INPUT") return;
  e.preventDefault(); const all = [...box.querySelectorAll("button")], next = all[all.indexOf(document.activeElement) + by * (all.length > 11 && /Up|Down/.test(e.key) ? 8 : 1)];
  if (next) next.focus();
});
$("#ed-save").addEventListener("click", finish); $("#ed-close").addEventListener("click", finish); $("#ed-drop").addEventListener("click", () => { if (!busy) drop(); });
$("#ed-full").addEventListener("click", () => { const on = dlg.classList.toggle("full"), say = on ? "Exit full screen" : "Full screen"; $("#ed-full").title = say; $("#ed-full").setAttribute("aria-label", say); shut(false); });
$("#ed-bar").addEventListener("click", () => { const bar = tools.querySelector(".tbar"); bar.hidden = !bar.hidden; $("#ed-bar").classList.toggle("on", !bar.hidden); $("#ed-bar").setAttribute("aria-pressed", !bar.hidden); shut(false); });
window.EmailEditor = { open, clean, toHtml };
})();
