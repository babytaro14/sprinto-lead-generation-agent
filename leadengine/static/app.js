"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const host = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u || ""; } };
const link = (u, text) => u ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(text || host(u))}</a>` : "";
const LABELS = {
  compliance_hiring: "Hiring for compliance", jd_compliance: "Job posts mention compliance work", compliance_gap: "Compliance gap",
  compliance: "Compliance status", security_hiring: "Hiring security staff", enterprise_focus: "Sells to enterprise",
  enterprise_sales_hiring: "Hiring enterprise sales", regulated_data: "Handles regulated data", funding_stage: "Funding stage",
  b2b_software: "B2B software", company_size: "Company size", cloud_stack: "Cloud-native stack", open_roles: "Open roles",
  cloud_delivery: "Hosted SaaS or API product", questionnaire: "Customer security questionnaires",
  enterprise_pressure: "Enterprise buyer pressure", compliance_intent: "Active compliance intent", growth_momentum: "Growth momentum",
  certification_gap: "Certification gap", security_sensitive: "Security-sensitive buyers", cloud_native: "Cloud-native stack",
};
const KIND = { outreach: "First email", follow_up_1: "Follow-up 1", follow_up_2: "Follow-up 2", case_study: "Reply to a no", answer: "Answer" };

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
  return data;
}
function notice(msg, bad = false) {
  const n = $("#notice");
  n.textContent = msg; n.classList.toggle("bad", bad); n.hidden = !msg;
  clearTimeout(notice.t);
  if (msg) notice.t = setTimeout(() => (n.hidden = true), bad ? 9000 : 4500);
}
async function busy(btn, fn) {
  btn.disabled = true;
  try { return await fn(); } catch (e) { notice(e.message, true); } finally { btn.disabled = false; }
}

/* ---------------- status bar ---------------- */
let status = {};
async function loadStatus() {
  status = await api("/api/status");
  const s = status, parts = [];
  parts.push(s.dataset === "real" ? "Live data" : s.dataset === "demo" ? "Offline sandbox (fake data)" : "Rehearsal: fictional companies");
  parts.push(s.provider_real ? `Gmail${s.mailbox ? " " + s.mailbox : ""}, delivers only to ${s.redirect_to || "(REDIRECT_TO not set)"}` : "Dry run: nothing is emailed");
  const off = ["llm", "tavily", "serper", "hunter"].filter((k) => !s[k]);
  if (off.length) parts.push("off: " + off.join(", "));
  if (s.hunter_account && s.hunter_account.searches_available != null)
    parts.push(`Hunter ${s.hunter_account.searches_available - (s.hunter_account.searches_used || 0)} searches left`);
  $("#state-line").textContent = (s.running ? "Run in progress… · " : "") + parts.join(" · ");
  $("#run-now").disabled = s.running || s.dataset === "dummy";
  $("#run-now").textContent = s.running ? "Running…" : "Run now";
  $("#n-review").textContent = s.pending_drafts || "";
  $("#n-replies").textContent = s.unclear_replies || "";
}
$("#run-now").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  await api("/api/runs", { method: "POST" });
  notice("Run started. Results appear on Leads and Review as companies finish.");
  await loadStatus();
}));

/* ---------------- router ---------------- */
const views = { review: loadReview, leads: loadLeads, replies: loadReplies, meetings: loadMeetings, learning: loadLearning, runs: loadRuns, rubric: loadRubric };
function route() {
  const v = (location.hash.slice(1).split("/")[0]) || "review";
  $$(".view").forEach((el) => (el.hidden = el.id !== `view-${v}`));
  $$(".menu a").forEach((a) => a.dataset.view === v ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  (views[v] || loadReview)().catch((e) => notice(e.message, true));
}
addEventListener("hashchange", route);

/* ---------------- review ---------------- */
let queue = [], current = null;
async function loadReview(id) {
  queue = await api("/api/drafts");
  const want = id || Number(location.hash.split("/")[1]) || (current && queue.some((q) => q.id === current.id) ? current.id : queue[0]?.id);
  $("#review-empty").hidden = queue.length > 0;
  $("#review-item").hidden = queue.length === 0;
  if (!queue.length) return;
  await openDraft(want && queue.some((q) => q.id === want) ? want : queue[0].id);
}
function renderQueue() {
  const i = queue.findIndex((q) => q.id === current.id);
  $("#r-pos").textContent = `${i + 1} of ${queue.length} waiting`;
  $("#r-queue").innerHTML = queue.map((q) => `<li><a href="#review/${q.id}" data-id="${q.id}" aria-current="${q.id === current.id}">
    <span>${esc(q.name)}</span><small>${esc(KIND[q.kind])} · ${esc(q.contact_name || q.contact_title || "")} · ${q.status === "approved" ? "approved, not sent" : q.held_reason ? "held" : q.status}</small></a></li>`).join("");
}
$("#r-queue").addEventListener("click", (e) => {
  const a = e.target.closest("a[data-id]"); if (!a) return;
  e.preventDefault(); openDraft(Number(a.dataset.id));
});
async function openDraft(id) {
  current = await api(`/api/drafts/${id}`);
  history.replaceState(null, "", `#review/${id}`);
  renderDraft();
  renderQueue();
}
function renderDraft() {
  const d = current, c = d.company, k = d.contact || {};
  $("#r-title").textContent = `${c.name || c.website}: ${KIND[d.kind].toLowerCase()} to ${k.name || k.title || k.email}`;
  $("#r-who").innerHTML = `${esc(k.name || "")}${k.name ? ", " : ""}${esc(k.title || "")} · ${esc(k.email)} <span class="quiet">(${esc(k.email_status || "unverified")}, from ${esc(k.email_source || "?")})</span>`;
  $("#r-subject").value = d.subject;
  $("#r-body").value = d.body;
  meter();
  const held = $("#r-held");
  held.hidden = !d.held_reason;
  held.textContent = d.held_reason ? (d.kind === "answer" ? "Needs you. " : "Held. The claim check found: ") + d.held_reason : "";
  $("#r-messages").hidden = !d.messages.length;
  $("#r-messages").innerHTML = `<h2>What they wrote</h2>` + d.messages.map((m) => `<blockquote>${esc(m.slice(0, 1500))}</blockquote>`).join("");
  $("#r-claims").innerHTML = d.claims.length ? d.claims.map((cl) => `<li class="${cl.ok ? "" : "fail"}">
      <span>${esc(cl.text)}</span>
      ${cl.quote ? `<blockquote>“${esc(cl.quote)}”</blockquote>` : ""}
      <span class="src">${cl.ok ? "" : `<b>${esc(cl.problem || "not backed")}</b> · `}${esc(cl.label || cl.evidence_id)}${cl.url ? " · " + link(cl.url) : ""}</span></li>`).join("")
    : d.kind === "answer" ? `<li><span>It states no facts about Sprinto or ${esc(c.name || c.website)}.</span></li>` : `<li class="fail"><span>No claims were cited.</span></li>`;
  $("#r-why").innerHTML = `<b class="tier-${esc(c.tier)}">${c.score}/100, ${esc(c.tier)}</b>${c.reasons.length ? ": " + esc(c.reasons.join(", ")) : ""}${c.funding_stage ? ` · ${esc(c.funding_stage)}` : ""}`;
  $("#r-summary").textContent = c.summary || "";
  const ex = d.examples.length ? "Styled after emails to " + d.examples.slice(0, 3).map((e) => `${e.company} (${e.why})`).join("; ") + "." : "No past emails to learn from yet.";
  const rules = d.rules.length ? " Rules used: " + d.rules.map((r) => r.rule).join(" ") : "";
  $("#r-learned").textContent = ex + rules + (d.retrieval_scope ? ` Past emails it could learn from: ${d.retrieval_scope}.` : "");
  $("#r-why-input").value = d.review_why || "";
  $("#reject-box").hidden = true;
  const approved = d.status === "approved";
  $("#a-approve").textContent = approved ? "Approved" : "Approve this text";
  $("#a-approve").disabled = approved;
  renderGate();
}
function renderGate() {
  const g = current.gate, approved = current.status === "approved";
  $("#send-facts").innerHTML = `<dt>Written for</dt><dd>${esc(g.recipient)}</dd><dt>Delivered to</dt><dd>${esc(current.provider.real ? g.delivered_to : "nobody (dry run)")}</dd><dt>Sender</dt><dd>${esc(current.provider.name)}</dd>`;
  const checks = [...g.blocks.map((b) => `<li class="b">${esc(b)}</li>`), ...g.warnings.map((w) => `<li class="w">${esc(w)}</li>`)];
  $("#send-checks").innerHTML = checks.join("") || `<li class="ok">All checks pass.</li>`;
  const heldOnly = g.blocks.length && g.blocks.every((b) => b.startsWith("Draft is held") || b.startsWith("Draft is not approved"));
  $("#override-row").hidden = !(approved && current.held_reason);
  const override = $("#override-facts").checked;
  $("#a-send").disabled = !approved || (g.blocks.length > 0 && !(override && heldOnly && approved));
  $("#a-send").textContent = current.provider.real ? `Send to ${g.delivered_to}` : "Send (dry run)";
}
$("#override-facts").addEventListener("change", renderGate);
function meter() {
  const changed = $("#r-subject").value !== current.subject || $("#r-body").value !== current.body;
  const words = $("#r-body").value.trim().split(/\s+/).filter(Boolean).length;
  $("#r-meter").innerHTML = `${words} words · ${changed ? "<b>Unsaved changes</b>" : current.status === "approved" ? "Approved exactly as shown" : current.status === "edited" ? "Edited, not approved" : "AI draft, not approved"}`
    + ` · changed from the AI draft: ${Math.round(current.disagreement_now)}/100`;
  $("#why-field").hidden = !(changed || current.disagreement_now > 0);
}
["#r-subject", "#r-body"].forEach((s) => $(s).addEventListener("input", meter));
const payload = () => ({ subject: $("#r-subject").value, body: $("#r-body").value, hash: current.hash, why: $("#r-why-input").value });
$("#a-approve").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  current = await api(`/api/drafts/${current.id}/approve`, { method: "POST", body: payload() });
  const q = queue.find((x) => x.id === current.id); if (q) q.status = current.status;
  renderDraft(); renderQueue(); notice("Approved. Sending is the separate button below.");
  $("#a-send").focus();
}));
$("#a-save").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  current = await api(`/api/drafts/${current.id}/save`, { method: "POST", body: payload() });
  const q = queue.find((x) => x.id === current.id); if (q) q.status = current.status;
  renderDraft(); renderQueue(); notice("Saved. Approve it when it reads right.");
}));
const TAGS = { too_generic: "Too generic", too_long: "Too long", too_pushy: "Too pushy", wrong_angle: "Wrong angle", factual_error: "Factual error", wrong_person: "Wrong person" };
$("#reject-tags").innerHTML = Object.entries(TAGS).map(([k, v]) => `<label><input type="checkbox" value="${k}"> ${v}</label>`).join("");
$("#a-reject-open").addEventListener("click", () => { $("#reject-box").hidden = false; $("#reject-note").focus(); });
$("#a-reject-cancel").addEventListener("click", () => { $("#reject-box").hidden = true; $("#a-reject-open").focus(); });
$("#a-reject").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  const tags = $$("#reject-tags input:checked").map((i) => i.value);
  const res = await api(`/api/drafts/${current.id}/reject`, { method: "POST", body: { ...payload(), note: $("#reject-note").value, tags } });
  $$("#reject-tags input").forEach((i) => (i.checked = false)); $("#reject-note").value = "";
  notice(res.replacement ? "Rejected. Here is the new draft." : "Rejected. The redraft failed; try Draft again from Leads.", !res.replacement);
  await loadStatus(); await loadReview(res.replacement || undefined);
}));
$("#a-send").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  const real = current.provider.real;
  if (real && !confirm(`Send this email? It will be delivered to ${current.gate.delivered_to} (your inbox), written for ${current.gate.recipient}.`)) return;
  const res = await api(`/api/drafts/${current.id}/send`, { method: "POST", body: { override_facts: $("#override-facts").checked } });
  $("#override-facts").checked = false;
  notice(res.recovered ? "Gmail shows this email had already gone out. It is now recorded and was not sent again." : res.real ? `Sent to ${res.delivered_to}.` : `Recorded as sent (dry run, nothing was emailed).${current.kind === "outreach" ? " Follow-ups are now scheduled." : ""}`);
  current = null; await loadStatus(); await loadReview();
}));
addEventListener("keydown", (e) => {
  if (location.hash.slice(1).split("/")[0] !== "review" && location.hash) return;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName) || !current) return;
  const i = queue.findIndex((q) => q.id === current.id);
  if (e.key === "j" && i < queue.length - 1) openDraft(queue[i + 1].id);
  if (e.key === "k" && i > 0) openDraft(queue[i - 1].id);
});

/* ---------------- leads ---------------- */
let companies = [], filter = "fit", selected = null;
async function loadUnresolved() {
  const items = await api("/api/unresolved");
  $("#unresolved").hidden = !items.length;
  $("#unresolved-n").textContent = items.length ? `(${items.length})` : "";
  $("#unresolved-list").innerHTML = items.map((u) => `<li>
      <div><b>${esc(u.company_name || "Unnamed")}</b> <span class="quiet">${esc(u.stage || "")} · ${esc(u.skip_reason || "not resolved yet")}</span></div>
      <div class="quiet"><a href="${esc(u.link)}" target="_blank" rel="noopener noreferrer">${esc(u.title)}</a></div>
      <form class="unres-form" data-id="${u.id}">
        <label class="field">Company website<input name="website" placeholder="example.com" autocomplete="off" required></label>
        <button class="plain" type="submit">Add and research</button>
        <button class="plain" type="button" data-dismiss="${u.id}">Dismiss</button>
      </form></li>`).join("");
  $("#unresolved-list").querySelectorAll("form").forEach((f) => f.addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await fetch(`/api/unresolved/${f.dataset.id}/website`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ website: f.website.value }) });
    if (!r.ok) { alert((await r.json()).detail || "Could not add that website"); return; }
    loadLeads();
  }));
  $("#unresolved-list").querySelectorAll("[data-dismiss]").forEach((b) => b.addEventListener("click", async () => {
    await fetch(`/api/unresolved/${b.dataset.dismiss}/dismiss`, { method: "POST" });
    loadUnresolved();
  }));
}

async function loadLeads() {
  companies = await api("/api/companies");
  renderLeads();
  loadUnresolved();
  if (selected) openCompany(selected, false);
}
function renderLeads() {
  const rows = companies.filter((c) => filter === "all" ? true : filter === "fit" ? c.icp_fit && !["dropped"].includes(c.status)
    : filter === "review" ? c.flags.includes("needs_review") && !c.icp_fit : c.status === filter);
  $("#leads-empty").hidden = rows.length > 0;
  $("#leads-empty").textContent = companies.length ? "Nothing in this filter." : "No companies yet. Run now, or add websites above.";
  $("#leads-body").innerHTML = rows.map((c) => `<tr data-id="${c.id}" tabindex="0" aria-selected="${c.id === selected}">
    <td class="num">${c.rank ?? ""}</td>
    <td><b>${esc(c.name || c.website)}</b><br><small class="quiet">${esc(c.website)}${c.funding_stage ? " · " + esc(c.funding_stage) : ""}${c.funding_amount ? " " + esc(c.funding_amount) : ""}</small></td>
    <td class="num score"><b class="tier-${esc(c.tier)}">${c.score}</b><br><small class="quiet">${esc(c.tier)}</small></td>
    <td>${c.status === "dropped" ? "" : esc((c.reasons || []).join(", "))}</td>
    <td>${c.contact_email ? `${esc(c.contact_name || "")}<br><small class="quiet">${esc(c.contact_title || "")}</small>` : `<small class="quiet">${c.flags.includes("no_contact") ? "none found" : "not looked up"}</small>`}</td>
    <td>${esc(c.status)}${c.drop_reason ? `<br><small class="quiet">${esc(c.drop_reason)}</small>` : ""}${c.flags ? `<br><small class="quiet">${esc(c.flags.replaceAll(",", ", "))}</small>` : ""}</td></tr>`).join("");
}
$$(".filters .chip").forEach((b) => b.addEventListener("click", () => {
  filter = b.dataset.filter; $$(".filters .chip").forEach((x) => x.classList.toggle("on", x === b)); renderLeads();
}));
$("#leads-body").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-id]"); if (tr) openCompany(Number(tr.dataset.id)); });
$("#leads-body").addEventListener("keydown", (e) => { const tr = e.target.closest("tr[data-id]"); if (tr && e.key === "Enter") openCompany(Number(tr.dataset.id)); });
async function openCompany(id, focus = true) {
  selected = id;
  $$("#leads-body tr").forEach((tr) => tr.setAttribute("aria-selected", Number(tr.dataset.id) === id));
  const c = await api(`/api/companies/${id}`);
  const byDim = {};
  c.evidence.forEach((e) => (byDim[e.dim] = byDim[e.dim] || []).push(e));
  const quote = (e) => `<blockquote>${esc(e.answer)}${e.quote ? `: “${esc(e.quote.slice(0, 220))}”` : ""}</blockquote><span class="src">${link(e.source_url)} · ${esc(e.method)}</span>`;
  const rows = Object.entries(c.breakdown || {}).map(([k, b]) => {
    const parts = b.parts || [{ dim: k === "compliance_gap" ? "compliance" : k, points: b.points }];
    const scored = parts.filter((p) => p.points > 0);
    const shown = (scored.length ? scored : parts).slice(0, 3);
    const ev = shown.flatMap((p) => (byDim[p.dim] || []).slice(0, 1));
    const sub = scored.length ? `<small class="quiet">${scored.map((p) => `${esc(LABELS[p.dim] || p.dim)} +${p.points}`).join(" · ")}</small>` : "";
    return `<div class="row-ev"><header><span>${esc(LABELS[k] || k)}</span><span class="pts">${b.points}/${b.max}${b.known ? "" : " · unknown"}</span></header>
      ${sub}${ev.map(quote).join("")}</div>`;
  }).join("");
  const contacts = c.contacts.map((k) => `<li>${esc(k.name || "")} ${esc(k.title || "")}<br><small class="quiet">${esc(k.email)} · ${esc(k.email_status || "")} · ${esc(k.email_source || "")}${k.is_primary ? " · primary" : ""}</small></li>`).join("");
  const canDraft = c.contacts.length && !c.drafts.some((d) => d.kind === "outreach") && ["qualified", "flagged"].includes(c.status);
  const canPromote = !c.icp_fit && !c.disqualifier && c.flags.includes("needs_review") && ["qualified", "flagged"].includes(c.status);
  $("#inspector").innerHTML = `<h2>${esc(c.name || c.website)}</h2>
    <p class="quiet">${link("https://" + c.website + "/", c.website)} · ${esc(c.status)}${c.drop_reason ? ": " + esc(c.drop_reason) : ""} · ${c.score}/100 ${esc(c.tier)} · confidence ${Math.round(c.confidence * 100)}%</p>
    ${c.headline ? `<p>${link(c.source_url, c.headline)}</p>` : ""}
    ${c.summary ? `<p>${esc(c.summary)}</p>` : ""}
    ${c.drafts.length ? `<p>${c.drafts.map((d) => `<a href="#review/${d.id}">${esc(KIND[d.kind])}: ${esc(d.status)}</a>`).join(" · ")}</p>` : ""}
    ${canDraft ? `<p><button type="button" class="plain" id="draft-now">Write the first email</button></p>` : ""}
    ${canPromote ? `<p class="quiet">${c.score >= 40 ? `Scored ${c.score}: between 40 and 69, so it waits for you before any contact lookup.` : c.flags.includes("evidence_gaps") ? `${esc((c.evidence.find((e) => e.dim === "research_note") || {}).answer || `Scored ${c.score}, but some signals could not be checked.`)} It waits for you instead of being dropped.` : `Scored ${c.score}, but research stopped early (${esc(c.flags.split(",").filter((f) => f.startsWith("research_") || f.startsWith("fetch_")).join(", ").replaceAll("_", " ") || "incomplete")}), so it waits for you instead of being dropped.`}</p><p><button type="button" class="plain" id="promote">Pass to outreach</button></p>` : ""}
    <p class="row small">Would you have picked this company? ${["yes", "no"].map((v) => `<button type="button" class="chip ${c.human_fit === v ? "on" : ""}" data-verdict="${v}">${v === "yes" ? "Yes" : "No"}</button>`).join("")}</p>
    <h3>Timeline</h3><ol class="timeline" id="timeline"></ol>
    <h3>Evidence by rubric row</h3>${rows || '<p class="quiet">Not researched yet.</p>'}
    <h3>Contacts</h3>${contacts ? `<ul class="list">${contacts}</ul>` : `<p class="quiet">None yet.</p>`}
    <h3>Pages read</h3><ul class="list small">${c.pages.map((p) => `<li>${link(p.url, p.url.replace(/^https?:\/\//, ""))} · ${esc(p.kind || "")} · ${esc(p.status)}${p.note ? " · " + esc(p.note) : ""}</li>`).join("")}</ul>`;
  loadTimeline(id).catch(() => { $("#timeline").innerHTML = `<li class="quiet">Could not load. Restart the dashboard if you just updated it.</li>`; });
  $$("[data-verdict]").forEach((b) => b.addEventListener("click", () => busy(b, async () => {
    await api(`/api/companies/${id}/verdict`, { method: "POST", body: { fit: b.dataset.verdict } });
    $$("[data-verdict]").forEach((x) => x.classList.toggle("on", x === b));
  })));
  const pb = $("#promote");
  if (pb) pb.addEventListener("click", () => busy(pb, async () => {
    await api(`/api/companies/${id}/promote`, { method: "POST" });
    notice("Passed to outreach. The contact lookup and first draft happen on the next run, or use Write the first email.");
    await loadLeads();
  }));
  const btn = $("#draft-now");
  if (btn) btn.addEventListener("click", () => busy(btn, async () => {
    const r = await api(`/api/companies/${id}/draft`, { method: "POST", body: { kind: "outreach" } });
    await loadStatus(); location.hash = `#review/${r.draft_id}`;
  }));
  if (focus && innerWidth < 960) $("#inspector").scrollIntoView({ behavior: "smooth" });
}
async function loadTimeline(id) {
  const box = $("#timeline"), T = await api(`/api/companies/${id}/timeline`);
  if (!box.isConnected) return;            // another company was picked meanwhile
  const WHO = { engine: "Lead engine", you: "You", them: "Prospect" };
  box.innerHTML = T.map((t) => `<li class="by-${esc(t.who)}"><b>${esc(t.title)}</b> <small class="quiet">${WHO[t.who]} · ${esc(when(t.at))}</small>${t.text ? `<br><span class="small">${esc(t.text)}</span>` : ""}</li>`).join("");
}
$("#paste-form").addEventListener("submit", (e) => {
  e.preventDefault();
  busy($("#paste-form button"), async () => {
    const r = await api("/api/companies/paste", { method: "POST", body: { text: $("#paste-text").value } });
    $("#paste-text").value = "";
    notice(`Added ${r.added.length}${r.known.length ? `, already known ${r.known.length}` : ""}${r.rejected.length ? `, not a website: ${r.rejected.join(", ")}` : ""}. Research runs in the background.`);
    filter = "all"; $$(".filters .chip").forEach((x) => x.classList.toggle("on", x.dataset.filter === "all"));
    await loadLeads(); await loadStatus();
  });
});

/* ---------------- replies ---------------- */
async function loadReplies() {
  const [list, cos] = await Promise.all([api("/api/replies"), api("/api/companies")]);
  const contacted = cos.filter((c) => ["contacted", "replied", "cold"].includes(c.status));
  $("#reply-company").innerHTML = contacted.length ? contacted.map((c) => `<option value="${c.id}">${esc(c.name || c.website)}</option>`).join("")
    : `<option value="">No emailed companies yet</option>`;
  const NEXT = { interested: "Wants a call: the booking agent proposes times (Meetings)", not_interested: "A short reply is drafted for review", out_of_office: "Follow-ups wait until they are back",
    opt_out: "Added to the do-not-email list", bounce: "Address suppressed" };
  const rc = (await api("/api/status")).reply_check;
  $("#reply-auto").textContent = (rc.minutes ? `Also checked every ${rc.minutes} minutes while the dashboard runs.` : "Automatic checks are off.")
    + (rc.error ? ` Last check failed: ${rc.error}` : rc.at ? ` Last checked ${new Date(rc.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.` : "");
  const referred = (r) => { const k = JSON.parse(r.referral_json || "{}"), who = [k.name, k.email].filter(Boolean).join(", "); return who ? `They pointed you to ${who}` : "Someone else handles this"; };
  const answer = (r) => r.answer_id ? `<br><a href="#review/${r.answer_id}">Review your answer</a>`
    : r.owed || (!r.resolved && r.classification === "unclear") ? `<br>${r.owed ? `<small class="quiet">You said you would check. </small>` : ""}<button type="button" class="chip" data-answer="${r.id}">${r.owed ? "Draft the full answer" : "Draft an answer"}</button>` : "";
  $("#replies-body").innerHTML = list.map((r) => `<tr><td>${esc(r.name)}</td><td class="label-${esc(r.classification)}">${esc((r.detail || r.classification).replace("_", " "))}${r.handled_by === "human" ? " (you)" : ""}</td>
    <td>${esc(r.body.slice(0, 240))}${r.suggested_response ? `<br><small class="quiet">Suggested answer, never sent automatically: ${esc(r.suggested_response)}</small>` : ""}</td>
    <td>${r.detail === "booked_call" ? `${esc(r.change_summary || "")}${r.resolved ? "" : ` <span class="row"><button type="button" class="chip" data-reply="${r.id}" data-label="done">Done</button></span>`}` : r.detail === "wrong_person" ? `${esc(referred(r))}${r.resolved ? "" : "<br>"}` : ""}${r.detail === "booked_call" ? "" : r.classification === "unclear" && !r.resolved ? `<span class="row">${["interested", "not_interested", "wrong_person", "opt_out"].map((l) => `<button type="button" class="chip" data-reply="${r.id}" data-label="${l}">${l.replace("_", " ")}</button>`).join("")}</span>`
      : esc(NEXT[r.classification] || "")}${r.return_date ? `<br><small class="quiet">back ${esc(r.return_date)}</small>` : ""}${answer(r)}</td></tr>`).join("")
    || `<tr><td colspan="4" class="quiet">No replies yet.</td></tr>`;
}
$("#replies-body").addEventListener("click", (e) => {
  const a = e.target.closest("button[data-answer]");
  if (a) return busy(a, async () => { const r = await api(`/api/replies/${a.dataset.answer}/answer`, { method: "POST" }); await loadStatus(); location.hash = `#review/${r.draft_id}`; });
  const b = e.target.closest("button[data-reply]"); if (!b) return;
  busy(b, async () => { await api(`/api/replies/${b.dataset.reply}/resolve`, { method: "POST", body: { label: b.dataset.label } }); await loadReplies(); await loadStatus(); });
});
$("#reply-form").addEventListener("submit", (e) => {
  e.preventDefault();
  busy($("#reply-form button"), async () => {
    if (!$("#reply-company").value) throw new Error("Send an email first: replies attach to an emailed company.");
    const r = await api("/api/replies", { method: "POST", body: { company_id: $("#reply-company").value, body: $("#reply-body").value } });
    $("#reply-body").value = ""; notice(`Labelled: ${(r.detail || r.classification).replace("_", " ")}.`);
    await loadReplies(); await loadStatus();
  });
});
$("#check-gmail").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  const r = await api("/api/replies/check", { method: "POST" }); $("#reply-result").textContent = `${r.new} new replies found.`; await loadReplies();
}));
$("#run-followups").addEventListener("click", (e) => busy(e.currentTarget, async () => {
  const r = await api("/api/followups/run", { method: "POST" }); $("#reply-result").textContent = `${r.drafted} follow-ups drafted for review, ${r.cold} leads marked cold, ${r.silent} unanswered offers of times handed to you.`; await loadStatus();
}));

/* ---------------- learning ---------------- */
async function loadLearning() {
  const [L, R] = await Promise.all([api("/api/learning"), api("/api/results")]);
  $("#funnel").innerHTML = R.funnel.map((f) => `<li><b>${f.n}</b> <span>${esc(f.step)}</span></li>`).join("");
  $("#results-sum").textContent = `Reply rate ${R.reply_rate ?? "–"}%, meeting rate ${R.meeting_rate ?? "–"}% of emailed companies. `
    + `Running cost so far $${R.cost_usd.toFixed(3)}${R.cost_per_meeting !== null ? `, $${R.cost_per_meeting.toFixed(3)} per booked meeting` : ""} (model calls, plus searches and Hunter at paid prices).`;
  $("#simulated").hidden = !L.simulated;
  $("#simulated").textContent = L.simulated ? `Simulated history: ${L.simulated} of these reviews are made up and scripted to need fewer edits each week. The totals below include them. They show how this page works, not real results.` : "";
  const t = L.trend;
  $("#learn-sum").textContent = L.chart.length
    ? `${L.chart.length} reviewed ${L.chart.length === 1 ? "email" : "emails"}, ${L.memory.length} sent and learned from. ${t.direction === "not enough data" ? "The trend shows after 6 emails." : `Disagreement is ${t.direction}: ${t.first} early on, ${t.last} lately.`} ${L.sends ? `${L.replied} of ${L.sends} ${L.sends === 1 ? "email" : "emails"} got a reply.` : ""}`
    : "Nothing learned yet. Every email you send is compared with the AI's draft; the drafter then reuses what you changed.";
  drawChart(L.chart, t.rolling || []);
  const W = L.weekly;
  $("#weekly-note").textContent = `A week's score shows once it has ${W.min_n} reviewed emails for that recipient type, and turns red above ${W.tripwire}: that is the signal to keep reviewing every draft for that group. Meaning search: ${L.embedder}.`;
  $("#weekly-body").innerHTML = W.cells.slice().reverse().map((c) => `<tr${c.tripwire ? ' class="trip"' : ""}><td>${esc(c.week)}</td><td>${esc(c.segment)}</td><td class="num">${c.n}</td>
    <td class="num">${c.score === null ? `<small class="quiet">needs ${W.min_n}</small>` : `<b>${c.score}</b>${c.tripwire ? " ▲" : ""}`}</td><td class="num">${c.edit_rate}%</td><td class="num">${c.magnitude}%</td><td class="num">${c.reject_rate}%</td>
    <td>${["hook", "body", "cta"].filter((p) => c.parts[p]).map((p) => `${p === "cta" ? "CTA" : p} ${c.parts[p]}`).join(", ") || "—"}</td></tr>`).join("")
    || `<tr><td colspan="8" class="quiet">No reviewed emails yet.</td></tr>`;
  $("#fixed-rules").innerHTML = L.fixed_rules.map((r) => `<li><b>${esc(r.rule)}</b><br><small class="quiet">${esc(r.how)}</small></li>`).join("");
  $("#customers").innerHTML = L.customers.map((x) => `<li>${esc(x.value)} <button type="button" class="chip" data-cust="${esc(x.value)}">Remove</button></li>`).join("") || `<li class="quiet">No customers listed.</li>`;
  $("#rules").innerHTML = L.rules.map((r) => `<li><b>${esc(r.rule)}</b> <span class="quiet">(${esc(r.status)})</span>
    <br><small class="quiet">Seen in: ${esc([...new Set(JSON.parse(r.support_json || "[]"))].slice(0, 3).join(" | "))}</small>
    ${r.status === "proposed" ? `<span class="row"><button type="button" class="chip" data-rule="${r.id}" data-ok="1">Approve</button><button type="button" class="chip" data-rule="${r.id}" data-ok="0">Dismiss</button></span>` : ""}</li>`).join("")
    || `<li class="quiet">No proposals yet: a rule needs the same kind of edit in two emails.</li>`;
  $("#edits").innerHTML = L.memory.slice(-8).reverse().map((m) => `<li><b>${esc(m.name)}</b> · ${Math.round(m.score)}/100 (${esc(m.severity)})<br><small class="quiet">${esc(m.reasons.join("; ") || "no changes")}${m.tags ? " · tagged " + esc(m.tags) : ""}</small></li>`).join("")
    || `<li class="quiet">No sent emails yet.</li>`;
  $("#suppression").innerHTML = L.suppression.map((s) => `<li>${esc(s.value)} <small class="quiet">${esc(s.kind)}${s.reason ? " · " + esc(s.reason) : ""}</small></li>`).join("") || `<li class="quiet">Empty.</li>`;
  $("#audit").innerHTML = L.audit.map((a) => `<li>${esc(a.at.replace("T", " ").slice(0, 16))} · ${esc(a.actor)} · ${esc(a.action.replaceAll("_", " "))}</li>`).join("");
}
$("#rules").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-rule]"); if (!b) return;
  busy(b, async () => { await api(`/api/rules/${b.dataset.rule}`, { method: "POST", body: { approve: b.dataset.ok === "1" } }); await loadLearning(); });
});
$("#cust-form").addEventListener("submit", (e) => {
  e.preventDefault();
  busy($("#cust-form button"), async () => {
    const r = await api("/api/customers", { method: "POST", body: { text: $("#cust-value").value } });
    $("#cust-value").value = "";
    notice(`Added ${r.added.length}.${r.dropped.length ? " Dropped from your leads: " + r.dropped.join(", ") + "." : ""}`);
    await loadLearning();
  });
});
$("#customers").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-cust]"); if (!b) return;
  busy(b, async () => { await api("/api/customers/remove", { method: "POST", body: { value: b.dataset.cust } }); await loadLearning(); });
});
$("#sup-form").addEventListener("submit", (e) => {
  e.preventDefault();
  busy($("#sup-form button"), async () => { await api("/api/suppression", { method: "POST", body: { value: $("#sup-value").value } }); $("#sup-value").value = ""; await loadLearning(); });
});
function drawChart(scores, rolling) {
  const svg = $("#chart"), W = svg.clientWidth || 800, H = 240, P = 32;
  const x = (i) => P + (scores.length < 2 ? (W - 2 * P) / 2 : (i * (W - 2 * P)) / (scores.length - 1));
  const y = (v) => H - P - (v / 100) * (H - 2 * P);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const grid = [0, 50, 100].map((v) => `<line x1="${P}" x2="${W - P}" y1="${y(v)}" y2="${y(v)}" stroke="#e4dccb"/><text x="${P - 6}" y="${y(v) + 4}" text-anchor="end" font-size="11" fill="#5d5f66">${v}</text>`).join("");
  const goal = `<line x1="${P}" x2="${W - P}" y1="${y(15)}" y2="${y(15)}" stroke="#1f6b45" stroke-dasharray="5 4"/>`;
  const dots = scores.map((s, i) => `<circle cx="${x(i)}" cy="${y(s)}" r="4" fill="#ed4d22"><title>Email ${i + 1}: ${Math.round(s)}/100</title></circle>`).join("");
  const line = rolling.length > 1 ? `<polyline fill="none" stroke="#18191c" stroke-width="2" points="${rolling.map((v, i) => `${x(i)},${y(v)}`).join(" ")}"/>` : "";
  svg.innerHTML = grid + goal + line + dots + (scores.length ? "" : `<text x="${W / 2}" y="${H / 2}" text-anchor="middle" fill="#5d5f66">No emails sent yet</text>`);
}

/* ---------------- meetings ---------------- */
const STEP = { interested: "Prospect said yes", reply: "New reply", check_calendar: "Checked the calendar", propose_time: "Proposed times",
  counter_proposal: "Counter-proposal: back to the calendar", book_meeting: "Booked the meeting", update_crm: "Logged to the CRM",
  refused: "Tool call refused by the rules", tool_failed: "Tool failed", skipped: "Step skipped", escalated: "Handed to you", aborted: "Stopped" };
const ACTION = { retry_then_skip: "Retry, then skip", retry_then_escalate: "Retry up to 3 times, then hand to you",
  retry_until_cap_then_abort: "Retry up to 3 times, then stop", skip: "Skip", escalate: "Hand to you at once", abort: "Stop at once" };
const NEED = { none: "No", human: "Yes, but you can do it by hand", no_substitute: "Yes, nothing can replace it" };
const when = (iso) => iso ? new Date(iso).toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
const FIELDS = ["reply_status", "calendar_checked", "times_proposed", "reply_round", "meeting_status", "crm_logged"];
let meetingsData = null;
async function loadMeetings() {
  const M = meetingsData = await api("/api/meetings");
  const k = M.calendar;
  const calName = k.provider === "fake" ? "a practice calendar (demo)" : "Google Calendar";
  $("#meet-lede").textContent = `When a prospect says yes, the agent checks ${calName}${k.ready ? "" : ` (not connected: ${k.why})`}, `
    + `proposes ${k.minutes}-minute slots between ${k.hours} ${k.tz} on weekdays within ${k.max_days} days, books the one they confirm, `
    + `offers new times on a counter-offer, moves or cancels the same event when they ask after booking, and hands silence or anything unclear to you. Invites go only to your own inbox. `
    + `Runs on ${M.framework}${M.enabled ? "" : " (switched off: BOOKING_AGENT=off)"}.`;
  $("#bookings").innerHTML = M.bookings.map((b) => `<li data-id="${b.id}"><b>${esc(b.name)}</b> · ${esc(b.status)}<br><small class="quiet">${esc(b.state.meeting_status.replace("_", " "))}${b.confirmed_time ? " · " + esc(when(b.confirmed_time)) : ""}${b.note ? " · " + esc(b.note) : ""}</small></li>`).join("")
    || `<li class="quiet">No conversations yet. The agent starts when a reply is marked interested.</li>`;
  $("#crm-body").innerHTML = M.crm.map((r) => `<tr><td>${esc(r.name)}</td><td>${esc(r.contact_name || "")}<br><small class="quiet">${esc(r.contact_email || "")}</small></td><td>${esc(r.stage.replace("_", " "))}</td><td>${esc(when(r.meeting_at))}</td><td>${esc(r.notes || "")}</td><td><small class="quiet">${esc(r.updated_by)} · ${esc(r.updated_at.replace("T", " ").slice(0, 16))}</small></td>
    <td>${r.zoho === "synced" ? "Copied" : !r.zoho ? "—" : `${r.zoho === "unclear" ? "Check Zoho" : "Not copied"}<br><small class="quiet">${esc(r.zoho_error || "")}</small>${r.zoho === "unclear" ? `<br><button type="button" class="chip" data-zoho="${r.company_id}">It is not there, create it</button>` : ""}`}</td></tr>`).join("")
    || `<tr><td colspan="7" class="quiet">Nothing logged yet.</td></tr>`;
  const z = M.zoho || { ready: false, why: "restart the dashboard to load this" };
  $("#zoho-line").textContent = z.ready ? `Copied to ${z.practice ? "a practice Zoho CRM (demo)" : "your Zoho CRM"} after each reply check.` : `Zoho CRM: ${z.why}.`;
  $("#zoho-sync").hidden = !z.ready;
  $("#tool-list").innerHTML = M.tools.map((t) => `<li><b>${esc(t.name)}</b><br><small class="quiet">${esc(t.description)}</small></li>`).join("");
  $("#retry-body").innerHTML = M.retry_table.map((r) => `<tr><td>${esc(r.tool)}</td><td>${esc(NEED[r.downstream])}</td><td>${esc(ACTION[r.transient])}</td><td>${esc(ACTION[r.permanent])}</td></tr>`).join("");
  if (M.bookings.length) showBooking(M.bookings[0].id);
}
const zohoSync = (btn, body) => busy(btn, async () => {
  const r = await api("/api/zoho/sync", { method: "POST", body });
  notice(`Zoho: ${r.synced || r.failed ? `${r.synced} copied` : "everything is already copied"}${r.failed ? `, ${r.failed} not copied (see the table)` : ""}.`, r.failed > 0);
  await loadMeetings();
});
$("#zoho-sync").addEventListener("click", (e) => zohoSync(e.currentTarget, {}));
$("#crm-body").addEventListener("click", (e) => { const b = e.target.closest("button[data-zoho]"); if (b) zohoSync(b, { company_id: Number(b.dataset.zoho) }); });
function showBooking(id) {
  const b = meetingsData.bookings.find((x) => x.id === id); if (!b) return;
  $$("#bookings li").forEach((x) => x.setAttribute("aria-current", Number(x.dataset.id) === id));
  const cell = (v) => Array.isArray(v) ? (v.length ? v.map(when).join("<br>") : "none") : esc(String(v).replace("_", " "));
  const lines = b.events.map((e) => {
    const st = JSON.parse(e.state_json), res = JSON.parse(e.result_json);
    const extra = res.refused || res.error || res.why || res.reply || "";
    return `<tr><td>${esc(STEP[e.step] || e.step)}${extra ? `<br><small class="quiet">${esc(String(extra).slice(0, 120))}</small>` : ""}</td>${FIELDS.map((f) => `<td>${cell(st[f])}</td>`).join("")}</tr>`;
  }).join("");
  const msgs = b.messages.map((m) => `<li><b>${esc(m.subject)}</b> <small class="quiet">${esc(m.real ? "sent to " + (m.delivered_to || "") : "dry run, not delivered")}</small><pre class="log">${esc(m.body)}</pre></li>`).join("");
  const changes = b.changes.map((c) => `<li><b>${esc({ moved: "Moved", offered: "New times offered", cancelled: "Cancelled", none: "No change", person: "Needs you" }[c.decision])}</b> <small class="quiet">${esc(c.at.replace("T", " ").slice(0, 16))} UTC</small><br>${esc(c.summary)}</li>`).join("");
  $("#booking-detail").innerHTML = `<h2>${esc(b.name)}</h2>
    ${changes ? `<h3>Changes after booking</h3><ul class="list small">${changes}</ul>` : ""}
    <div class="scroll-x"><table class="grid small"><thead><tr><th>Step</th>${FIELDS.map((f) => `<th>${f}</th>`).join("")}</tr></thead><tbody>${lines}</tbody></table></div>
    <h3>Emails the agent sent</h3>${msgs ? `<ul class="list">${msgs}</ul>` : `<p class="quiet">None.</p>`}`;
}
$("#bookings").addEventListener("click", (e) => { const li = e.target.closest("li[data-id]"); if (li) showBooking(Number(li.dataset.id)); });

/* ---------------- runs ---------------- */
async function loadRuns() {
  const runs = await api("/api/runs");
  $("#runs").innerHTML = runs.map((r) => {
    const s = JSON.parse(r.stats_json || "{}");
    return `<li data-id="${r.id}"><b>Run ${r.id}</b> · ${esc(r.trigger)} · ${esc(r.status)}<br><small class="quiet">${esc(r.started_at.replace("T", " ").slice(0, 16))} UTC · ${s.qualified ?? 0} qualified, ${s.icp_fit ?? 0} fit, ${s.drafted ?? 0} drafted${s.cost ? ` · $${s.cost.total_usd.toFixed(3)}` : ""}</small></li>`;
  }).join("") || `<li class="quiet">No runs yet.</li>`;
}
$("#runs").addEventListener("click", async (e) => {
  const li = e.target.closest("li[data-id]"); if (!li) return;
  $$("#runs li").forEach((x) => x.setAttribute("aria-current", x === li));
  const r = await api(`/api/runs/${li.dataset.id}`);
  const k = (JSON.parse(r.stats_json || "{}")).cost;
  const cost = k ? `Cost of this run: $${k.total_usd.toFixed(4)} in all. Model: ${k.llm_calls} calls, ${k.llm_tokens.toLocaleString()} tokens, $${k.llm_usd.toFixed(4)}. ` +
    `Searches: ${k.serper} Serper, ${k.tavily} Tavily. Hunter: ${k.hunter} lookups. Searches and Hunter use free credits here; at paid prices they would cost $${k.apis_usd_at_paid_prices.toFixed(4)}.\n\n` : "";
  $("#run-log").textContent = cost + (r.log || "(empty)");
});

/* ---------------- rubric ---------------- */
async function loadRubric() {
  const r = await api("/api/rubric");
  $("#rubric-lede").textContent = `Six signals, 100 points. ${r.tiers.Qualify}+ goes straight to contact lookup and drafting. ${r.tiers.Review}–${r.tiers.Qualify - 1} waits for your review. Under ${r.tiers.Review} is dropped before any contact lookup. The top 10 make the daily shortlist; ties go to the company funded in the last 18 months.`;
  $("#rubric-body").innerHTML = r.rows.map((x) => `<tr><td>${esc(x.group)}</td><td class="num">${x.points}</td><td>${esc(x.how)}</td></tr>`).join("");
  $("#ladder-body").innerHTML = r.ladder.map((x) => `<li><b>${x.rung}.</b> ${esc(x.who)}</li>`).join("");
}

/* ---------------- boot ---------------- */
loadStatus().then(route).catch((e) => notice(e.message, true));
setInterval(() => { loadStatus().catch(() => {}); if (status.running && location.hash.startsWith("#leads")) loadLeads().catch(() => {}); }, 5000);
