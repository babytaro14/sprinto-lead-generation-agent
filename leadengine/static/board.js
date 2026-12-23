"use strict";
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const safe = (u) => /^https?:\/\//i.test(u || "");
const many = (n, one, more = one + "s") => `${n} ${n === 1 ? one : more}`;
const cap = (s) => s ? s[0].toUpperCase() + s.slice(1) : "";
const clock = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit" });
const time = (t) => t ? clock.format(new Date(t)) : "";
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const TAG = { "Interested": "tag yes", "Needs more info": "tag info", "Hesitant": "tag hes", "Not interested": "tag no" };
const REVIEW = 0.5;
const tag = (l, more = "") => `<span class="${TAG[l] || "tag"}${more}">${esc(l)}</span>`;
const role = (t) => esc(t).replace(/\bVp\b/g, "VP").replace(/ Of /g, " of ");
const mailbox = (e) => esc(e).replace("@", "@<wbr>");

const drawn = {};
function put(id, html) {                       // only what changed is redrawn, so nothing jumps, replays or loses its place
  if (drawn[id] === html) return false;
  const box = $(id), at = box.contains(document.activeElement) && document.activeElement.dataset.key;
  drawn[id] = html; box.innerHTML = html;
  if (at) { const again = box.querySelector(`[data-key="${CSS.escape(at)}"]`); if (again) again.focus({ preventScroll: true }); }
  return true;
}
async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(typeof d.detail === "string" ? d.detail : `The server answered ${r.status}`), { status: r.status });
  return d;
}
function notice(msg, bad) {
  const n = $("#notice"); n.textContent = msg; n.classList.toggle("bad", !!bad); n.hidden = !msg;
  clearTimeout(notice.t); notice.t = setTimeout(() => (n.hidden = true), bad ? 9000 : 4000);
}
function sourceName(u, news) {
  if (/ycombinator\.com\/companies/.test(u)) return "startup directory";
  if (u === news) return "funding news";
  const x = u.toLowerCase();
  if (/greenhouse|lever\.co|ashby|workable|career|\/jobs?\b/.test(x)) return "careers page";
  if (/g2\.com|capterra/.test(x)) return "review site";
  if (/\/(?:blog|news|press|journal)/.test(x)) return "blog post";
  if (/trust|security|compliance/.test(x)) return "security page";
  if (/pricing/.test(x)) return "pricing page";
  if (/about|company|team/.test(x)) return "about page";
  return "website";
}
function sources(c) {                          // one per kind of page, the funding news first
  const seen = new Set(), out = [];
  for (const l of [{ source_url: c.news, quote: null }, ...c.links]) {
    const name = sourceName(l.source_url || "", c.news);
    if (safe(l.source_url) && !seen.has(name)) { seen.add(name); out.push({ name, url: l.source_url, says: l.quote || (l.source_url === c.news ? (c.links.find((x) => x.source_url === c.news) || {}).quote : "") }); }
  }
  const first = { "funding news": 0, "careers page": 1, "review site": 3 };               // open roles say the most, a review site the least
  return out.sort((a, b) => (first[a.name] ?? 2) - (first[b.name] ?? 2)).slice(0, 4);
}
const why = (c) => c.why.slice(0, 3).map((w) => cap(w).replace(/\.$/, "").replace(/\bhipaa\b/g, "HIPAA").replace(/\bhr\b/g, "HR")).join(". ") + ".";

let S = null, open = null, chosen = false, front = null, sending = false, sent = null, stage = 1, locked = false, point = 0, side = null, sideSource = -1, turn = 0, newest = null, seen = null;

function draw() {
  const live = S.dataset === "real", err = S.auto && S.check.error, p = $("#pulse");
  p.classList.toggle("off", !!err || !S.auto || S.paused);
  p.lastElementChild.textContent = S.paused ? "Paused" : err ? `Gmail check failed: ${err}` : S.auto ? "Live, updates on its own" : "Automatic replies are off";
  $("#halt").hidden = !S.paused;
  put("#who", [S.sender && esc(S.sender), S.from && `Sending as ${esc(S.from)}`, S.to && `All emails go to ${esc(S.to)}`, !live && "Practice with invented companies", S.practice && "Practice = invented companies, simulated mail, same agent and models"].filter(Boolean).join(" · "));
  $("#full").hidden = S.operator === false; $("#pause").hidden = !S.operator; $("#pause").textContent = S.paused ? "Resume" : "Pause everything"; $("#unlock").hidden = !S.pin || S.operator;

  $("#fit-n").textContent = `${S.fit.length} matched`;
  put("#fit", (S.fit.length ? `<table class="t icp"><thead><tr><th scope="col" style="width:14%">Company</th><th scope="col" style="width:8%">Score</th><th scope="col" style="width:33%">Why it fits</th><th scope="col" style="width:11%">Contact</th><th scope="col" style="width:13%">Designation</th><th scope="col" style="width:21%">Email</th></tr></thead><tbody>${S.fit.map((c) =>
    `<tr><th scope="row"><button type="button" class="co" data-key="c${c.id}" data-side="${c.id}">${esc(c.name)}</button></th><td><button type="button" class="co" data-key="p${c.id}" data-side="${c.id}" aria-label="${esc(c.name)}, ${c.score} points. See the rubric">${c.score}</button></td><td>${esc(why(c))} ${sources(c).slice(0, 3).map((s, i) => `<button type="button" class="src" data-key="s${c.id}-${i}" data-side="${c.id}" data-source="${i}">${s.name}</button>`).join(", ")}</td><td>${esc(c.person || "Not found yet")}</td><td>${role(c.title || "")}</td><td><span class="mail">${mailbox(c.email || "")}</span></td></tr>`).join("")}</tbody></table>` : `<p class="dim">No company fits yet.</p>`)
    + (S.fit.length < S.wanted && live && S.operator !== false ? `<p style="margin-top:14px"><button type="button" class="btn" data-key="more" id="more">Look for more companies</button></p>` : ""));

  drawScan(); drawReview(); drawStats(); drawTalks(); drawLog(); drawMeetings(); drawScore();
  if ($("#side").open) drawSide();
}

/* ---- review and send ---- */
const waiting = () => { const D = S.drafts, i = D.findIndex((d) => d.id === front); return i > 0 ? [D[i], ...D.filter((d) => d.id !== front)] : D; };
const subjectOf = (d) => `${d.subject.toLowerCase().includes(d.name.toLowerCase()) ? "" : `<strong style="font-weight:600">${esc(d.name)}</strong> - `}${esc(d.subject)}`;
function drawReview() {
  if (sending) return;                         // the email being sent stays on screen until the answer is in
  const D = waiting(), d = D[0];
  $("#rev").hidden = !d; $("#rev-none").hidden = !!d; $("#rev-n").textContent = !d ? "" : D.length > 1 ? `${S.drafts.indexOf(d) + 1} of ${D.length} drafts` : "1 draft waiting"; $("#rev-turn").hidden = D.length < 2;
  put("#rev-note", sent ? `Sent to ${esc(sent.name)}. <button type="button" class="src" data-key="seen" data-talk="${sent.id}">View conversation</button>` : "Nothing is sent until you approve it.");
  if (!d) return;
  if (front !== d.id) { front = d.id; $("#rev-ok").checked = false; }
  put("#rev-draft", `<div class="draft" style="animation:swap0 .45s var(--ease)"><div style="display:grid;grid-template-columns:62px minmax(0,1fr);gap:8px;padding-bottom:16px;border-bottom:1px solid #e8e8e5"><span class="dim">To</span><span style="overflow-wrap:anywhere">${esc(S.to || "No inbox is set")}</span><span class="dim">Subject</span><span>${subjectOf(d)}</span></div>
    <div class="rich" style="flex:1;font-size:18px;line-height:1.6">${d.html || EmailEditor.toHtml(d.body)}</div></div>`);
  $("#rev-send").disabled = $("#rev-edit").disabled = S.paused;
  $("#rev-held").hidden = $("#rev-okline").hidden = !d.held_reason; $("#rev-held").textContent = d.held_reason || "";
}
function turnDraft(by) {                       // the arrows, on screen and on the keyboard: round and round
  const D = S ? S.drafts : [], i = D.findIndex((d) => d.id === front);
  if (sending || D.length < 2) return;
  front = D[(Math.max(i, 0) + by + D.length) % D.length].id; $("#rev-ok").checked = false; drawReview();
  $("#say").textContent = `Draft for ${waiting()[0].name}`;
}
$("#rev-back").addEventListener("click", () => turnDraft(-1));
$("#rev-next").addEventListener("click", () => turnDraft(1));
document.addEventListener("keydown", (e) => {
  const by = { ArrowLeft: -1, ArrowRight: 1 }[e.key], at = $("#two").getBoundingClientRect();
  if (!by || e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || document.querySelector("dialog[open]")) return;
  if (e.target.closest?.("input,textarea,select,[contenteditable],[role=tab]") || at.bottom < 80 || at.top > innerHeight - 80) return;
  e.preventDefault(); turnDraft(by);
});
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
$("#rev-send").addEventListener("click", () => asOperator(async () => {
  const d = waiting()[0], b = $("#rev-send"); if (!d || sending) return;
  sending = true; b.disabled = $("#rev-edit").disabled = true; b.classList.add("going"); b.innerHTML = "<span>Sending</span>";
  try {
    if (d.status !== "approved") await api(`/api/drafts/${d.id}/approve`, { subject: d.subject, body: d.body, html: d.html || EmailEditor.toHtml(d.body), hash: d.hash });
    await api(`/api/drafts/${d.id}/send`, { override_facts: $("#rev-ok").checked });
    b.classList.remove("going"); b.innerHTML = `<svg class="tick" width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3 8.5l3.4 3.4L13 4.8" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"></path></svg><span>Sent</span>`;
    sent = { id: d.company_id, name: d.name }; $("#say").textContent = `Email sent to ${d.name}.`; $("#rev-ok").checked = false; open = d.company_id; turn += 1; chosen = false; seen = S.conversations[0]?.last_in || "";       // shown until somebody writes back
    await wait(900);
  } catch (x) { notice(x.message, true); }
  finally { sending = false; b.classList.remove("going"); b.innerHTML = "<span>Approve and send</span>"; b.disabled = $("#rev-edit").disabled = false; load(true); }
}));
$("#rev-edit").addEventListener("click", () => asOperator(() => {
  const d = waiting()[0]; if (!d || sending) return;
  EmailEditor.open({ name: d.name, prefix: !d.subject.toLowerCase().includes(d.name.toLowerCase()), to: S.to || "", subject: d.subject, body: d.body, html: d.html,
    save: async (now) => { await api(`/api/drafts/${d.id}/save`, { ...now, hash: d.hash }); front = d.id; $("#rev-ok").checked = false; await load(true); notice("Draft saved."); } });
}));

/* ---- numbers, conversations and the reading ---- */
function drawStats() {
  const L = S.counters, p = S.practice, k = { ...L };
  if (p) {
    for (const f of ["sent", "first", "replies", "meetings", "answered"]) k[f] = L[f] + p[f];
    k.seconds = k.answered ? ((L.seconds || 0) * L.answered + (p.seconds || 0) * p.answered) / k.answered : null;
  }
  const from = S.conversations.filter((c) => c.messages.some((m) => m.who === "them")).length, split = (f, plain) => p ? `${L[f]} live, ${p[f]} practice` : plain;
  const secs = k.seconds == null ? "–" : k.seconds < 100 ? `${Math.round(k.seconds)} s` : `${Math.round(k.seconds / 60)} min`;
  const cell = (n, title, sub, i) => `<div><div class="fig"><span class="n0" style="animation-delay:${.2 + i * .07}s">${n}</span></div><div style="margin-top:6px;font-weight:600">${title}</div><div class="dim">${sub}</div></div>`;
  put("#stats", [[k.sent, "Emails sent", split("sent", `${many(k.first, "first email")}, ${many(k.sent - k.first, "answer")}`)], [k.replies, "Replies received", split("replies", `from ${many(from, "company", "companies")}`)],
    [k.meetings, "Meetings booked", split("meetings", "with invites sent")], [secs, "Average agent reply time", split("answered", `across ${many(k.answered, "agent reply", "agent replies")}`)]].map((x, i) => cell(...x, i)).join(""));
}
const last = (c) => c && [...c.messages].reverse().find((m) => m.who === "them");
function working(c) {                          // a reply is in and the agent has not answered or stepped back yet
  const m = c && c.messages[c.messages.length - 1];
  return !!(m && m.who === "them" && m.open && !m.waiting && S.auto && !S.paused && Date.now() - new Date(m.at) < 180000);
}
function marked(text, words) {                 // their exact words, wherever the line breaks fall
  const w = (words || "").trim().split(/\s+/).filter(Boolean).map((x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+"), hit = w && new RegExp(w, "i").exec(text);
  return hit ? `${esc(text.slice(0, hit.index))}<mark>${esc(hit[0])}</mark>${esc(text.slice(hit.index + hit[0].length))}` : esc(text);
}
function drawTalks() {
  const C = S.conversations;
  if (seen !== null && ((C[0]?.last_in || "") > seen || chosen)) seen = null;
  if (seen !== null && C.some((c) => c.id === open)) { /* the email just sent */ }
  else if (!chosen || !C.some((c) => c.id === open)) { const top = C[0], recent = top && !top.practice && (last(top) || Date.now() - new Date(top.last) < 1800000), now = (recent ? top : C.find((c) => c.practice) || top)?.id ?? null; if (now !== open) { open = now; turn += 1; } }
  put("#talk-list", C.map((c) => {
    const right = working(c) ? `<span class="tag wait">Reading</span>` : last(c) ? tag(c.label) : `<span class="tag wait">Waiting</span>`;
    return `<button type="button" class="talk${c.id === open ? " on" : ""}" data-key="t${c.id}" data-id="${c.id}" aria-pressed="${c.id === open}"><span><span style="display:block;font-weight:600;line-height:1.4">${esc(c.name)}</span><span style="display:block;color:#62625f;font-size:13px">${c.practice ? "Practice · " : ""}${esc(c.person ? c.person + " · " : "")}${many(c.messages.length, "email")}${c.waiting ? " · needs you" : ""}</span></span>${right}</button>`;
  }).join("") || `<p class="dim" style="padding:4px 12px">No email has been sent yet.</p>`);

  const c = C.find((x) => x.id === open), m = last(c), k = `k${turn % 2}`;
  $("#h4b").textContent = c ? c.name + (c.practice ? " (practice)" : "") : "Conversation";
  const box = $("#chain"), low = box.scrollHeight - box.scrollTop - box.clientHeight < 60, was = drawTalks.was;
  const fresh = put("#chain", c ? c.messages.map((x) => `<div class="msg ${x.who === "them" ? "prospect" : "agent"} ${k}"><div style="display:flex;justify-content:space-between;gap:20px;margin-bottom:3px;color:#62625f;font-size:13px"><span>${x.who === "them" ? "Prospect to agent" : "Agent to prospect"}${x.seconds != null ? `, answered in ${Math.round(x.seconds)} s` : ""}</span><span>${time(x.at)}</span></div>${x.html ? `<div class="rich">${x.html}</div>` : `<div class="words">${x === m ? marked(x.text, x.reading.words) : esc(x.text)}</div>`}</div>`).join("")
    + (working(c) ? `<div class="typing"><i></i><i></i><i></i><span>Agent is reading the reply</span></div>` : "") : `<p class="dim">The full email chain appears here.</p>`);
  if (fresh && (low || was !== open)) box.scrollTop = box.scrollHeight;
  drawTalks.was = open;

  const r = m && m.reading;
  put("#reading", r ? `<div class="draft ${k}" style="gap:22px"><div>${tag(r.label, " big")}<p style="margin-top:10px;font-size:16px">${esc(r.why || "No reason was given.")}</p></div>
    <div><div class="dim" style="margin-bottom:6px">Exact words that decided it</div><p style="font-size:19px;line-height:1.5;font-weight:500;overflow-wrap:anywhere"><mark>${esc(r.words)}</mark></p></div>
    <div style="margin-top:auto;padding-top:14px;border-top:1px solid #e8e8e5"><div class="dim" style="margin-bottom:6px">Other labels</div><div style="display:flex;flex-wrap:wrap;gap:6px 16px;color:#62625f">${Object.keys(TAG).filter((l) => l !== r.label).map((l) => tag(l)).join("")}</div></div></div>`
    : `<p class="dim">No reply yet. The reading appears here when one arrives.</p>`);
}
function pick(id, jump) {
  if (id !== open) { turn += 1; closePoint(); }
  open = id; chosen = true; drawTalks(); if (jump) go(3, "talks");
}
$("#talk-list").addEventListener("click", (e) => { const b = e.target.closest("[data-id]"); if (b) pick(+b.dataset.id); });
$("#rev-note").addEventListener("click", (e) => { const b = e.target.closest("[data-talk]"); if (b) pick(+b.dataset.talk, true); });

function drawLog() {
  const top = S.log[0]?.at || "", was = newest; newest = top;
  put("#log", S.log.map((l) => `<li class="${was !== null && !l.practice && l.at > was ? "new" : ""}"><span style="color:#62625f">${time(l.at)}</span><span>${l.practice ? `<span class="dim">Practice: </span>` : ""}${esc(l.text).replace(/^Deliberately did not reply/, `<strong style="font-weight:600">$&</strong>`)}</span></li>`).join("") || `<li style="display:block"><span class="dim">Nothing yet.</span></li>`);
}
function drawMeetings() {
  const person = (id) => (S.conversations.find((c) => c.id === id) || {}).person || "";
  put("#meets", S.meetings.length ? `<table class="t"><thead><tr><th scope="col" style="width:41%">Company</th><th scope="col" style="width:37%">Time (IST)</th><th scope="col" style="width:22%">Invite</th></tr></thead><tbody>${S.meetings.map((m) =>
    `<tr><th scope="row"><span style="display:block;font-weight:600">${esc(m.name)}</span><span style="color:#62625f">${m.practice ? "Practice · " : ""}${esc(person(m.id))}</span></th><td>${m.time ? esc(m.time.replace(/ IST$/, "")) : m.offered.length ? "Times offered" : esc(cap(m.note || m.status || "").replace(/_/g, " "))}</td><td>${m.time ? `<span class="tag yes">Sent</span>` : `<span class="tag wait">Not yet</span>`}</td></tr>`).join("")}</tbody></table>` : `<p class="dim">None booked yet.</p>`);
}

/* ---- how far a second model's reading is from the agent's ---- */
function drawScore() {
  const P = S.readings.filter((r) => r.score != null), n = P.length, late = S.readings.length - n, x = (i) => n === 1 ? 50 : 4 + i * 92 / (n - 1);
  if (point > n) point = 0;
  $("#score-n").textContent = many(n, "reply", "replies");
  put("#avg", `<span style="font-size:40px;line-height:1;font-weight:500;letter-spacing:-.03em">${n ? (P.reduce((a, r) => a + r.score, 0) / n).toFixed(2) : "–"}</span><span class="dim">average, 0 = same, 1 = opposite</span>`);
  put("#plot", `<span class="dim" style="position:absolute;left:-28px;top:-10px;font-size:13px">1.0</span><span class="dim" style="position:absolute;left:-28px;bottom:-9px;font-size:13px">0</span>
    <div style="position:absolute;left:0;right:0;top:50%;border-top:1px dashed #ef493c"></div><span class="dim" style="position:absolute;right:0;top:50%;margin-top:-23px;font-size:13px">Review line 0.5</span>
    <svg class="curve" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><polyline points="${P.map((r, i) => `${x(i)},${100 - r.score * 100}`).join(" ")}" fill="none" stroke="#171717" stroke-width="1.75" stroke-linejoin="round" vector-effect="non-scaling-stroke"></polyline></svg>
    ${P.map((r, i) => `<button type="button" class="pt${r.score > REVIEW ? " over" : ""}" data-key="p${i + 1}" data-point="${i + 1}" style="left:${x(i)}%;top:${100 - r.score * 100}%" aria-label="Reply ${i + 1}, ${esc(r.company)}, score ${r.score.toFixed(2)}${r.score > REVIEW ? ", above the review line" : ""}. Compare readings"><i></i><b>${r.score.toFixed(2)}</b></button>`).join("")}`);
  document.querySelectorAll("#plot .pt").forEach((b) => { const on = +b.dataset.point === point; b.classList.toggle("on", on); b.setAttribute("aria-expanded", on); });
  const every = Math.ceil(n / 12) || 1;
  put("#ticks", P.map((_, i) => i % every ? "" : `<span class="dim" style="left:${x(i)}%;position:absolute;transform:translateX(-50%);font-size:13px">${i + 1}</span>`).join(""));
  const over = P.map((r, i) => r.score > REVIEW ? i + 1 : 0).filter(Boolean);
  $("#score-note").textContent = `How far a second model's reading of each reply differs from the agent's label. ${late ? `${many(late, "reply", "replies")} not read by it yet. ` : ""}${!n ? "Points appear as replies arrive." : !over.length ? "No replies to review." : over.length === 1 ? `Reply ${over[0]} is the one to review.` : `Replies ${over.join(", ").replace(/, (\d+)$/, " and $1")} are the ones to review.`}`;
  const r = P[point - 1];
  put("#card", r ? `<div class="card" tabindex="-1" role="dialog" aria-label="Compare the two readings" style="${r.score > REVIEW ? `top:calc(${100 - r.score * 100}% + 20px)` : `bottom:calc(${r.score * 100}% + 20px)`};left:min(calc(100% - 294px),max(-30px,calc(${x(point - 1)}% - 150px)))">
    <div class="pair"><strong style="font-weight:600">Reply ${point}, ${esc(r.company)}${r.practice ? " (practice)" : ""}</strong><button type="button" class="x" data-close aria-label="Close comparison"><svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 3l10 10M13 3L3 13" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"></path></svg></button></div>
    <p style="overflow-wrap:anywhere">"${esc(r.text.length > 220 ? r.text.slice(0, 220).trimEnd() + "…" : r.text)}"</p><div class="pair"><span>Agent</span>${tag(r.agent)}</div><div class="pair"><span>Second model</span>${tag(r.second)}</div><div class="pair"><span>Score</span><strong style="font-weight:600">${r.score.toFixed(2)}</strong></div>
    <p class="dim">${esc(r.why || (r.agent === r.second ? "Same label from both" : "Different labels, worth a human check"))}</p><div><button type="button" class="src" data-talk="${r.id}">View conversation</button></div></div>` : "");
}
function closePoint(back) {
  const was = point; point = 0; if (!was || !S) return;
  drawScore(); if (back) { const b = $(`#plot [data-point="${was}"]`); if (b) b.focus({ preventScroll: true }); }
}
$("#plot").addEventListener("click", (e) => { const b = e.target.closest("[data-point]"); if (!b) return; if (point === +b.dataset.point) return closePoint(true); point = +b.dataset.point; drawScore(); $("#card .card").focus({ preventScroll: true }); });
$("#card").addEventListener("click", (e) => { const t = e.target.closest("[data-talk]"); if (t) { const id = +t.dataset.talk; closePoint(); pick(id, true); } else if (e.target.closest("[data-close]")) closePoint(true); });
$("#card").addEventListener("keydown", (e) => { if (e.key === "Escape") closePoint(true); });

/* ---- the two refresh buttons ---- */
let scanning = false, scanSays = "";
function drawScan() {
  const s = S.scan; if (!s) return;
  $("#scan").classList.toggle("on", s.running); $("#scan").disabled = s.running;
  const d = s.done, line = scanSays ? scanSays : s.running ? s.step : s.error || (d ? `Last search: ${many(d.stories, "funding story", "funding stories")} read, ${many(d.checked, "new company", "new companies")} checked, ${d.fit.length ? `${d.fit.join(", ")} added` : "none passed the bar"}.` : "");
  $("#scan-line").hidden = !line; if ($("#scan-line").textContent !== line) $("#scan-line").textContent = line;
  scanning = s.running;
}
$("#scan").addEventListener("click", () => asOperator(async () => {
  if (scanning) return;
  scanSays = "Starting the search"; drawScan();
  try { await api("/api/scan", {}); scanSays = ""; }
  catch (x) { scanSays = `The search did not start: ${x.message}`; }            // stays until the next click
  await load(true); drawScan();
}));
$("#check").addEventListener("click", () => asOperator(async () => {
  const b = $("#check"); if (b.disabled) return;
  b.disabled = true; b.classList.add("on");
  try { const r = await api("/api/replies/check", {}); await load(true); notice(r.new ? `${many(r.new, "new email")} read.` : "Checked just now. No new email."); }
  catch (x) { notice(x.message, true); }
  finally { b.disabled = false; b.classList.remove("on"); }
}));

function rubricOf(c) {
  if (!c.rubric || !c.rubric.length) return "";
  return `<div><div class="dim">Rubric score</div><p style="margin:2px 0 0"><span style="font-size:40px;line-height:1.1;font-weight:500;letter-spacing:-.03em">${c.score}</span> <span class="dim">of 100. ${c.score >= c.bar ? `Qualifies: the bar is ${c.bar}.` : `Under the ${c.bar} bar, so a person reviewed and passed it.`}</span></p>
    <div class="score">${c.rubric.map((r) => `<div><div class="pair"><span style="font-weight:600">${esc(r.label)}</span><span>${r.points} / ${r.max}</span></div><div class="gauge"><i style="width:${r.points / r.max * 100}%"></i></div><div class="dim" style="margin-top:4px">${r.why.length ? r.why.map(([w, p]) => `${esc(cap(w))} +${p}`).join(", ").replace(/\bhipaa\b/g, "HIPAA").replace(/\bhr\b/g, "HR") : r.known ? "Looked, nothing found" : "Not known, so no points"}</div></div>`).join("")}</div></div>`;
}

/* ---- one company, from the side ---- */
function drawSide() {
  const c = S.fit.find((x) => x.id === side); if (!c) return $("#side").close();
  const d = S.drafts.find((x) => x.company_id === side), talk = S.conversations.some((x) => x.id === side);
  put("#side-in", `<div class="pair" style="align-items:flex-start"><div><h2 id="sdh" style="margin:0;font-size:28px;line-height:1.15;font-weight:600">${esc(c.name)}</h2><p class="dim" style="margin:6px 0 0">${d ? "Draft waiting for approval" : talk ? "First email sent" : "No draft yet"}</p></div><button type="button" class="x" data-key="x" data-close style="margin-top:-6px" aria-label="Close company details"><svg width="18" height="18" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 3l10 10M13 3L3 13" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"></path></svg></button></div>
    <div><div class="dim">Why it fits</div><p style="margin:4px 0 0;font-size:18px;line-height:1.45">${esc(why(c))}</p></div>
    ${rubricOf(c)}
    <div><div class="dim" style="margin-bottom:8px">Sources</div><div class="list">${sources(c).map((s, i) => `<div class="source${i === sideSource ? " hit" : ""}"><strong style="display:block;font-weight:600">${cap(s.name)}</strong>${s.says ? `<span style="display:block;overflow-wrap:anywhere">"${esc(s.says)}"</span>` : ""}<a class="dim" style="display:block;overflow-wrap:anywhere" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.url.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, ""))}</a></div>`).join("")}</div></div>
    <div><div class="dim">Contact</div><p style="margin:4px 0 0"><strong style="font-weight:600">${esc(c.person || "Not found yet")}</strong>${c.title ? `, ${role(c.title)}` : ""}</p>${c.email ? `<p style="margin:2px 0 0;overflow-wrap:anywhere">${mailbox(c.email)}</p><p class="dim" style="margin-top:4px">Demo only: this address is never emailed.</p>` : ""}</div>
    ${d || talk ? `<div><button type="button" class="btn main" data-key="act" data-act="${d ? "draft" : "talk"}">${d ? "Review draft" : "View conversation"}</button></div>` : ""}`);
}
$("#fit").addEventListener("click", async (e) => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.id === "more") { try { await api("/api/runs", {}); notice("Looking for more companies. They appear here as they are checked."); } catch (x) { notice(x.message, true); } return; }
  side = +b.dataset.side; sideSource = b.dataset.source === undefined ? -1 : +b.dataset.source; drawSide(); $("#side").showModal();
});
$("#side").addEventListener("click", (e) => {
  if (e.target === e.currentTarget || e.target.closest("[data-close]")) return $("#side").close();
  const b = e.target.closest("[data-act]"); if (!b) return;
  $("#side").close();
  if (b.dataset.act === "talk") return pick(side, true);
  const d = S.drafts.find((x) => x.company_id === side); if (d && !sending) { front = d.id; $("#rev-ok").checked = false; drawReview(); }
  go(2, "two");
});

/* ---- the three tabs ---- */
function setStage(n) {
  stage = n; $("#slide").style.transform = `translateX(${(n - 1) * 100}%)`;
  document.querySelectorAll(".tab").forEach((b) => { const on = +b.dataset.stage === n; b.classList.toggle("on", on); b.setAttribute("aria-current", on); });
}
function go(n, id) {
  const box = $("#" + id); locked = true; clearTimeout(go.lock); setStage(n);
  document.querySelectorAll(".lit").forEach((x) => x.classList.remove("lit")); box.classList.add("lit"); clearTimeout(go.lit); go.lit = setTimeout(() => box.classList.remove("lit"), 1600);
  box.scrollIntoView({ behavior: calm.matches ? "auto" : "smooth", block: "start" }); go.lock = setTimeout(() => (locked = false), 1000);
}
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => go(+b.dataset.stage, b.dataset.to)));
document.addEventListener("scroll", () => {
  if (locked) return;
  const low = $("#live").getBoundingClientRect().top < innerHeight * .45;
  if (low !== (stage === 3)) setStage(low ? 3 : 1);
}, { passive: true });

/* ---- the operator ---- */
let after = null;
function asOperator(fn) {
  if (!S) return;
  if (S.operator !== false) return fn();
  after = fn; $("#pin-value").value = ""; $("#pin-error").hidden = true; $("#pin").showModal();
}
$("#pin form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/unlock", { pin: $("#pin-value").value });
    $("#pin").close(); await load(true); const fn = after; after = null; if (fn) fn();
  } catch (x) { $("#pin-error").textContent = x.message; $("#pin-error").hidden = false; }
  $("#pin-value").value = "";
});
$("#pin-cancel").addEventListener("click", () => { after = null; $("#pin").close(); });
$("#unlock").addEventListener("click", () => asOperator(() => notice("Unlocked. You can send, edit and pause.")));
$("#pause").addEventListener("click", async () => { try { await api("/api/pause", { on: !S.paused }); await load(true); } catch (x) { notice(x.message, true); } });

let asked = 0, shown = 0;
async function load(now) {
  if (load.busy && !now) return;
  const n = ++asked; load.busy = true;
  try { const d = await api("/api/live"); if (n > shown) { shown = n; S = d; draw(); } }      // an older answer never replaces a newer one
  catch (e) { const p = $("#pulse"); p.lastElementChild.textContent = "Not connected, trying again"; p.classList.add("off"); if (!e.status && !(e instanceof TypeError)) console.error(e); }
  finally { if (n === asked) load.busy = false; }
}
load(); setInterval(load, 2000);
