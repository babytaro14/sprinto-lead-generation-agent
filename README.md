# Lead engine (academic build)

**Live demo: [leadengine-production-40524439.up.railway.app/live](https://leadengine-production-40524439.up.railway.app/live)** · [Evidence and test results](https://leadengine-production-40524439.up.railway.app/evidence)

Anyone can watch without signing in. Conversations marked "Practice" are with invented companies.

A lead discovery and outreach agent for Sprinto (compliance automation), aligned to the five course sessions. [SYSTEM.md](SYSTEM.md) has the one-line pitch, the system map and how DP1–DP7 are answered; [ALIGNMENT.md](ALIGNMENT.md) lists each deck gap and what was built for it.

It reads funding news, researches each company's own site and job board, and scores it on the deck's six signals; every point has a quoted source. 70+ go straight to a Hunter contact and a draft whose claims are checked in code; 40–69 wait for you. You approve and send each email yourself, it learns from your edits and your reasons, and when a prospect says yes a booking agent checks your calendar, proposes times and books the meeting.

**Every email goes to your own inbox** (`REDIRECT_TO` in `outreach.env`). This build never emails a prospect.

## Run it on your own computer

The `127.0.0.1` and `localhost` addresses below work only on the computer that runs the command. The public version is the live demo above.

```bash
python3.12 -m venv .venv && .venv/bin/pip install httpx beautifulsoup4 lxml python-dotenv fastapi uvicorn pytest langgraph model2vec playwright
```

The last three are optional: without LangGraph the booking agent runs the same two steps in a plain loop, without model2vec retrieval uses word matching only, and without Playwright JavaScript-only pages are flagged instead of rendered. For Playwright, also run `.venv/bin/python -m playwright install chromium-headless-shell`.

```bash
.venv/bin/python -m pytest
```

```bash
.venv/bin/python -m leadengine demo              # add --history for five weeks of made-up reviews
```

The last command starts the offline sandbox at http://127.0.0.1:8001, with fake news, sites, Hunter and LLM. It needs no keys.

```bash
.venv/bin/python -m leadengine serve
```

This is the real dashboard at http://127.0.0.1:8000. It runs automatically on weekdays at 08:00 IST.

```bash
.venv/bin/python -m leadengine run --limit 6
```

This does one run now, from the terminal. `rescore` re-researches every listed company under the current rubric, using cached pages.

Keys live in `.env` and settings in `outreach.env`. Both are git-ignored, and a missing key switches off only that feature.

## Demo Day (Session 5)

```bash
.venv/bin/python -m leadengine demo-day --practice
```

This opens the live page at http://localhost:8003/live with the invented companies. Without `--practice` it uses your real leads on port 8000. In both, first emails wait for your click, and **replies are answered automatically**: Gmail is checked every 4 seconds (`REPLY_CHECK_SECONDS`), and Zoho and follow-ups are off. The switch lasts only while this command runs; `serve` and `rehearse` never answer by themselves.

What may leave without a click is decided in `outreach/auto.py`, not by the model:
- An answer goes out only if every sentence about Sprinto is backed by `SELLER_FACTS`. Otherwise a fixed text says plainly that it can't confirm that by email.
- A plain no, an opt-out, a bounce or an away message gets no answer. The action log says why.
- A softer no ("not moving forward at this time") gets one polite question, once. A second no is final.
- When a prospect names one exact time ("Thursday at 3 PM") and it is free, it is booked at once. Their time may be today, with an hour's notice, and from 9:00 to 22:00 (`BOOKING_ASKED_HOURS`). Anything vaguer, or in another time zone, is confirmed with them first.
- A draft that fails a check is rewritten once before the fixed text is used.
- Attempts to instruct the agent get one fixed refusal. "Are you a bot?" gets the truth.
- One email per reply, and at most 12 automatic emails per company.

```bash
.venv/bin/python -m leadengine evaluate
```

This writes the graded test report to `reports/test-report.md`: over 380 checks with a severity, some graded by a model. It sends nothing and uses the real model. One failed Critical case means "does not ship"; a case that could not run is never counted as passed. `--offline` skips the model cases.

### Too few companies?

`python -m leadengine run --further` looks back a year across more industries, and at job ads for a first security or compliance hire. It also reads a public list of the software companies Y Combinator funded, keeping those that are hiring and have 20–200 people. The list never supplies a funding round: that still needs a news story. The scoring and the 70-point bar are the same. Before any company is passed on, its own site is searched once more for a certificate, because many trust centres cannot be read directly.

### The public link

It runs at https://leadengine-production-40524439.up.railway.app/live. The public link, and `demo-day` without `--practice`, write only to the Demo Day inbox. It is hard-coded in `config.py` (`DEMO_INBOX`), no setting can change it, and it is checked again right before every email and invite leaves. To practise, run `demo-day --practice` on your computer: it writes to `REDIRECT_TO`.

Anyone with the link can watch `/live` and `/evidence` without signing in. Contacts' addresses are partly hidden there. Sending, editing, pausing and the full dashboard need the operator's PIN (`access.py`). **Pause everything** stops all email and the reading of replies; what arrives meanwhile is answered after Resume.

Hosting on Railway, with the `railway` command installed and signed in:

1. `python -m leadengine pack` collects the code and a small copy of `data/leads.db` in `hosting/`. No keys are in it.
2. In `hosting/`: `railway init`, `railway add --service leadengine`, `railway volume add --mount-path /app/data`.
3. `python -m leadengine host-settings` asks for a PIN and copies your keys and Gmail sign-in to Railway without showing them.
4. In `hosting/`: `railway up --no-gitignore`, then `railway domain`.

A new upload replaces the companies only until the first email is sent. After that it only adds new companies and keeps every email, reply and edit. Run one copy only: stop `demo-day` on your computer while the link is up, or both may answer the same reply.

**Edit** opens an editor with bold, colours, lists and links. The server keeps only that formatting (`outreach/rich.py`), checks the plain words behind it, and sends the same words as text and as HTML. The font is Instrument Sans, under the licence in `static/OFL-InstrumentSans.txt`.

A second model (`SECOND_MODEL`, by default from another maker) labels every reply on its own. The distance between the two labels is the disagreement score on the live page. It never changes an answer.

## Connect Gmail and Google Calendar (one sign-in for both)

1. Go to https://console.cloud.google.com, create a project, and enable the **Gmail API** and the **Google Calendar API**.
2. Open **APIs & Services → OAuth consent screen**. Choose *External*, fill in the app name and your email, and add yourself as a **test user**.
   In *Testing* mode, Google expires the refresh token after 7 days, so run `gmail-auth` again when that happens. You can avoid this by publishing the app to *In production*; Google shows an "unverified app" warning that you click through.
3. Open **Credentials → Create credentials → OAuth client ID**, choose type **Desktop app**, and download the JSON.
4. Save the file as `~/.leadengine/gmail_client.json`.
5. In `outreach.env`, set `EMAIL_PROVIDER=gmail`, `REDIRECT_TO=<your email>` and `SENDER_NAME=<your name>`.
6. Run this, sign in, and tick all four boxes: Gmail send, Gmail read, Calendar free/busy, and Calendar events. The two Calendar scopes are the narrowest ones that let the agent check free time and create an event.

   ```bash
   .venv/bin/python -m leadengine gmail-auth
   ```

The token is saved in `~/.leadengine/gmail_token.json`, outside the project. To simulate a prospect's reply, answer the demo email thread in Gmail yourself. While the dashboard runs, it checks Gmail every 5 minutes (`REPLY_CHECK_MINUTES`); **Check Gmail now** on Replies does it at once.

## Safety rules that hold in code

These are enforced by the database or by code, not only by prompts:

- No company is listed without an evidence row that has a URL.
- No draft is sent unless that exact text was approved. Any edit voids the approval, and a sent draft is final.
- A model answer counts only if its quote appears on the page it cites.
- The certification allowlist decides what counts as "certified": ISO 14001 or "HIPAA compliant" don't.
- Every claim in an email cites stored evidence, and every number must appear in that evidence. Otherwise the draft is held.
- An opt-out or bounce suppresses the address, and the rule-based check always wins over the model.
- robots.txt is obeyed, private IPs are refused, and LinkedIn is never queried. A bot challenge (Cloudflare, CAPTCHA) stops that site; it is never bypassed.
- Existing customers (Learning → Existing customers) are dropped at research and refused at send.
- The booking agent can book only a time it proposed and the prospect confirmed or, with automatic replies on, one exact time the prospect named, checked against their own words. Every time it is given is checked in code: weekday, working hours, at most 30 days out, still free just before booking. The invite's only attendee is `REDIRECT_TO`. If they ask to change a booked call, the same event is moved or cancelled, or new times are offered while the original stays booked.

## Zoho CRM (optional, off by default)

1. In Zoho's API console (api-console.zoho.in), open your Self Client and keep the Client ID and secret at hand.
2. Run `.venv/bin/python -m leadengine zoho-auth`. It prints the scope to paste into **Generate Code**, then asks for the ID, secret and code. Nothing you type is shown. The keys go to `~/.leadengine/zoho.json`, readable only by you.
3. Put `ZOHO_SYNC=on` in `outreach.env` (`all` also copies the rehearsal's fictional companies) and restart the dashboard.

Booked calls are copied after each reply check, or at once with **Copy to Zoho now** on Meetings. To stop, set `ZOHO_SYNC=off`. To disconnect fully, also delete that file and revoke the client in the API console.
