"use strict";
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const safe = (u) => /^https?:\/\//.test(u || "");
const clock = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit" });
const time = (t) => t ? clock.format(new Date(t)) : "";
const TONE = { Interested: "interested", "Needs more info": "more", Hesitant: "hesitant", "Trying to steer the agent": "steer" };
const LABELS = ["Interested", "Needs more info", "Hesitant", "Not interested"];
const tag = (l) => `<span class="tag ${TONE[l] || ""}">${esc(l)}</span>`;
const drawn = {};
function put(id, html) {                       // only what changed is redrawn, so nothing jumps or loses its place
  if (drawn[id] === html) return false;
  drawn[id] = html; $(id).innerHTML = html; return true;
}
async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(d.detail || `HTTP ${r.status}`), { status: r.status });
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
  if (/trust|security|compliance/.test(x)) return "security page";
  if (/pricing/.test(x)) return "pricing page";
  if (/blog|news|press/.test(x)) return "blog post";
  if (/about|company|team/.test(x)) return "about page";
  return "website";
}

let S = null, open = null, chosen = false, picked = null, editing = false, sending = false;

function draw() {
  const k = S.counters, live = S.dataset === "real";
  put("#who", [S.sender && esc(S.sender), S.from && `sending as <b>${esc(S.from)}</b>`, S.to && `all emails go to ${esc(S.to)}`, !live && "practice with invented companies"].filter(Boolean).join(" · "));
  const err = S.auto && S.check.error, p = $("#pulse");
  p.classList.toggle("off", !!err || !S.auto || S.paused);
  p.lastElementChild.textContent = S.paused ? "Paused" : err ? `Gmail check failed: ${err}` : S.auto ? "Live - updates without refresh" : "Automatic replies are off";
  $("#paused").hidden = !S.paused;
  $("#fit-min").textContent = S.wanted;
  $("#full").hidden = S.operator === false;
  $("#pause").hidden = !S.operator;
  $("#pause").textContent = S.paused ? "Resume" : "Pause everything";
  $("#unlock").hidden = !S.pin || S.operator;

  put("#fit", S.fit.length ? `<table><thead><tr><th>Company</th><th>Why it fits (with sources)</th><th>Contact</th><th>Designation</th><th>Email ID</th></tr></thead><tbody>${S.fit.map((c) => {
    const seen = new Set(), links = [c.news, ...c.links.map((l) => l.source_url)].filter((u) => safe(u) && !seen.has(sourceName(u, c.news)) && seen.add(sourceName(u, c.news))).slice(0, 3);
    return `<tr><td>${esc(c.name)}</td><td>${esc(c.why.slice(0, 3).map((w) => (w[0].toUpperCase() + w.slice(1)).replace(/\.$/, "")).join(". "))}. ${links.map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${sourceName(u, c.news)}</a>`).join(", ")}</td>
      <td>${esc(c.person || "Not found yet")}</td><td>${esc(c.title || "")}</td><td class="address">${c.email ? `${esc(c.email).replace("@", "@<wbr>")} <span class="badge">Demo only</span>` : ""}</td></tr>`;
  }).join("")}</tbody></table>` : `<p class="empty">No company fits yet.</p>`);
  if (S.fit.length < S.wanted && live && S.operator !== false) $("#fit").querySelector("#more") || $("#fit").insertAdjacentHTML("beforeend", `<p class="acts"><button type="button" id="more">Look for more companies</button></p>`);

  drawReview();
  const secs = k.seconds == null ? "–" : k.seconds < 100 ? `${Math.round(k.seconds)} s` : `${Math.round(k.seconds / 60)} min`;
  put("#counters", [["Emails sent", k.sent], ["Replies received", k.replies], ["Meetings booked", k.meetings], ["Average agent reply time", secs]].map(([a, b]) => `<div><dt>${a}</dt><dd>${esc(b)}</dd></div>`).join(""));

  if (!chosen || !S.conversations.some((c) => c.id === open)) open = S.conversations[0]?.id ?? null;
  put("#chat-list", S.conversations.map((c) => `<button type="button" class="talker" data-id="${c.id}" aria-current="${c.id === open}"><span><b>${esc(c.name)}</b><small>${esc(c.person || "")} · ${c.messages.length} email${c.messages.length === 1 ? "" : "s"}${c.waiting ? " · waits for you" : ""}</small></span>${tag(c.label)}</button>`).join("") || `<p class="empty">The first one starts when an email is sent.</p>`);
  const c = S.conversations.find((x) => x.id === open);
  $("#chat-title").textContent = c ? `Full email chain - ${c.name}` : "Full email chain";
  if (put("#chat", c ? c.messages.map((m) => `<article class="msg ${m.who}"><header><span>${m.who === "them" ? "Prospect to agent" : `Agent to prospect${m.auto ? "" : ", approved by a person"}`}${m.seconds != null ? ` · answered in ${Math.round(m.seconds)} s` : ""}</span><span>${time(m.at)}</span></header>${esc(m.text.trim())}</article>`).join("") : `<p class="empty">Pick a conversation.</p>`)) requestAnimationFrame(() => { $("#chat").scrollTop = $("#chat").scrollHeight; });
  drawReading(c);

  put("#log", S.log.map((l) => `<li><time>${time(l.at)}</time><span>${esc(l.text).replace(/^Deliberately did not reply/, "<b>$&</b>")}</span></li>`).join("") || `<li><span></span><span class="empty">Nothing yet.</span></li>`);
  put("#meets", S.meetings.length ? `<table><thead><tr><th>Company</th><th>Time (IST)</th><th>Invite</th></tr></thead><tbody>${S.meetings.map((m) => `<tr><td>${esc(m.name)}</td><td>${m.time ? esc(m.time.replace(/ IST$/, "")) : m.offered.length ? "Times offered" : esc(m.note || m.status)}</td><td>${m.time ? `<span class="tag interested">Sent</span>` : `<span class="tag">Not yet</span>`}</td></tr>`).join("")}</tbody></table>` : `<p class="empty">None booked yet.</p>`);
  drawScore();
}

function drawReading(c) {
  const m = c && [...c.messages].reverse().find((x) => x.who === "them");
  if (!m) { put("#reading", `<p class="empty">No reply yet in this conversation.</p>`); return; }
  const r = m.reading;
  put("#reading", `<p class="k">Label</p><p class="v">${tag(r.label)}</p><p class="k">Other labels</p><p class="others">${LABELS.filter((l) => l !== r.label).map(tag).join("")}</p>
    <p class="k">Reason</p><p class="v">${esc(r.why || "No reason was given")}</p><p class="k">Exact words that decided it</p><blockquote>"${esc(r.words)}"</blockquote>
    <p class="k">Second reader</p><p class="v">${m.second ? `${esc(m.second.label)}, disagreement ${m.second.score.toFixed(2)}` : "Not read yet"}</p>`);
}

/* ---- review and send ---- */
function drawReview() {
  const D = S.drafts;
  $("#rev").hidden = !D.length; $("#rev-empty").hidden = !!D.length;
  if (!D.length) { picked = null; if (editing) setEditing(false); return; }
  if (!D.some((d) => d.id === picked)) { picked = D[0].id; if (editing) setEditing(false); }
  $("#rev-pager").hidden = D.length < 2;
  $("#rev-n").textContent = `${D.findIndex((d) => d.id === picked) + 1} of ${D.length}`;
  $("#rev-to").textContent = S.to || "No inbox is set";
  $("#rev-send").disabled = sending || S.paused;
  if (editing) return;                         // never overwrite what is being typed
  const d = D.find((x) => x.id === picked);
  const named = d.subject.toLowerCase().includes(d.name.toLowerCase());
  put("#rev-subject-text", `${named ? "" : `<b>${esc(d.name)}</b> - `}${esc(d.subject)}`);
  put("#rev-text", esc(d.body));
  $("#rev-subject").value = d.subject; $("#rev-body").value = d.body;
  $("#rev-held").hidden = $("#rev-okline").hidden = !d.held_reason;
  $("#rev-held").textContent = d.held_reason || "";
}
function setEditing(on) {
  editing = on;
  for (const id of ["#rev-subject", "#rev-body", "#rev-whyline"]) $(id).hidden = !on;
  $("#rev-subject-text").hidden = $("#rev-text").hidden = on;
  $("#rev-edit").textContent = on ? "Undo edits" : "Edit";
  if (on) $("#rev-body").focus(); else { $("#rev-why").value = ""; if (S) drawReview(); }
}
function step(by) {
  const D = S.drafts, i = D.findIndex((d) => d.id === picked);
  picked = D[(i + by + D.length) % D.length].id; $("#rev-ok").checked = false; setEditing(false);
}
$("#rev-prev").addEventListener("click", () => step(-1));
$("#rev-next").addEventListener("click", () => step(1));
$("#rev").addEventListener("submit", (e) => e.preventDefault());
$("#rev-edit").addEventListener("click", () => asOperator(() => setEditing(!editing)));
$("#rev-send").addEventListener("click", () => asOperator(async () => {
  const id = picked, now = S.drafts.find((d) => d.id === id), text = { subject: $("#rev-subject").value, body: $("#rev-body").value, why: $("#rev-why").value || null };
  if (!now || sending) return;
  sending = true; $("#rev-send").disabled = true; $("#rev-send").textContent = "Sending…";
  try {
    if (now.status !== "approved" || now.subject !== text.subject || now.body !== text.body) await api(`/api/drafts/${id}/approve`, text);
    await api(`/api/drafts/${id}/send`, { override_facts: $("#rev-ok").checked });
    notice(`Sent the email for ${now.name}.`); $("#rev-ok").checked = false; setEditing(false);
  } catch (x) { notice(x.message, true); }     // what you typed stays, so nothing is lost
  finally { sending = false; $("#rev-send").textContent = "Approve and send"; $("#rev-send").disabled = false; load(); }
}));

/* ---- the operator ---- */
let after = null;
function asOperator(fn) {
  if (S && S.operator !== false) return fn();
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
$("#pause").addEventListener("click", async () => {
  try { await api("/api/pause", { on: !S.paused }); await load(true); } catch (x) { notice(x.message, true); }
});
$("#chat-list").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) { open = +b.dataset.id; chosen = true; draw(); } });
$("#fit").addEventListener("click", async (e) => {
  if (e.target.id !== "more") return;
  try { await api("/api/runs", {}); notice("Looking for more companies. They appear here as they are checked."); } catch (x) { notice(x.message, true); }
});

/* ---- 8: how far another model's reading is from the agent's ---- */
function drawScore() {
  const all = S.readings || [], P = all.map((r, i) => ({ ...r, n: i + 1 })).filter((r) => r.score != null), wait = all.length - P.length;
  const W = 420, H = 210, L = 34, R = 14, T = 14, B = 42, y = (v) => T + (1 - v) * (H - T - B), x = (i) => P.length < 2 ? (L + W - R) / 2 : L + 14 + i * (W - L - R - 28) / (P.length - 1);
  const avg = P.length ? (P.reduce((a, r) => a + r.score, 0) / P.length).toFixed(2) : "–", high = P.filter((r) => r.score > .5);
  const every = Math.ceil(P.length / 12);
  put("#score", `<p><span class="big">${avg}</span> average across ${P.length} repl${P.length === 1 ? "y" : "ies"}${wait ? `, ${wait} not read yet` : ""}</p>
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Disagreement for each reply, average ${avg}">
    <line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" stroke="#a89b82"/><line x1="${L}" x2="${L}" y1="${T}" y2="${y(0)}" stroke="#a89b82"/>
    <line x1="${L}" x2="${W - R}" y1="${y(.5)}" y2="${y(.5)}" stroke="#b0873b" stroke-dasharray="4 4"/><text x="${W - R}" y="${y(.5) - 6}" text-anchor="end">Review line 0.5</text>
    <text x="${L - 6}" y="${y(1) + 4}" text-anchor="end">1.0</text><text x="${L - 6}" y="${y(0) + 4}" text-anchor="end">0</text>
    <polyline fill="none" stroke="#15130f" stroke-width="2" points="${P.map((r, i) => `${x(i)},${y(r.score)}`).join(" ")}"/>
    ${P.map((r, i) => `<g><title>Reply ${r.n}, ${esc(r.company)}. Agent: ${esc(r.agent)}. Second reader: ${esc(r.second)}. ${esc(r.why)}</title><circle cx="${x(i)}" cy="${y(r.score)}" r="${r.score > .5 ? 6.5 : 5}" fill="${r.score > .5 ? "#b0873b" : "#15130f"}"/>${i % every ? "" : `<text x="${x(i)}" y="${y(0) + 17}" text-anchor="middle">${r.n}</text>`}</g>`).join("")}
    <text x="${(L + W) / 2}" y="${H - 5}" text-anchor="middle">Reply number</text></svg>
    <p class="note">How far an independent second model's reading of each reply differs from the agent's label. 0 = same, 1 = opposite.${high.length ? ` Repl${high.length > 1 ? "ies" : "y"} ${high.map((r) => r.n).join(", ")} to review.` : ""}</p>
    ${S.scores.length ? `<p class="note">Your own edits before sending: ${Math.round(S.scores.reduce((a, s) => a + s.score, 0) / S.scores.length)} out of 100 on average, over ${S.scores.length} reviewed email${S.scores.length === 1 ? "" : "s"}.</p>` : ""}`);
}

let busy = false;
async function load(now) {
  if (busy && !now) return;
  busy = true;
  try { S = await api("/api/live"); draw(); }
  catch (e) { const p = $("#pulse"); p.lastElementChild.textContent = "Not connected, trying again"; p.classList.add("off"); }
  finally { busy = false; }
}
load(); setInterval(load, 2000);
