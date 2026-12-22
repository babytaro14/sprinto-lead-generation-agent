# Aligning the lead engine with the MU-AIAS decks (Sessions 1–5)

Written 2026-12-21. "S2 p5" means Session 2, slide 5.

## Status: built (2026-12-21), with the recommended answers to all five decisions

Drop certified companies (only on the company's own statement, never on hosting wording) · built-in CRM table · local embeddings (model2vec) · SQLite kept · follow-ups kept, switchable with `FOLLOW_UPS=off`.

| Gaps | Built in | Tests |
|---|---|---|
| 1–7 scoring, bands, stage proof, fetch cap, shortlist tie-break, contact ladder | `rubric.py`, `evidence.py`, `research.py`, `contacts.py`, `pipeline.py` | `tests/test_deck_scoring.py` |
| 8–11 model-text cut, headless fallback, per-site delays, bot-challenge stop, cost per run | `clean.py`, `fetch.py`, `llm.py`, `pipeline.run_cost` | `tests/test_deck_scoring.py` |
| 12–19 why, hook/body/CTA, filtered hybrid retrieval with floor and recency, deck score, weekly rates and tripwire, fixed rules, customer list, drafts-waiting alert | `learning/*`, `outreach/review.py`, `web.py` | `tests/test_deck_feedback.py` |
| 20–25 four tools with four-part descriptions, six-field state, Calendar, retry table, LangGraph, CRM | `booking/*` | `tests/test_deck_booking.py` (the S4 p25 checkpoint table, end to end) |
| 26–27 pitch, system map, DP1–DP7, results panel | `SYSTEM.md`, Learning → Is it working? | — |

Live check of scoring (`rescore`, cached pages): Nevis, Converge and AI Clearing were dropped as already certified, each on the company's own statement. Ellipsis Health ("compliant infrastructure") stayed in. KERNEL qualifies at 72; Ellipsis (62) and Edgecom (56) wait for review.

The booking agent is tested against a fake calendar; it needs your Google sign-in with the Calendar scopes to run for real.

**Demo Day screen (S5 p32, p35):** same eight numbered panels, order and colours, with a second model for the disagreement score (`outreach/second.py`), and an evidence page for p24 (`/evidence`).

**Session 5 (built 2026-12-22):** size rule and certification fix (`rubric.py`, `evidence.py`), automatic replies (`outreach/auto.py`), live page (`live.py`, `static/live.*`), second search pass when fewer than 3 fit (`pipeline.second_pass`), graded test report (`graded.py`). Tests: `tests/test_auto.py`, `tests/test_graded.py`. Automatic replies are tested only with simulated Gmail and a scripted model so far.

The gap list below is kept as written, for reference.

## Already matches the decks

- **Trigger, sources and output (S2 p34).**
  - A run starts on weekdays at 08:00, from funding news plus the company's own website.
  - The output is a dashboard record for each ICP-fit company: point-of-contact email, evidence and status.
- **Qualifying filters (S2 p4).** Series A–C and B2B software come first, and a pasted list of domains works end to end (S2 p29).
- **Evidence Map loop (S2 p31–36).**
  - The model extracts facts into named fields, and code (not the model) checks whether they are filled.
  - The loop reads the next page (careers, trust, pricing) when a fact is missing, stops at a cap, and flags the company for a human at the cap.
- **Cleaning (S2 p12–14).** Navigation, footers and cookie banners are stripped. Fetches are cached so a company isn't paid for twice (S2 p18). robots.txt is obeyed. There is no LinkedIn, no login and no CAPTCHA handling (S2 p6, p22–25).
- **Contacts.** Hunter.io finds them, ranked by a role ladder, from public sources only (S2 p6).
- **Human in the loop (S3 p3, p45).**
  - Each draft can be approved, edited or rejected.
  - Nothing sends without a yes, and every send goes to a test inbox (REDIRECT_TO).
- **Capture and learning (S3 p18).** Each send stores the AI draft next to the sent text with its context. Past pairs are retrieved by metadata and keyword search and fed into the next draft.
- **Disagreement score (S3 p36–37)** is measured and charted.
- **Reply reading (S4 Sequence 1).** Replies are classified as interested, not interested or no reply, and reply text is treated as untrusted (S3 p6, "Obeys strangers").

## Gaps: what the decks want that we don't have

### Session 2: discovery and qualification

| # | Deck says | We have now | Change |
|---|---|---|---|
| 1 | **Six signals, 100 points** (S2 p5): enterprise buyer pressure 25 · active compliance intent 25 · growth momentum 15 · certification gap 15 · security-sensitive buyers 10 · cloud-native stack 10 | 10 rows grouped differently, with no cloud-stack signal | Rebuild the rubric on the deck's six signals. Add a **cloud-native stack** extractor: AWS, GCP, Azure or Kubernetes in job posts or on the site. |
| 2 | **Tiers** (S2 p5): 70+ qualify and go straight to contact and draft · 40–69 flag for Growth Lead review · under 40 drop *before* contact discovery | Hot 70+ and Warm 50+; a fit at 50+ gets contact and draft | Use 70 / 40. Give 40–69 its own review queue on the dashboard; the Growth Lead can push a company on to contact lookup by hand. Hunter is never called below 40. |
| 3 | **Already certified → disqualify and stop** (S2 p36) | Certified companies only score lower (your decision D2 earlier) | **Decision needed:** follow the deck and drop them? |
| 4 | **Stage evidence** (S2 p36): any one of a named funding stage, **5+ open roles**, or an **enterprise tier on pricing**. If unanswered: qualify at a lower rank, flagged | Only a stage named in the news counts, and the other 29 headlines were skipped | Let a company whose stage isn't named through stage 1. Answer "right stage" from the careers page or pricing page, otherwise qualify it flagged. This also settles my earlier question. |
| 5 | **Loop limit: 4 fetches beyond the homepage** (S2 p34, p36) | 5 readable pages, 15 attempts, 180 s | Cap at homepage + 4. |
| 6 | **Shortlist of 10**, with funded in the last 18 months as tie-breaker (S2 p4) | Shortlist of 20, ranked by recency | Shortlist 10; break ties by funding date. |
| 7 | **Contact ladder** (S2 p6): 1 CISO / Head of Security / Head of Compliance · 2 Head of IT / Director of Infrastructure · 3 CTO / VP Engineering · 4 Founder / CEO. **Under ~50 people go straight to CTO or Founder.** Nobody on the ladder → **flag for human triage**, never a junior person | 1 compliance · 2 security · 3 CTO · 4 CEO, with a security@ inbox fallback | Merge security and compliance into rung 1, add the Head of IT / Infra rung, add the under-50 rule, and remove the inbox fallback in favour of a human-triage flag. |
| 8 | **Cleaning rules** (S2 p12, p14): drop blocks under 8 words, de-duplicate, cap ~2,000 tokens per page sent to the model | We send 12,000 characters (~3,000 tokens); no 8-word rule | Add the 8-word rule and de-duplication, and cap at ~2,000 tokens. This also cuts model cost (S2 p18). |
| 9 | **JavaScript-only pages: use a headless browser** (S2 p11, p25 step 3) | Marked as an error (ORCA, Shellapp) | Add a Playwright fallback, only when the plain fetch returns an empty shell. It adds a Chromium download (~150 MB). |
| 10 | **Slow down: delays and randomised timing** (S2 p25 step 2) | Caching only; no per-site delay | Add a polite per-host delay with jitter. |
| 11 | **Cost per run is a live answer** (S2 p18) | Search and Hunter counts only | Record model tokens and API calls per run, and show an estimated cost on the Runs page. |

### Session 3: human gate and feedback loop

| # | Deck says | We have now | Change |
|---|---|---|---|
| 12 | **A correction has three parts:** what the system produced, what the human sent, and the context, *including why* (S3 p24–25) | AI vs sent text, metadata and a reject note; **no "why" on edits** | Add a short optional "why I changed it" field when approving an edited draft. Store the trigger signal the hook used. |
| 13 | **Capture changes to hook, body and CTA as structured fields** (S3 p18) | A whole-email diff plus category reasons | Split each email into hook, body and CTA, and record which part changed and how much. |
| 14 | **Store embeds the situation; retrieval is hybrid** (S3 p18, p31–32): filter by segment, then word matcher plus meaning matcher, rerank, top 5, nothing below a score floor | Metadata score + BM25 + rank fusion; **no meaning matcher** | Add embeddings as the meaning matcher. Hard-filter by segment (stage, industry, contact role) and keep the top 5 above a floor. **Decision needed:** which embeddings provider. |
| 15 | **Store in Supabase/Neon** (S1 p24 diagram) | SQLite | **Decision needed.** SQLite does the job for one user; Postgres matches the diagram. |
| 16 | **Disagreement score** (S3 p39): approved untouched = 0, edited = share of text changed, rejected = 100; average **per segment per week**, shown only after N outputs, flagged above a level. Also read edit frequency, edit size and rejection rate (S3 p37) | A 70/30 blend of structure and LLM judge; rejection floor 60; one overall chart | Switch to the deck's formula. Show the three rates per segment per week, with a "too few emails yet" state and a tripwire flag. |
| 17 | **Favour recent corrections** (S3 p44) | No recency weighting | Add recency decay in retrieval. |
| 18 | **Fixed rules never come from past records** (S3 p39, p44), e.g. never email an existing customer | Learned style rules (approved by you) plus a suppression list; no existing-customer list | Add an existing-customers exclusion list as a hard rule. Retrieved emails become examples, not rules; I suggest keeping learned style rules only as optional, human-approved hints. |
| 19 | **Email APIs only for internal alerts** such as "drafts waiting for review" (S3 p4) | No alerts | Optional: a daily "N drafts waiting" note sent to your own inbox through Gmail. |

### Session 4: the agent that reads replies and books the meeting

This is the biggest gap. Today, "interested" only sets a `wants_call` flag, and booking is left to you.

| # | Deck says | Change |
|---|---|---|
| 20 | **Tools the model chooses between** (S4 p8–14): `send_email`, `check_calendar(date)`, `book_meeting`, `update_crm`, each described in four parts (what it does, when to use it, when not to, what it returns) | Build these as tools the model calls through the LLM's function calling, with the deck-style descriptions. |
| 21 | **State object with six fixed fields** (S4 p24–25): `reply_status`, `calendar_checked`, `times_proposed`, `reply_round`, `meeting_status`, `crm_logged` | Add a per-thread state table holding exactly these fields, read before and written after every step. |
| 22 | **Sequence 2** (S4 p5): check the Growth Lead's free slots → email 2–3 specific times → confirms → `book_meeting` (event plus invite) → `update_crm`; counter-proposes → back to the calendar, never repeating rejected times; goes silent → hand off to the Growth Lead | Google Calendar through the same OAuth, with calendar scopes added. Bookings only within 30 days (S4 p14). For the demo, invites go to REDIRECT_TO only, never to the prospect. |
| 23 | **Retry table per tool** (S4 p40–41): send_email timeout → retry, then skip · check_calendar timeout → retry up to 3 times, then escalate · update_crm down → escalate now · book_meeting bounce → abort | Encode this grid in code, with an iteration cap. |
| 24 | **Use LangGraph for Sequence 2** (S4 p43), because of loop-backs, retries with memory and linked state | We are hand-built. Build Sequence 2 as a LangGraph state graph, and keep the discovery pipeline as a plain pipeline (S4 p44). |
| 25 | **A CRM** that `update_crm` writes the outcome to | **Decision needed:** which CRM. |

### Session 1: framing (documents, not code)

| # | Deck says | Change |
|---|---|---|
| 26 | A one-line pitch ("I am building ___ for ___ so that they can ___"), a one-page system map (Trigger · Input · Context · Processing · AI · Output) with where a human steps in and what happens when it breaks, and decision points DP1–DP7 | Rewrite the README and PLAN around the pitch, the system map and DP1–DP7, and name each decision point in the code and on the dashboard. |
| 27 | "How do we know it works?" (S1 p25 item 7) and the ₹ value per week (S1 p10–11) | A Results panel: hours saved, emails sent, reply rate, meetings booked, disagreement trend. |

## Where we differ from the decks on purpose

The decks name **Dealroom, Google News RSS, Indeed and Wellfound** as sources (S2 p4, p34). We can't use them, and the decks' own rules agree:

- **Dealroom's terms forbid bots** without a paid API agreement. S2 p22–25 says to stop when the terms prohibit access.
- **Google News RSS is disallowed in its robots.txt.** We get Google News through Serper's API instead; S2 p24 says to prefer an API or provider.
- **Indeed and Wellfound came back only as wrapped links, mostly for namesakes,** in the live run. Hiring now comes from each company's own careers page and job board (Greenhouse, Lever, Ashby, Workable, Breezy), which the deck also lists.

I'll state this in the docs as a decision, with the reason.

## What we have beyond the decks (I suggest keeping all of it)

- A claim check: each sentence in a draft must cite stored evidence, and numbers must match. This guards against invented facts (S3 p6).
- Opt-out and bounce handling, a do-not-email list, a daily send cap and a 30-day cooldown.
- Day-3 and day-7 follow-ups and a polite reply to a "no". The deck ends Sequence 1 on "no reply" or "not interested"; we can keep these as optional or turn them off to match.

## Decisions for you

1. **Certified companies:** drop them, as the deck says, or keep scoring them lower as you chose before? I suggest dropping them to match the deck.
2. **CRM for `update_crm`:** a CRM table inside our app shown on the dashboard, a Google Sheet, or HubSpot's free CRM? I suggest the built-in table; it needs no new account.
3. **Embeddings** for the meaning matcher: a small local model (no key or cost, ~100 MB download) or an embeddings API? I suggest local.
4. **Database:** keep SQLite or move to Supabase/Neon Postgres? I suggest keeping SQLite unless the course grades on Postgres.
5. **Follow-ups:** keep the day-3 and day-7 follow-ups, or end on "no reply" as the deck does? I suggest keeping them, switchable.

## Suggested build order

1. Scoring: the six-signal rubric, 70/40 tiers, drop-if-certified, stage from careers or pricing, 4-fetch cap, shortlist of 10, contact ladder (gaps 1–8). The results change, so I'll rerun live and compare.
2. Scraping hygiene: 2,000-token cleaning, per-host delays, headless-browser fallback, cost per run (gaps 8–11).
3. Feedback loop: three-part corrections, hook/body/CTA capture, embeddings with hybrid retrieval, the deck's disagreement score per segment per week, existing-customer rule (gaps 12–19).
4. Gmail and Calendar OAuth together, then the Sequence 2 booking agent on LangGraph with the state object, tools, retry table and CRM (gaps 20–25). This needs your Google sign-in.
5. Docs and Results panel (gaps 26–27).
