"""From the live rehearsal: "None of these work for me" got the same days 15 minutes later, the words
"those don't work on my side", and seven identical calendar checks."""
from datetime import datetime, timedelta

import pytest

from leadengine import config, llm
from leadengine.booking import calendar as cal
from tests.test_deck_booking import sent, states  # noqa: F401

NOW = datetime(2026, 12, 22, 17, 30)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setenv("MEETING_MINUTES", "15")
    monkeypatch.setenv("BOOKING_HOURS", "10-17")
    monkeypatch.setattr(cal, "clock", lambda: NOW.replace(tzinfo=cal.local_tz()))


def mins(iso):
    t = cal.parse_time(iso)
    return t.hour * 60 + t.minute


def last_email(conn):
    return conn.execute("SELECT body FROM booking_message ORDER BY id DESC LIMIT 1").fetchone()[0]


def test_new_times_are_well_away_from_the_ones_turned_down():
    fake, rejected = cal.reset_fake(), set()
    for _ in range(3):
        offer = cal.next_free(fake, rejected)
        assert len({t[:10] for t in offer}) == 3 and offer == sorted(offer)
        assert len({mins(t) for t in offer}) == 3                       # different times of day, not 10:00 three times
        assert all(mins(t) % 30 == 0 for t in offer)
        if rejected:
            assert min(abs(mins(t) - mins(r)) for t in offer for r in rejected) >= 30
        rejected |= set(offer)


def test_a_taken_time_gets_the_nearest_free_ones():
    want = NOW.replace(tzinfo=cal.local_tz(), day=24, hour=15, minute=0)
    fake = cal.reset_fake([(want, want + timedelta(minutes=30))])
    offer = [cal.parse_time(t) for t in cal.next_free(fake, set(), near=want)]
    assert [(t.day, t.hour, t.minute) for t in offer] == [(24, 14, 45), (28, 15, 0), (29, 15, 0)]     # never the 25th


def test_the_live_conversation_again(conn, sent, monkeypatch):  # noqa: F811
    asked = []

    def stubborn(prompt, tools, **k):                                    # always checks again if it is allowed to
        names = [t["function"]["name"] for t in tools]
        asked.append(names)
        return ("check_calendar", {"times": []}) if "check_calendar" in names else (None, None)
    monkeypatch.setattr(config, "llm_enabled", lambda: True)
    monkeypatch.setattr(llm, "ask_tools", stubborn)
    from leadengine.booking import agent
    agent.start(conn, sent, "Happy to talk, send some times.")
    first = states(conn, sent)[1][-1][1]["times_proposed"]
    agent.on_reply(conn, sent, "booking_reply", "None of these work for me")
    b, ev = states(conn, sent)
    assert [s for s, _ in ev[3:]] == ["reply", "counter_proposal", "check_calendar", "propose_time"]
    assert b["status"] == "waiting" and not set(first) & set(ev[-1][1]["times_proposed"])
    body = last_email(conn)
    assert "on my side" not in body and "Would one of these suit you better?" in body


def test_wording_when_their_own_time_is_taken_or_free(conn, sent, monkeypatch):  # noqa: F811
    from leadengine.booking import agent
    tz = cal.local_tz()
    busy, free = datetime(2026, 12, 24, 15, 0, tzinfo=tz), datetime(2026, 12, 28, 11, 0, tzinfo=tz)
    cal.reset_fake([(busy, busy + timedelta(minutes=30))])
    calls = [("check_calendar", {"times": [busy.isoformat()]}), (None, None),
             ("check_calendar", {"times": [free.isoformat(), (free + timedelta(hours=2)).isoformat()]}), (None, None),
             ("check_calendar", {"times": []}), (None, None)]
    monkeypatch.setattr(config, "llm_enabled", lambda: True)
    monkeypatch.setattr(llm, "ask_tools", lambda *a, **k: calls.pop(0))
    agent.start(conn, sent, "Thursday at 3?")
    assert "already booked on Thu 24 Dec, 15:00" in last_email(conn)
    agent.on_reply(conn, sent, "booking_reply", "Monday at 11 or 1 instead?")
    assert "these work on my side" in last_email(conn)
    agent.on_reply(conn, sent, "booking_reply", "No, none of those now")
    assert "No problem, thanks for letting me know" in last_email(conn)      # earlier wording is not reused


def test_no_free_time_goes_to_a_person(conn, sent, monkeypatch):  # noqa: F811
    from leadengine.booking import agent
    start = NOW.replace(tzinfo=cal.local_tz())
    cal.reset_fake([(start, start + timedelta(days=60))])
    agent.start(conn, sent, "Send some times")
    b, _ = states(conn, sent)
    assert b["status"] == "escalated" and b["note"] == "no free time to offer"
    assert conn.execute("SELECT COUNT(*) FROM booking_message").fetchone()[0] == 0


def test_the_crm_note_names_the_real_time_whatever_the_model_says(conn, sent):  # noqa: F811
    from leadengine.booking import agent, tools as T
    agent.start(conn, sent, "Send some times")
    b, _ = states(conn, sent)
    state = agent.load(conn, b["id"])[1]
    T.book_meeting(conn, b, state, {"start": state["times_proposed"][1]})
    T.update_crm(conn, b, state, {"outcome": "meeting_booked", "note": "slot 2026-12-23 16:30 IST"})
    r = conn.execute("SELECT notes, meeting_at FROM crm_record").fetchone()
    assert r["notes"] == f"Call booked for {cal.fmt(r['meeting_at'])}." and r["meeting_at"] == state["times_proposed"][1]
