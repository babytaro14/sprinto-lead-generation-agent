# The system, on one page

**I am building** a lead engine **for** Sprinto's Growth Lead **so that they can** start each weekday with a short list of newly funded B2B companies that need SOC 2 or ISO 27001, each with a cited reason and a ready draft, and turn the yeses into booked meetings without doing the research or the back-and-forth themselves.

## The map (S1 p17)

| Box | In this build |
|---|---|
| **Trigger** | Weekdays at 08:00 (`scheduler.py`), **Run now** on the dashboard, a pasted list of websites, a new reply in Gmail (checked every `REPLY_CHECK_MINUTES`, 5 by default, while the dashboard runs). |
| **Input** | Funding news: 15 RSS feeds, Tavily news, Google News via the Serper API, and roundup posts. Then each company's own site and its job board (Greenhouse, Lever, Ashby, Workable, Breezy), plus Hunter for the contact. |
| **Context** | The six-signal rubric (`rubric.py`), the contact ladder, approved Sprinto facts (`SELLER_FACTS`), approved style rules, past corrections in the same stage and for the same recipient type, the customer and do-not-email lists. |
| **Processing** (plain code) | Fetching that obeys robots.txt, with per-site delays. Cleaning. Rule extractors. The quote-on-page check. Scoring and the 70/40 bands. The fetch cap (homepage + 4). Ranking. The claim check. The send guardrails. The booking state, edges and retry table. The disagreement score. |
| **AI** (needs judgment or writing) | Reading pages for evidence (each answer must quote the page). Writing the email. Reading a reply. Choosing the next booking tool by function calling. Proposing style rules. |
| **Output** | A ranked shortlist with evidence, drafts in the review queue, emails and invites to your own inbox, CRM rows, and the learning and results panels. |

**Where a human steps in:**
- approving each email's exact text;
- reviewing every 40–69 lead before any contact lookup;
- unclear replies;
- every answer to a question: you approve it, and write the part the approved facts do not cover;
- booking hand-offs (silence, three counter-offers, calendar trouble);
- booked calls: running late, questions, unclear or time-zone-dependent requests, and a fourth change;
- approving style rules;
- the customer list.

**When it breaks:**
- A source or key that fails switches off that feature for the run and is logged.
- A page that is blocked, disallowed or shows a bot challenge stops that company; it is flagged, never bypassed.
- A model answer that fails its check is dropped, and the rule-based answer stands.
- Booking tools follow the retry table (Meetings page).
- Every run's log and cost is on the Runs page.

## The seven open questions (S1 p25)

| | Question | Answered by | Where to see it |
|---|---|---|---|
| **DP1** | Which companies fit? | Stage 1 news filter (Series A–C, B2B, named round or other proof) and the six-signal rubric, scoring 0–100. The automatic drops are: not B2B, a competitor, a Sprinto customer, the company's own certification. | Leads, Rubric |
| **DP2** | Do we know enough? | The Evidence Map, checked in code (`evidence.missing_signals`): compliance, hiring, enterprise focus, B2B, stage. Each answer is a stored quote with its URL. | Leads → a company → Evidence by signal |
| **DP3** | When do we stop trying? | The homepage plus at most 4 more fetches, and 180 s. Then the company is flagged for you. Under 40 it is dropped before any Hunter call; 40–69 waits for you. | Leads → Needs review, Runs |
| **DP4** | Which edits matter? | Score per email: 0 if approved untouched, otherwise the share changed, 100 if rejected. Each correction is stored as before, after and why, split into hook, body and CTA. The past five that are closest in meaning, from the same stage and recipient type, feed the next draft. | Review (why box), Learning |
| **DP5** | Is that a yes? | Reply classifier: interested, not interested, question, out of office, wrong person, opt-out, bounce. A rule-based opt-out or bounce check always wins over the model, and unclear and wrong-person replies go to you, with the colleague they named. A question gets a draft answer from `SELLER_FACTS` only; what those do not cover is held for you to write. You approve and send every answer. | Replies |
| **DP6** | Did they agree on a time? | The booking agent. Its state fields are `reply_status`, `calendar_checked`, `times_proposed`, `reply_round`, `meeting_status` and `crm_logged`. It may book only a time that was proposed and then confirmed. After booking, `booking/change.py` moves or cancels the same event when the prospect asks; a time it cannot match to their own words goes to you. | Meetings |
| **DP7** | How do we know it works? | The funnel from companies found to meetings booked, reply and meeting rates, cost per run and per meeting, and the weekly disagreement score with its alert level. | Learning → Is it working?, Runs |

## Where this differs from the decks, on purpose

- **Dealroom.** Not used: its terms forbid automated access without a paid API agreement.
- **Google News RSS.** Not used: robots.txt disallows it. The same news comes through the Serper API instead.
- **Indeed and Wellfound.** Not used: search returned only Google redirect links, mostly to companies with similar names. Hiring evidence comes from each company's own careers page and job board.
- **Database.** SQLite instead of Supabase/Neon, because the build runs on one machine.
- **CRM.** A built-in table instead of HubSpot or a sheet. `update_crm` is the only writer.
- **Zoho CRM (optional, off by default).** `zoho.py` copies that table to Zoho after each reply check: one Lead per company, one Meeting per booked call, updated when the call moves or is cancelled. The built-in table stays the record, so a Zoho failure never blocks a booking. The Lead's address is a tagged version of `REDIRECT_TO`, never the prospect's; Meetings have no participants; workflow rules are not triggered. If Zoho's answer to a new Meeting is lost, it waits for you instead of making a second one. Tested only against a practice Zoho so far. Two things Zoho's docs leave open: linking a Meeting to a Lead, and the required venue field. Both have a fallback.
- **Timeline.** Leads → a company → Timeline: everything that happened, in order, read from the existing records.
- **Simulated history.** `python -m leadengine demo --history` adds 50 made-up reviews over five weeks, scripted to need fewer edits. Sandbox only, and labelled on the Learning page. It shows the page, not real learning.
- **Embeddings.** A small local model instead of an API: `minishlab/potion-base-8M` through model2vec, with no key and no cost.
- **Sending.** The agent's scheduling emails go out without per-email approval. This is safe because they are a fixed template listing only times, and still go through the do-not-email list, the redirect to your inbox and the audit log. Every email with written content still needs your approval of its exact text, except on Demo Day.
- **Public link.** `access.py` lets visitors watch and nothing else; `attempts.deliver` is the one place every email passes, so the pause is checked there. `hosting.py` packs the upload and copies settings.
- **Second reader.** `outreach/second.py` runs after the answers are out. It measures; it never changes a label or an email.
- **Demo Day.** `demo-day` answers replies without approval, because Session 5 asks for it. What may leave is decided in `outreach/auto.py`; first emails still need you.
- **Company size.** The deck's band is 50–200 employees. 20–500 is accepted with a note, anything further is dropped, and only when the company states its own size. An unknown size never drops a company. The three growth points for size are separate: they go to any company of 10–1,000 people.
