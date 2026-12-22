# Lead agent: merged build plan

This plan merges BUILD_SPEC.md ("SPEC") and BLUEPRINT.md ("BP"). They describe two builds of the same product: a lead agent for Sprinto that runs funding news → qualify → rank → contact → draft → human approval → send → learn.

They are not added together. Each area keeps one mechanism, taken from whichever document does it better. SPEC is the skeleton, because its safety rules are enforced in the database and in code. BP supplies most of the features above that skeleton.

---

## 1. What we take from each

| Area | Winner | Why / what's merged |
|---|---|---|
| Architecture | **SPEC** | Every external service is an injected callable, so a missing key turns off one feature and nothing else. The steps run in a fixed order in Python, with no agent framework. |
| Hard rules in the DB | **SPEC** | SQLite triggers: no listing without an evidence URL, no send without approval of *this exact text*, an edit voids approval, a sent draft is final. |
| Offline sandbox | **BP** | An `httpx.MockTransport` routes every host (news, search, Hunter, ATS, LLM via a `TASK:` line) to 15 fictional companies. It is built **early**, so most phases can be built and tested before any key arrives. |
| News sourcing | **Merge** | SPEC's precise headline regex and resolver avoid namesakes and run first and free. An LLM headline extractor in batches of 30 (BP) covers the headlines the regex misses. Dedupe is on SPEC's **normalized website host**, not BP's `norm_name` (that one strips "ai" and causes collisions). SPEC's `requeue_on_funding` lets flagged companies come back. |
| Fetching | **Merge** | SPEC's polite fetcher: robots.txt per hop, page cache, block memory. BP's streaming reads with a wall-clock deadline and byte cap, the JS-shell check and a 180 s per-company budget. **New:** block private and internal IPs (SSRF). |
| Research loop | **BP loop + SPEC verification** | BP's adaptive loop picks the next page for the biggest missing signal, harvests links, reads ATS APIs (Greenhouse, Lever, Ashby, Workable), and treats a missing page as evidence. Every LLM answer still has to pass SPEC's check: the answer is in the allowed set, the URL is a page actually fetched, and the quote is in that page's text. |
| Certification judgement | **SPEC §18 fix** | Match a code-side allowlist (SOC 2, ISO 27001/27701/42001, HITRUST, PCI DSS, CSA STAR L2, FedRAMP, CMMC). ISO 14001/45001, Cyber Essentials and "HIPAA compliant"-style self-claims don't count. "YC-backed" or an unnamed raise gives `no_round_found` (flag), not a drop. |
| Scoring | **BP rubric** | 100-point rubric (compliance hiring 20, JD mentions 8, compliance gap 12, security hiring 8, enterprise focus 12, enterprise sales hiring 8, regulated data 10, stage 10, B2B 6, size 6). It adds Hot/Warm/Cold tiers, a confidence score and reasons, and is rendered from code into the dashboard. SPEC's DB constraint carries over: every point has a verified evidence row. |
| Disqualifiers | **BP** | Competitor vendor, trust center "powered by Sprinto" (already a customer), not B2B, stage outside A–C. Plus "already certified", if you choose it (decision D2). |
| Contacts | **Merge** | Hunter domain search, then email-finder, then verifier (BP), with 30-day caching and a credits display. SPEC's role ladder and rejections (former, interim, advisor, generic inboxes, confidence < 50). BP's `works_here()`, so a customer quoted in a testimonial never becomes the contact. Pattern guesses and LinkedIn are decision D3. |
| Drafting | **Merge** | BP's claims-with-evidence-IDs plus a **code check** of every claim and every number; a draft that fails is held. BP's approved product facts and standard template. SPEC's reject → note + tags → immediate redraft that keeps the reviewer's own edits. |
| Review UI rules | **SPEC** | Approve saves the visible text first. Forms carry a body hash, so a stale page is refused. Cross-origin POSTs are refused. No bulk approve. |
| Send guardrails | **BP** | Suppression list, verified-address rule, name match, daily cap, footer plus opt-out line plus `List-Unsubscribe`. Every email is delivered to one hard-coded `REDIRECT_TO` (D4), which replaces both SPEC's `TEST_RECIPIENT` and BP's optional redirect. |
| Follow-ups | **SPEC** | Day 3 and day 7, each approved; cold at day 10; stopped by any reply, opt-out or bounce. **Conflict fixed:** BP's 30-day cooldown applies to *new outreach only*, not follow-ups. |
| Replies | **SPEC classifier + BP intake** | Bounce regex, then opt-out regex (which always wins), then the LLM label (interested / not_interested / unclear / OOO). **Fix:** strip quoted text before the opt-out check. Intake is pasted replies or Gmail polling (decision D4). |
| Learning | **BP, one system** | Disagreement score 0–100 (structural diff 70% plus LLM judge 30%). `email_memory` with hybrid retrieval (metadata + BM25 + optional embeddings, RRF, weak-neighbour floor). Style rules need 2+ supporting edits and human approval. SPEC's reject tags are folded into the same store. SPEC's separate "correction memory" is **not** built. |
| Metrics | **Merge** | SPEC's SQL analytics funnel and BP's progress/learning tabs. **Fix:** dry-run and simulated sends never count toward the cap, reply rate or readiness. |
| Datasets & audit | **BP** | `leads.db` / `dummy.db` / `demo.db`, kept apart by hard refusals. `audit_log` for every automatic action. |
| Autopilot / shadow | **BP, deferred** | Final optional phase, **off by default**. SPEC rules out auto-approve, so it is only built if you want it later. |
| Call booking | Neither built it | Out of scope for v1. SPEC's slot design is kept for later. |
| Tests | **SPEC style** | `pytest`, fully offline, plus BP's `learn-sim` for the learning loop. |

## 2. Stack

Python 3.11+, FastAPI + Uvicorn, SQLite (stdlib, no ORM), `httpx` for all HTTP with no vendor SDKs, BeautifulSoup + lxml, `python-dotenv`, `pytest`.

Dashboard: FastAPI JSON API plus a single vanilla-JS page (BP's tabs and detail drawer), with SPEC's origin check and body-hash on every POST.

The LLM sits behind one interface, `ask_json(task, prompt, schema) -> dict | None`, with adapters selected by env (decision D1). Every LLM step has a rule-based fallback.

## 3. Layout

```
leadengine/
  config.py db.py schema.sql dataset.py audit.py
  llm/            client.py (interface, retries, JSON parsing) + one adapter per provider
  fetch.py clean.py robots.py          polite, capped, SSRF-safe
  sources.py ingest.py resolve.py search.py
  research.py evidence.py verify.py    loop, Evidence Map, quote verification
  rubric.py certs.py                   100-pt rubric, disqualifiers, cert allowlist
  contacts.py jobs.py
  outreach/ grounding.py drafter.py guardrails.py sending.py senders/ replies.py followups.py
  learning/ disagreement.py memory.py retrieval.py rules.py
  pipeline.py scheduler.py web.py static/dashboard.html
  sandbox/ transport.py fixtures/ scripted_human.py learn_sim.py
tests/
.env.example  outreach.env.example  DECISIONS.md  CHANGES.md
```

## 4. Build phases

Each phase ends with offline tests that pass. Phases 0–6 need **no keys**.

| # | Phase | Done when |
|---|---|---|
| 0 | Repo, venv, `.gitignore` (`.env`, `data/`), config, `.env.example` | no secret can be committed |
| 1 | `schema.sql` with all triggers, `db.py`, dataset guard, audit log | listing without evidence fails; unapproved or edited draft can't be sent; sent is final; dummy DB refuses live runs |
| 2 | Sandbox transport + 3 fixture companies (grows each phase) | `python -m leadengine demo` runs end to end on fakes |
| 3 | Fetch + clean (robots, cache, caps, deadline, JS-shell, SSRF block) | robots obeyed; block not retried; private IP refused; badge alt text and footer survive |
| 4 | Sourcing: RSS + headline regex + LLM extractor fallback + resolver + dedupe on host | fund-raises and "raises prices" rejected; namesake skipped; Seed/D+ filtered |
| 5 | Research loop + Evidence Map + quote verification + cert allowlist | fabricated quote or URL ignored; ISO 14001 ≠ certified; YC-backed → flagged; outage leaves `new` |
| 6 | Rubric, disqualifiers, ranking, lead brief | totals 100; every point has evidence; competitor and Sprinto-customer dropped |
| 7 | Contacts (Hunter, cache, stop on quota, `works_here`) | role order; testimonial never chosen; quota stops the run cleanly |
| 8 | Drafting + grounding check + approved facts + reject/redraft | invented fact or number → held; real paraphrase passes |
| 9 | Dashboard: companies, evidence drawer, draft panel, approve/edit/reject, send modal | stale form and cross-origin POST refused; full manual loop in the browser |
| 10 | Guardrails + senders (dry run → Gmail OAuth PKCE) + hard redirect | dry run default; live always delivers to `REDIRECT_TO` only; errors never leak keys |
| 11 | Replies + follow-ups + suppression | opt-out beats model; quoted text ignored; bounce suppresses; day 3/7/cold timing; cooldown skips follow-ups |
| 12 | Learning: disagreement, memory, hybrid retrieval, style rules, `learn-sim` | single edit makes no rule; unapproved rule unused; sim shows hybrid < simple < none |
| 13 | Pipeline + scheduler (weekdays 08:00 IST) + analytics + CSV | end-to-end on fakes; weekend skip; budgets respected; dry runs excluded from metrics |
| 14 | **Live bring-up**: plug in keys one at a time on made-up and then real companies, sends redirected to your own inbox | one real redirected send lands |
| 15 | *(optional)* Shadow mode, readiness, autopilot, kill switch | off by default; 1-in-5 sampled; auto-pause on bounce spike |

## 5. Keys: which key unlocks what

Free tiers, limits, prices and model names will be checked when you bring the keys, not assumed now.

| Key | Unlocks | Needed from phase |
|---|---|---|
| `LLM_API_KEY` (OpenRouter) | headline extraction, page judging, drafting, reply labels, disagreement judge | 14 (sandbox fakes it before then) |
| `HUNTER_API_KEY` | contacts + email verification | 14 |
| `TAVILY_API_KEY` *(recommended; Serper is the alternative)* | funding-news search, website lookup, job-board/G2 snippets | 14 |
| Google OAuth client (ID + secret, Desktop app type, consent screen *In production* or refresh tokens die in 7 days) | send from your Gmail + read replies | 14 |
| Your email for `REDIRECT_TO`, sender name/title, approved Sprinto facts, CTA | required before any real send | 14 |

## 6. Decisions (settled 2026-12-20)

- **D1 LLM:** DeepSeek v4.1 Flash through **OpenRouter**, which is OpenAI-compatible.
  - Use a single `openai_compat` adapter with `LLM_BASE_URL=https://openrouter.ai/api/v1`, `LLM_MODEL=<exact OpenRouter id, confirm when the key arrives>` and `LLM_API_KEY`.
  - Reasoning off (BP lesson 2). If the route rejects `response_format`, retry without it.
- **D2 Certified:** an already-certified company is **not dropped**. It scores lower through the `compliance_gap` row (one framework 5, several 2, certified via a competitor's trust centre 2).
- **D3 Contacts:** strict.
  - Hunter emails only.
  - A pattern guess is kept only if Hunter's verifier returns `valid`.
  - No LinkedIn search.
- **D4 Send/replies:** academic project. The app **always** delivers to one hard-coded address: yours, set once in `outreach.env` as `REDIRECT_TO`.
  - Real-recipient sending is not built, so the `ALLOW_REAL_RECIPIENTS` / postal-address branch is dropped.
  - Guardrails still run against the intended prospect.
  - The subject is prefixed `[Demo]` and the body names the intended recipient.
  - Gmail OAuth scopes: `gmail.send` + `gmail.readonly`.
  - **Reply detection change:** sender and recipient are the same mailbox, so a "reply" is any later message in the sent thread that isn't the original. This is not BP's "from someone other than the sender" rule. To test a prospect reply, reply to the thread yourself, or from a second account. That reply's body then goes through the bounce / opt-out / classifier chain.

## 7. Defaults I'll assume unless you change them

- Autopilot is deferred to phase 15 and off by default.
- Calendar booking is out of v1.
- Time zone is IST and the daily run is at 08:00 on weekdays.
- Daily cap 10, 30-day cooldown on new outreach.
- Commands are macOS: `python3 -m venv .venv`, `source .venv/bin/activate`, `python -m pytest`.
