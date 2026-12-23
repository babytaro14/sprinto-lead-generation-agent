"""Demo Day: times the prospect names, the soft no, one rewrite, and a quiet log."""
from datetime import datetime, timedelta

import pytest

from leadengine import live as page, llm
from leadengine.booking import calendar as cal, change
from leadengine.outreach import auto, drafter, replies, senders
from tests.test_auto import body, live, logged, say  # noqa: F401
from tests.test_full_rehearsal import play  # noqa: F401
from tests.test_reply_reliability import gmail  # noqa: F401

NOW = datetime(2026, 12, 23, 11, 0, tzinfo=cal.local_tz())          # a Wednesday
at = lambda d, h, m=0: NOW.replace(day=d, hour=h, minute=m).isoformat()  # noqa: E731


@pytest.mark.parametrize("text, read, ok", [
    ("Could we do today at 6 PM?", at(23, 18), True),
    ("Would Thursday at 3 PM work?", at(24, 15), True),
    ("None of those work. How about Monday at 4:30 PM?", at(28, 16, 30), True),
    ("Can we talk on 24 December at 15:00?", at(24, 15), True),
    ("Thursday at 3 PM doesn't work", at(24, 15), False),
    ("Thursday or Monday at 3 PM", at(24, 15), False),
    ("Maybe Thursday at 3 PM", at(24, 15), False),
    ("Thursday after 3 PM", at(24, 15), False),
    ("Thursday 3-4 PM", at(24, 16), False),
    ("Thursday at 3 PM EST?", at(24, 15), False),
    ("Thursday at 3 pm est?", at(24, 15), False),
    ("Next Thursday at 3 PM?", at(31, 15), False),
    ("Wednesday at 3 PM?", at(30, 15), False),
    ("How about 3 PM?", at(23, 15), False),                          # no day
    ("Thursday at 9?", at(24, 9), False),                            # morning or evening
    ("Would Thursday at 3 PM work?", at(24, 16), False),             # misread
    ("Would Thursday at 3 PM work?", at(28, 15), False)])
def test_only_an_exact_time_is_booked_without_asking(text, read, ok):
    assert (change.named_time(text, [read], NOW) == read) is ok


def test_longer_hours_only_for_times_they_ask_for(monkeypatch):
    t = lambda h: NOW.replace(hour=h)  # noqa: E731
    assert not cal.bookable(t(18), NOW, asked=True)[0]               # without automatic replies nothing changes
    monkeypatch.setenv("AUTO_REPLY", "on")
    assert cal.bookable(t(18), NOW, asked=True)[0] and not cal.bookable(t(18), NOW)[0]
    assert not cal.bookable(t(22), NOW, asked=True)[0] and not cal.bookable(NOW + timedelta(minutes=30), NOW, asked=True)[0]
    assert not cal.bookable(NOW.replace(day=26), NOW, asked=True)[0]
    assert all(cal.parse_time(x).day != 25 for x in cal.next_free(cal.FakeCalendar(), set(), now=NOW))


def _reads(monkeypatch, iso):
    from leadengine import config
    monkeypatch.setattr(config, "llm_enabled", lambda: True)
    monkeypatch.setattr(cal, "clock", lambda: NOW)
    monkeypatch.setattr(llm, "ask_tools", lambda p, tools, **k: ("check_calendar", {"times": [iso]}))


def test_their_time_is_booked_in_one_email(live, monkeypatch):  # noqa: F811
    live.send("Brackenly")
    _reads(monkeypatch, at(24, 19))
    r, out = say(live, "Brackenly", "Could we talk on Thursday at 7 PM?", classification="unclear")
    assert len(out) == 1 and "you're booked for Thu 24 Dec, 19:00" in body(out[0]) and len(live.cal.events) == 1
    event = live.cal.events[0]
    assert "[Demo]" not in str(event) and r["classification"] == "interested"


def test_a_busy_time_is_never_booked(live, monkeypatch):  # noqa: F811
    live.send("Brackenly")
    t = cal.parse_time(at(24, 15))
    live.cal.busy.append((t, t + timedelta(hours=1)))
    _reads(monkeypatch, at(24, 15))
    _, out = say(live, "Brackenly", "Could we talk on Thursday at 3 PM?", classification="interested")
    assert len(out) == 1 and "already booked on Thu 24 Dec, 15:00" in body(out[0]) and not live.cal.events


def test_a_soft_no_gets_one_question_and_a_second_no_gets_silence(live):  # noqa: F811
    live.send("Brackenly")
    _, out = say(live, "Brackenly", "We won't be moving forward at this time.", classification="not_interested")
    assert len(out) == 1 and auto.LAST_WORD in body(out[0]) and body(out[0]).split("--")[0].count("?") == 1
    _, out = say(live, "Brackenly", "It is not a priority right now, sorry.", classification="not_interested")
    assert not out and logged(live, "Brackenly", "auto_silent")


@pytest.mark.parametrize("text", ["Not interested at this time.", "No thanks, we already have a tool.", "Please do not follow up right now."])
def test_a_plain_no_is_final(live, text):  # noqa: F811
    live.send("Brackenly")
    assert not say(live, "Brackenly", text, classification="not_interested")[1]


def test_a_draft_that_fails_a_check_is_rewritten_once(live, monkeypatch):  # noqa: F811
    live.send("Brackenly")
    real, calls = drafter.generate, []

    def generate(conn, company, contact, kind="outreach", **k):
        g = real(conn, company, contact, kind, **k)
        calls.append(k.get("redraft"))
        return {**g, "source": "llm", "claims": [], "subject": "Re: hello", "body": "Hi Ines,\n\n" + (
            "Which tools do you use today?" if k.get("redraft") else "Sprinto cuts audit time by 90%.") + "\n\nBest,\nDemo Sender"}
    monkeypatch.setattr(drafter, "generate", generate)
    _, out = say(live, "Brackenly", "Tell me more about it?")
    assert len(calls) == 2 and "90%" in calls[1]["note"] + calls[1]["text"]
    assert len(out) == 1 and "Which tools do you use today?" in body(out[0]) and "90%" not in body(out[0])


def test_unrelated_mail_is_one_line_in_the_log(live):  # noqa: F811
    from leadengine import db
    for i in range(5):
        db.audit(live.c, "reply_unmatched", "system", None, subject=str(i))
    lines = [x["text"] for x in page.log(live.c, {}) if "fit" in x["text"]]
    assert lines == ["Got 5 emails that fit no single company: left alone"]


def test_what_the_call_covers_and_after_a_soft_no(live, monkeypatch):  # noqa: F811
    from leadengine import llm as model
    for q in ("What would the call cover?", "What does the demo look like?", "What will we go through on the call?", "Is there an agenda?"):
        assert auto.fallback([q], False, True) == auto.ON_THE_CALL
    assert auto.fallback(["What does it cost?"], False, True) != auto.ON_THE_CALL
    live.send("Brackenly")
    say(live, "Brackenly", "We won't be moving forward at this time.", classification="not_interested")
    monkeypatch.setattr(model, "ask_json", lambda p, **k: {"classification": "question", "hesitant": True} if p.startswith("TASK: reply") else None)
    live.reply("Brackenly", "Mostly timing, we are in a migration.")
    assert auto.DOUBT not in body(live.outbox()[-1]) and "just reply to this email" in body(live.outbox()[-1])
