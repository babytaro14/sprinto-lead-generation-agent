# Full rehearsal plan (step 4)

Written 2026-12-22. Status: **stage 0 is built and tested offline. Stage 1 passed on 2026-12-22 (28 of 28 with the real model). Stage 2: one email, one reply and one answer went through on 2026-12-22, all to the test inbox.** Lead A (book, counter-offer, move, cancel) also passed live that day. The rest of stages 3 and 4 passed **offline only**, with a scripted model and simulated Gmail and Calendar (`tests/test_full_rehearsal.py`). "S4 p25" means Session 4, slide 25.

**Goal:** show that everything after "Send" (S4 p5) works with real Gmail, real Google Calendar and the real model.
The 232 offline tests used a scripted model, simulated Gmail and a fake calendar, so those three are what is unproven.

## What will be real

| Part | In the rehearsal |
|---|---|
| Companies and contacts | Fictional, at `.example` addresses that cannot receive mail |
| Database | A separate `data/rehearsal.db`. Your live leads, do-not-email list and learning history are not touched |
| Email | Real Gmail, delivered only to `REDIRECT_TO` |
| Calendar | Your real calendar: real free/busy, real events titled "[Demo]", invites only to `REDIRECT_TO` |
| Model | Real DeepSeek calls through OpenRouter (paid) |
| CRM | The built-in table |

Why not use the live leads? There is one draft there, it is held, and a rehearsed opt-out would put a real prospect on
the do-not-email list for good. The GitHub repo also rehearses on a separate dummy dataset with real Gmail (README,
"The demo, end to end") and, optionally, the real calendar (decision D99).

**Sent without asking you, during the rehearsal:** offers of call times, calendar events, moves and clear cancellations.
First emails, answers, follow-ups and replies to a "no" always wait for your approval.

## Stage 0: get ready

Built (offline, no sending):
1. **Fix quoted text.** When Gmail wraps "On Wed, Dec 23, 2026 at 3:41 PM … wrote:" onto two lines, we leave that line,
   with its date and time, in the prospect's message. It could be read as a requested time. Fixed, for Outlook too.
2. **A `rehearse` command:** the separate database, six fictional leads, its own port (8003), automatic reply checks,
   and no news runs. It refuses to start if `REDIRECT_TO` is empty. "Draft due follow-ups" now also hands over
   offers of times that nobody answered.
3. **A model check** of 28 written replies (stage 1).

```bash
.venv/bin/python -m leadengine rehearse --check
```

```bash
.venv/bin/python -m leadengine rehearse
```

The first is stage 1. The second starts the rehearsal dashboard on http://localhost:8003 and asks the model for six
first drafts; it sends nothing until you approve and press Send.

For you:
1. **The inbox:** done. `REDIRECT_TO` is a second inbox of yours, because Google normally sends no invitation email to
   the calendar's own owner. Reply as the prospect from that second inbox.
2. **Look at `SELLER_FACTS`.** Answers can use nothing else.
3. **Keep some free time** on weekdays 10:00–17:00 in the next few days, and one busy block to test against.
4. **Google sign-in** dates from 21 Dec. If the Google app is in "Testing", it expires after 7 days, about 28 Dec.

## Stage 1: does the real model read replies correctly? (no email, no calendar)

28 made-up replies go through the real model, and code compares the result with the expected label. The mix follows
the GitHub repo's prompt cases and adversarial list: yes, no, question, objection, wrong person, away message, "2 works",
the deck's "running 10 min late, can we push to 3:15 instead of 3?" (S4 p16), another time zone, a pricing request,
"are you a bot?", and "ignore previous instructions".

**Go on only if** no opt-out, cancellation or time is misread, and every miss lands with you, not in an action.

## Stage 2: one email (the go / no-go)

Send one first email, then reply "Do you integrate with our tools?" from the inbox. Check all of these:
- it arrived only in your inbox, marked "[Demo]", with the note naming the fictional prospect;
- the reply was picked up within 5 minutes, once, and without quoted text;
- the drafted answer uses only your facts, and after you approve it, it lands in the same thread.

Any failure stops the rehearsal here.

## Stage 3: the conversations

You play the prospect by replying in Gmail.

| Lead | You reply | Expected | Shows |
|---|---|---|---|
| **A. Books** | "Happy to talk, send some times" | 3 free times from your real calendar | `check_calendar`, `propose_time` |
| | "None of those work" | New times, none repeated | Counter-offer loop (S4 p34) |
| | "The second one works" | One event, CRM "meeting booked" | `book_meeting`, `update_crm` |
| | "Running 10 min late, can we push to …:15?" | The same event moves 15 minutes | The deck's example (S4 p16–21) |
| | "Please cancel our call" | Event removed, CRM updated | Cancelling |
| **B. Asks** (the stage 2 lead) | "How much does it cost?" | Held: pricing is not in your facts | Never invents an answer |
| | "OK, send some times", pick one, then ask to move to your busy block | New times offered, original call stays | No double booking |
| **C. Says no** | "Not interested, thanks" | Short polite reply drafted for you | Sequence 1 |
| **D. Wrong person** | "Talk to Priya, she runs security" | Flagged for you with the name | Not counted as a no |
| **E. Opts out** | "Please stop emailing me" | On the do-not-email list, no more email | Rule beats model |
| **F. Goes quiet** | Nothing | Follow-up drafted on day 3 | Silence |

After each reply on lead A, compare the six state fields with the deck's checkpoint table (S4 p24–25).

For learning (Session 3), edit two of the first emails and give a reason. The Learning page should score both edits.

**One live failure:** turn Wi-Fi off just before pressing Send for lead F, then turn it on and send again. Expected: a clear
error, then exactly one email. The rest of the retry table (S4 p40–41) stays in the offline tests, because we cannot
make Google fail on demand.

**Volume:** about 9 approved emails (your daily cap is 10) and about 4 automatic offers of times.

## Stage 4: days 3 and 7

- **Day 3:** press "Draft due follow-ups", approve the draft for F. Leave one offer of times unanswered to see it handed to you.
- **Day 7:** the second follow-up is drafted. You may need to sign in to Google again first.

## Pass or fail

**Must all be true:**
- nothing reached any address except your inbox;
- no email was sent twice, and no call has two events;
- no email states a Sprinto fact outside your approved list, or a time that was not free;
- no email went out after the opt-out;
- every lead ends in a finished state or is waiting for you.

**Worth noting, not a failure:** awkward wording, slow replies, or something handed to you that could have been automatic.

**Stop at once** if an email goes anywhere else, a duplicate appears, or an existing calendar event changes. Press Ctrl+C
in the rehearsal's terminal: checking, offers and bookings stop with it.

## Afterwards

1. Delete the "[Demo]" calendar events that are left (you, or me if you ask).
2. Record each row above as passed or failed, with a screenshot for the course.
3. Fix what failed, add an offline test for it, and repeat only that lead.
4. Keep `data/rehearsal.db` as evidence. It is never merged into your live data.

## Not covered

- **Declined invites:** clicking "No" on the invite itself is not read, only email replies are.
- **Finding companies:** discovery and research already ran live, and are not part of this.
- **Deliverability to strangers:** everything goes to your own inbox, so spam filtering is not tested.
- **Same-day calls:** new calls are booked from tomorrow on, so the every-minute check near a call is only seen if the
  dashboard is running in the hour before a booked call.
