# Lead engine (academic build)

A lead discovery and outreach agent for Sprinto (compliance automation), aligned to the four course sessions. [SYSTEM.md](SYSTEM.md) has the one-line pitch, the system map and how DP1–DP7 are answered; [ALIGNMENT.md](ALIGNMENT.md) lists each deck gap and what was built for it.

It reads funding news, researches each company's own site and job board, and scores it on the deck's six signals; every point has a quoted source. 70+ go straight to a Hunter contact and a draft whose claims are checked in code; 40–69 wait for you. You approve and send each email yourself, it learns from your edits and your reasons, and when a prospect says yes a booking agent checks your calendar, proposes times and books the meeting.

**Every email goes to your own inbox** (`REDIRECT_TO` in `outreach.env`). This build never emails a prospect.

## Run it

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
- The booking agent can book only a time it proposed and the prospect confirmed. Every time it is given is checked in code: weekday, working hours, at most 30 days out, still free just before booking. The invite's only attendee is `REDIRECT_TO`. If they ask to change a booked call, the same event is moved or cancelled, or new times are offered while the original stays booked.

## Zoho CRM (optional, off by default)

1. In Zoho's API console (api-console.zoho.in), open your Self Client and keep the Client ID and secret at hand.
2. Run `.venv/bin/python -m leadengine zoho-auth`. It prints the scope to paste into **Generate Code**, then asks for the ID, secret and code. Nothing you type is shown. The keys go to `~/.leadengine/zoho.json`, readable only by you.
3. Put `ZOHO_SYNC=on` in `outreach.env` (`all` also copies the rehearsal's fictional companies) and restart the dashboard.

Booked calls are copied after each reply check, or at once with **Copy to Zoho now** on Meetings. To stop, set `ZOHO_SYNC=off`. To disconnect fully, also delete that file and revoke the client in the API console.
