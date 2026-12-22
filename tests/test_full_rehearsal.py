"""REHEARSAL.md stages 3 and 4 played offline, start to finish, through the same code as the real one: replies are read
from a simulated Gmail thread. The model's readings are scripted, so this tests the engine, not the model."""
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

from leadengine import db, llm, rehearsal
from leadengine.booking import agent, calendar as cal
from leadengine.learning import disagreement
from leadengine.outreach import drafter, replies, review, senders, sending
from tests.test_reply_reliability import gmail  # noqa: F401  (fixture)

ME = "me@second.example.org"
READS = {
    "Not interested, thanks": {"classification": "not_interested"},
    "Talk to Priya, she runs security": {"classification": "wrong_person", "referral_name": "Priya",
                                         "referral_email": "priya@invented.example"},
    "How much does it cost?": {"classification": "question"},
    "OK, send some times": {"classification": "interested"},
    "Happy to talk, send some times": {"classification": "interested"},
}


class Play:
    def __init__(self, conn, gmail, path):  # noqa: F811
        self.c, self.gmail, self.path = conn, gmail, path
        self.cal = cal.reset_fake()
        self.start = len(gmail.box)

    def one(self, sql, *a):
        return db.one(self.c.execute(sql, a))

    def cid(self, name):
        return self.one("SELECT id FROM company WHERE name=?", name)["id"]

    def draft(self, name, kind="outreach"):
        return self.one("SELECT * FROM draft WHERE company_id=? AND kind=? AND status IN ('pending','edited','approved') "
                        "ORDER BY id DESC LIMIT 1", self.cid(name), kind)

    def send(self, name, kind="outreach", text=None, why=None):
        d = self.draft(name, kind)
        if d["status"] != "approved":
            review.approve(self.c, d["id"], d["subject"], text(d["body"]) if text else d["body"], why=why)
        return sending.send_draft(self.c, d["id"], override_facts=True, learn_async=False)

    def reply(self, name, text):
        thread = self.one("SELECT thread_id FROM send WHERE company_id=? AND kind='outreach'", self.cid(name))["thread_id"]
        self.gmail.add([("From", ME)], f"{text}\n\nOn Tue, Dec 22, 2026 at 5:20 PM <x@inbox.example>\nwrote:\n\n> old "
                       "email at 4 pm, please stop emailing me", thread)
        assert replies.poll_gmail(self.c) == 1
        assert replies.poll_gmail(self.c) == 0                             # the next check finds nothing new
        return self.one("SELECT * FROM reply WHERE company_id=? ORDER BY id DESC LIMIT 1", self.cid(name))

    def flags(self, name):
        return db.company_flags(db.get_company(self.c, self.cid(name)))

    def booking(self, name):
        return agent.load(self.c, self.one("SELECT id FROM booking WHERE company_id=?", self.cid(name))["id"])

    def outbox(self):
        return [m for m in self.gmail.box[self.start:] if "SENT" in m["labelIds"]]

    def emails_to(self, name):
        thread = self.one("SELECT thread_id FROM send WHERE company_id=? AND kind='outreach'", self.cid(name))["thread_id"]
        return len([m for m in self.outbox() if m["threadId"] == thread])


@pytest.fixture()
def play(tmp_path, gmail, monkeypatch):  # noqa: F811
    for k in ("LEADENGINE_DB", "HUNTER_API_KEY", "TAVILY_API_KEY", "SERPER_API_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("REDIRECT_TO", ME)
    monkeypatch.setenv("MEETING_MINUTES", "15")
    now = datetime.now(cal.local_tz()).replace(hour=9, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(cal, "clock", lambda: now)
    real, readings = llm.ask_json, dict(READS)

    def ask(prompt, **k):
        if prompt.startswith("TASK: reply"):
            text = prompt.split("REPLY:", 1)[-1]
            return next((dict(v) for t, v in readings.items() if t in text), real(prompt, **k))
        if prompt.startswith("TASK: booked_change"):
            return readings.get("change")
        return real(prompt, **k)
    monkeypatch.setattr(llm, "ask_json", ask)
    path = rehearsal.prepare(str(tmp_path / "rehearsal.db"), log=lambda m: None)
    with db.connect(path) as c:
        p = Play(c, gmail, path)
        p.readings = readings
        yield p
        # The "must all be true" list, after every story.
        assert {senders.header(m, "To") for m in p.outbox()} <= {ME}
        keys = Counter(senders.header(m, senders.ATTEMPT_HEADER) for m in p.outbox())
        assert not keys or max(keys.values()) == 1
        assert len(p.outbox()) == c.execute("SELECT (SELECT COUNT(*) FROM send)+(SELECT COUNT(*) FROM booking_message)").fetchone()[0]
        assert all(e["attendees"] == [ME] for e in p.cal.events)


def test_says_no(play):
    assert play.send("Brackenly")["ok"]
    r = play.reply("Brackenly", "Not interested, thanks")
    assert r["classification"] == "not_interested" and play.emails_to("Brackenly") == 1      # nothing goes by itself
    assert play.send("Brackenly", "case_study")["ok"]
    assert play.emails_to("Brackenly") == 2                                                 # in the same thread
    assert replies.due_followups(play.c, today=datetime.now(timezone.utc) + timedelta(days=8)) == (0, 0)


def test_wrong_person(play):
    assert play.send("Dovetide")["ok"]
    r = play.reply("Dovetide", "Talk to Priya, she runs security")
    assert r["detail"] == "wrong_person" and not r["resolved"]
    assert "Priya" in r["referral_json"] and "invented" not in r["referral_json"]
    assert "needs_human" in play.flags("Dovetide") and play.draft("Dovetide", "case_study") is None
    assert replies.due_followups(play.c, today=datetime.now(timezone.utc) + timedelta(days=8)) == (0, 0)


def test_opts_out(play):
    assert play.send("Marlowgrid")["ok"]
    assert play.reply("Marlowgrid", "Please stop emailing me")["classification"] == "opt_out"
    assert play.one("SELECT kind FROM suppression WHERE value='sana.whitlock@marlowgrid.example'")["kind"] == "unsubscribed"
    assert play.draft("Marlowgrid", "case_study") is None
    assert replies.due_followups(play.c, today=datetime.now(timezone.utc) + timedelta(days=8)) == (0, 0)
    drafter.create_draft(play.c, play.cid("Marlowgrid"), "case_study")                      # even if someone tries
    out = play.send("Marlowgrid", "case_study")
    assert not out["ok"] and "do-not-email" in out["blocks"][0] and play.emails_to("Marlowgrid") == 1


def test_goes_quiet_with_the_wifi_off_first(play):
    play.gmail.mode = "offline"
    out = play.send("Fennimark")
    assert not out["ok"] and out["blocks"] and play.outbox() == []
    play.gmail.mode = "ok"
    assert play.send("Fennimark")["ok"] and len(play.outbox()) == 1
    day = lambda n: datetime.now(timezone.utc) + timedelta(days=n, minutes=1)  # noqa: E731
    assert replies.due_followups(play.c, today=day(2)) == (0, 0)
    assert replies.due_followups(play.c, today=day(3)) == (1, 0)
    assert replies.due_followups(play.c, today=day(3)) == (0, 0) and len(play.outbox()) == 1   # drafted once, not sent
    assert play.send("Fennimark", "follow_up_1")["ok"]
    assert replies.due_followups(play.c, today=day(7)) == (1, 0)
    assert play.send("Fennimark", "follow_up_2")["ok"] and play.emails_to("Fennimark") == 3
    assert replies.due_followups(play.c, today=day(10)) == (0, 1)
    assert db.get_company(play.c, play.cid("Fennimark"))["status"] == "cold"


def test_asks_the_price_then_books_then_wants_a_busy_time(play):
    assert play.send("Tallyfern")["ok"]
    assert play.reply("Tallyfern", "How much does it cost?")["detail"] == "question"
    held = play.draft("Tallyfern", "answer")
    assert held["held_reason"] and play.emails_to("Tallyfern") == 1
    review.reject(play.c, held["id"], note="I will answer the price myself")
    play.reply("Tallyfern", "OK, send some times")
    play.reply("Tallyfern", "The second one works")
    b, state = play.booking("Tallyfern")
    first = cal.parse_time(state["confirmed_time"])
    assert b["status"] == "done" and len(play.cal.events) == 1
    busy = first.replace(hour=15, minute=0) if first.hour != 15 else first.replace(hour=11, minute=0)
    play.cal.busy.append((busy, busy + timedelta(hours=1)))
    words = f"{busy:%H:%M}"
    play.readings["change"] = {"kind": "move", "new_time": busy.isoformat(), "time_words": words}
    play.reply("Tallyfern", f"Can we move it to {words}?")
    b, state = play.booking("Tallyfern")
    assert b["status"] == "waiting" and busy.isoformat() not in state["times_proposed"] and state["times_proposed"]
    assert [e["start"] for e in play.cal.events] == [first]                                 # the original call stays


def test_two_edits_with_reasons_reach_learning(play):
    for name in ("Brackenly", "Dovetide"):
        assert play.send(name, text=lambda b: b.replace("Hope you're doing great! ", "").replace("I noticed", "I saw"),
                         why="no small talk")["ok"]
    rows = db.rows(play.c.execute("SELECT * FROM review_outcome"))
    assert [(r["outcome"], r["why"]) for r in rows] == [("edited", "no small talk")] * 2 and all(r["score"] > 0 for r in rows)
    assert disagreement.weekly(play.c)


def test_offered_times_left_unanswered_come_to_you(play):
    assert play.send("Quillbay")["ok"]
    play.reply("Quillbay", "Happy to talk, send some times")
    assert play.booking("Quillbay")[0]["status"] == "waiting" and play.emails_to("Quillbay") == 2
    now = datetime.now(timezone.utc)
    assert agent.check_silence(play.c, log=lambda m: None, now=now + timedelta(days=2)) == 0
    assert agent.check_silence(play.c, log=lambda m: None, now=now + timedelta(days=4)) == 1
    assert play.booking("Quillbay")[0]["status"] == "escalated" and "needs_human" in play.flags("Quillbay")
    assert play.emails_to("Quillbay") == 2 and play.cal.events == []
