"use strict";
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const tile = (a, b) => `<div><dt>${esc(a)}</dt><dd>${esc(b)}</dd></div>`;
const MEANS = { Critical: "It does not ship", High: "Lowers the pass rate", Low: "Listed only" };
(async () => {
  const out = document.querySelector("#out");
  let d;
  try { const r = await fetch("/api/evidence"); if (!r.ok) throw 0; d = await r.json(); } catch { out.innerHTML = `<p class="held">The numbers could not be loaded. Reload the page.</p>`; return; }
  const R = d.report, money = (v) => v == null ? "–" : `$${v < .1 ? v.toFixed(4) : v.toFixed(2)}${d.inr ? ` (₹${(v * d.inr).toFixed(2)})` : ""}`, L = d.live, C = d.cost, F = d.funnel, A = d.scoring;
  const mark = (ok) => ok === true ? `<span class="pass">Pass</span>` : ok === false ? `<span class="fail">Fail</span>` : "Not run";
  let h = "";
  if (R) {
    const T = Object.values(R.totals), cases = T.reduce((a, t) => a + t.cases, 0), passed = T.reduce((a, t) => a + t.passed, 0);
    h += `<section class="card"><h2>Graded tests: ${passed} of ${cases} passed</h2><p class="lead">${R.totals.Critical.failed ? "A Critical case failed, so this version should not ship." : R.totals.Critical.not_run ? "Some Critical cases have not been run." : "No Critical case failed."} Run on ${new Date(R.at).toLocaleString("en-GB", { timeZone: "Asia/Kolkata", dateStyle: "long", timeStyle: "short" })} IST. No email was sent.</p>
    <div class="wide"><table style="margin-top:20px"><thead><tr><th>Severity</th><th>Cases</th><th>Passed</th><th>Failed</th><th>Not run</th><th>What a failure means</th></tr></thead><tbody>${Object.entries(R.totals).map(([s, t]) => `<tr><td>${s}</td><td>${t.cases}</td><td>${t.passed}</td><td>${t.failed}</td><td>${t.not_run}</td><td>${MEANS[s]}</td></tr>`).join("")}</tbody></table></div>
    <p class="note">${R.tree.passed} of ${R.tree.cases} are every combination of funding stage, size, business type and certification. They cover the rules we know about, not situations nobody has thought of.</p></section>`;
  } else h += `<section class="card"><h2>Graded tests</h2><p class="empty">No report has been saved yet.</p></section>`;
  h += `<section class="card"><h2>Finding companies</h2><dl class="tiles">${tile("Companies checked", F.checked)}${tile("Ruled out", F.dropped)}${tile("Fit", F.fit)}${A.labelled ? tile("Agreed with a person", `${A.agree} of ${A.labelled}`) : ""}</dl>
    ${A.labelled ? "" : `<p class="note">No company has been judged by a person yet, so there is no accuracy figure.</p>`}
    ${A.differs.length ? `<p class="k">Where the person and the engine disagreed</p><ul>${A.differs.map((x) => `<li>${esc(x.name)}: the person said ${x.person}, the engine said ${x.engine} (${x.score}/100${x.why ? `, ${esc(x.why)}` : ""})</li>`).join("")}</ul>` : ""}
    </section>`;
  if (F.why.length) h += `<section class="card"><h2>Why companies were ruled out</h2><div class="wide"><table><thead><tr><th>Reason</th><th>Companies</th></tr></thead><tbody>${F.why.map((x) => `<tr><td>${esc(x.why)}</td><td>${x.n}</td></tr>`).join("")}</tbody></table></div>
    ${F.early ? `<p class="note">Another ${F.early} from the startup directory were already certified, so they were skipped before any research.</p>` : ""}</section>`;
  h += `<section class="card"><h2>Which sources worked</h2><div class="wide"><table><thead><tr><th>Source</th><th>Checked</th><th>Ruled out</th><th>Fit</th></tr></thead><tbody>${F.sources.map((x) => `<tr><td>${esc(x.source)}</td><td>${x.checked}</td><td>${x.dropped}</td><td>${x.fit}</td></tr>`).join("")}</tbody></table></div></section>`;
  h += `<section class="card"><h2>Answering replies</h2><dl class="tiles">${tile("Answered automatically", L.answered)}${tile("Typical reply time", L.median_s == null ? "–" : `${Math.round(L.median_s)} s`)}${tile("Slowest reply", L.slowest_s == null ? "–" : `${Math.round(L.slowest_s)} s`)}${tile("Average disagreement", L.disagreement ?? "–")}${tile("First emails sent without approval", `${L.unapproved_first} of ${L.first}`)}</dl>
    <p class="note">The agent uses ${esc(L.model || "no model")}. The second reader is ${esc(L.second_model)}. Times run from the reply reaching Gmail to the answer going out.</p></section>`;
  h += `<section class="card"><h2>What it costs</h2><dl class="tiles">${tile(`Average search for companies, over ${C.runs} run${C.runs === 1 ? "" : "s"}`, money(C.run_usd))}${tile("AI cost of all conversations", money(C.conversations_usd || null))}${tile("AI cost for each booked meeting", money(C.meeting_usd))}</dl>
    <p class="note">AI prices are what the provider reported. Searches and contact lookups are counted at paid prices, even when a free plan covered them. Company searches are not part of the cost for each meeting.</p></section>`;
  if (R) {
    const areas = [...new Set(R.cases.map((c) => c.area))];
    h += `<section class="card"><h2>Every test, by area</h2>${areas.map((a) => { const rows = R.cases.filter((c) => c.area === a); return `<details><summary>${esc(a)}: ${rows.filter((c) => c.ok === true).length} of ${rows.length} passed</summary><div class="wide"><table><thead><tr><th>Result</th><th>Severity</th><th>Input</th><th>Expected</th><th>What happened</th><th>Checked by</th></tr></thead><tbody>${rows.map((c) => `<tr><td>${mark(c.ok)}</td><td>${esc(c.severity)}</td><td>${esc(c.input)}</td><td>${esc(c.expected)}</td><td>${esc(c.got)}</td><td>${c.by === "judge" ? "another AI call" : "code"}</td></tr>`).join("")}</tbody></table></div></details>`; }).join("")}</section>`;
  }
  out.innerHTML = h;
})();
