"""Changes to a booked call (S4 p16-21). A fake calendar and a fixed clock; the model's reading is scripted, so these
tests are about what the code accepts, does and refuses."""
import json
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from leadengine import db, fetch, llm, scheduler, web
from leadengine.booking import agent, calendar as cal, change
from leadengine.outreach import drafter, guardrails, replies, review, sending

TZ = "+05:30"
CALL = f"2027-01-14T15:00:00{TZ}"                      # a Thursday, 3 pm


def at(s):
    return cal.parse_time(s + TZ)


@pytest.fixture()
def booked(conn, listed, monkeypatch):
    """Acme has a call on Thursday 14 January 2027 at 15:00; it is Wednesday the 13th, 10:00."""
    monkeypatch.setenv("REDIRECT_TO", "me@inbox.example")
    monkeypatch.setattr(cal, "clock", lambda: at("2027-01-13T10:00"))
    fake = cal.reset_fake()
    did = drafter.create_draft(conn, listed)
    d = review.get(conn, did)
    review.approve(conn, did, d["subject"], d["body"])
    conn.execute("UPDATE draft SET held_reason=NULL WHERE id=?", (did,))
    assert sending.send_draft(conn, did, learn_async=False)["ok"]
    start = cal.parse_time(CALL)
    fake.insert(start, start + timedelta(minutes=30), "[Demo] Sprinto intro", "", "me@inbox.example", event_id="ev1")
    s = db.one(conn.execute("SELECT * FROM send"))
    state = {**agent.new_state(), "meeting_status": "confirmed", "crm_logged": True, "calendar_checked": True,
             "confirmed_time": CALL, "event_id": "ev1"}
    conn.execute("INSERT INTO booking(company_id, contact_id, send_id, state_json, status) VALUES (?,?,?,?,'done')",
                 (listed, s["contact_id"], s["id"], json.dumps(state)))
    conn.execute("INSERT INTO crm_record(company_id, stage, meeting_at, event_id) VALUES (?,'meeting_booked',?,'ev1')",
                 (listed, CALL))
    conn.commit()
    return listed


@pytest.fixture()
def say(conn, booked, monkeypatch):
    """say(text, kind=..., new_time=...) -> the change row. The rest of the model stays the sandbox's."""
    real = llm.ask_json

    def go(text, **reading):
        def ask(prompt, **k):
            return (reading or None) if prompt.startswith("TASK: booked_change") else real(prompt, **k)
        monkeypatch.setattr(llm, "ask_json", ask)
        rid = replies.record_reply(conn, booked, text)
        return db.one(conn.execute("SELECT c.*, r.resolved, r.detail FROM reply r LEFT JOIN booking_change c "
                                   "ON c.reply_id=r.id WHERE r.id=?", (rid,)))
    return go


def event():
    return cal.get_calendar().events


def crm(conn):
    return db.one(conn.execute("SELECT * FROM crm_record"))


def mails(conn):
    return [r["body"] for r in conn.execute("SELECT body FROM booking_message ORDER BY id")]


def needs_human(conn, cid):
    return "needs_human" in db.company_flags(db.get_company(conn, cid))


# ---- the deck's example ---------------------------------------------------------------------------------------

def test_deck_example_moves_the_same_event(conn, booked, say, monkeypatch):
    monkeypatch.setattr(cal, "clock", lambda: at("2027-01-14T14:55"))
    c = say("Hey, running 10 min late, can we push to 3:15 instead of 3?", kind="move",
            new_time=f"2027-01-14T15:15:00{TZ}", time_words="push to 3:15 instead of 3", late_minutes=10)
    assert c["decision"] == "moved" and c["resolved"] == 1
    assert (c["original_start"], c["new_start"]) == (CALL, f"2027-01-14T15:15:00{TZ}")
    ev, = event()                                      # still one event, the same one, still 30 minutes
    assert ev["id"] == "ev1" and ev["start"] == at("2027-01-14T15:15") and ev["end"] == at("2027-01-14T15:45")
    assert ev["attendees"] == ["me@inbox.example"]
    assert crm(conn)["meeting_at"] == f"2027-01-14T15:15:00{TZ}" and crm(conn)["stage"] == "meeting_booked"
    assert mails(conn) == [] and not needs_human(conn, booked)
    assert conn.execute("SELECT COUNT(*) FROM draft WHERE kind='case_study'").fetchone()[0] == 0


@pytest.mark.parametrize("text,reading,want", [
    ("Could we do Friday at 11am?", dict(new_time=f"2027-01-15T11:00:00{TZ}", time_words="Friday at 11am"), "2027-01-15T11:00"),
    ("Same time tomorrow + a day, so 15 Jan at 3?", dict(new_time=f"2027-01-15T15:00:00{TZ}", time_words="15 Jan at 3"), "2027-01-15T15:00"),
    ("Can we push it by half an hour?", dict(shift_minutes=30, time_words="push it by half an hour"), "2027-01-14T15:30"),
    ("Any chance of an hour earlier?", dict(shift_minutes=-60, time_words="an hour earlier"), "2027-01-14T14:00"),
])
def test_moves_that_match_their_words(say, text, reading, want):
    assert say(text, kind="move", **reading)["decision"] == "moved"
    assert event()[0]["start"] == at(want)


@pytest.mark.parametrize("text,reading", [
    ("Can we push to 3:15?", dict(new_time=f"2027-01-14T16:15:00{TZ}", time_words="push to 3:15")),        # wrong hour
    ("Can we push to 3:15?", dict(new_time=f"2027-01-15T15:15:00{TZ}", time_words="push to 3:15")),        # wrong day
    ("Friday at 11 works better", dict(new_time=f"2027-01-14T11:00:00{TZ}", time_words="Friday at 11")),   # not a Friday
    ("Can we do next Thursday at 3?", dict(new_time=f"2027-01-21T15:00:00{TZ}", time_words="next Thursday at 3")),
    ("Can we push to 4pm EST?", dict(new_time=f"2027-01-14T16:00:00{TZ}", time_words="4pm EST")),
    ("4pm my time?", dict(new_time=f"2027-01-14T16:00:00{TZ}", time_words="4pm")),
    ("Push it a bit?", dict(new_time=f"2027-01-14T16:00:00{TZ}", time_words="push to 4")),                 # invented words
    ("Push it by 15 minutes", dict(shift_minutes=30, time_words="by 15 minutes")),
    ("15 minutes earlier?", dict(shift_minutes=15, time_words="15 minutes earlier")),
    ("Can we push to 3:15?", dict(new_time="soon", time_words="push to 3:15")),
])
def test_a_time_that_cannot_be_verified_goes_to_you(conn, booked, say, text, reading):
    c = say(text, kind="move", **reading)
    assert c["decision"] == "person" and c["resolved"] == 0 and needs_human(conn, booked)
    assert event()[0]["start"] == cal.parse_time(CALL)
    assert db.one(conn.execute("SELECT status FROM booking"))["status"] == "done"      # a clear message can still be handled


# ---- not free, or no time named ----------------------------------------------------------------------------------

def test_busy_time_gets_an_offer_and_the_original_stays(conn, booked, say):
    cal.get_calendar().busy.append((at("2027-01-14T15:30"), at("2027-01-14T16:00")))
    c = say("Can we push to 3:15?", kind="move", new_time=f"2027-01-14T15:15:00{TZ}", time_words="push to 3:15")
    assert c["decision"] == "offered" and event()[0]["start"] == cal.parse_time(CALL)
    body, = mails(conn)
    assert "doesn't work on my side" in body and "the call stays on Thu 14 Jan, 15:00" in body
    assert crm(conn)["stage"] == "meeting_booked"
    b, state = agent.load(conn, 1)
    offered = state["times_proposed"]
    say("The second one works great.")                 # the normal booking loop moves the SAME event
    assert conn.execute("SELECT COUNT(*) FROM reply WHERE resolved=0").fetchone()[0] == 0      # nothing waits for you
    ev, = event()
    assert ev["id"] == "ev1" and ev["start"].isoformat() == offered[1]
    b, state = agent.load(conn, 1)
    assert b["status"] == "done" and state["meeting_status"] == "confirmed" and state["new_time"] is None
    assert crm(conn)["meeting_at"] == offered[1]


@pytest.mark.parametrize("when", ["2027-01-14T18:00", "2027-01-14T09:00"])
def test_outside_working_hours_gets_an_offer(say, when):
    hour = "6pm" if "18" in when else "9am"
    assert say(f"Could we do {hour}?", kind="move", new_time=when + ":00" + TZ, time_words=hour)["decision"] == "offered"


def test_no_time_named_gets_an_offer(conn, say):
    assert say("I can't make it, could we do another day?", kind="move")["decision"] == "offered"
    assert "Happy to find another time" in mails(conn)[0]


def test_decline_while_choosing_never_leaves_a_silent_event(conn, booked, say):
    say("Could we do another day?", kind="move")
    say("Actually, not interested, no thanks.", kind="other")
    assert db.one(conn.execute("SELECT status FROM booking"))["status"] == "escalated"
    assert len(event()) == 1 and crm(conn)["stage"] == "meeting_booked" and needs_human(conn, booked)


def test_keep_and_cancel_while_choosing(conn, say):
    say("Could we do another day?", kind="move")
    assert say("Let's keep the original time.", kind="keep")["decision"] == "none"
    b, state = agent.load(conn, 1)
    assert b["status"] == "done" and state["meeting_status"] == "confirmed" and state["crm_logged"]
    say("Hmm, another day after all?", kind="move")
    assert say("Please cancel it.", kind="cancel")["decision"] == "cancelled" and event() == []


def test_silence_after_an_offer_keeps_the_call(conn, booked, say):
    say("Could we do another day?", kind="move")
    conn.execute("UPDATE booking_message SET at='2020-01-01T00:00:00Z'")
    assert agent.check_silence(conn, log=lambda m: None) == 1
    b, state = agent.load(conn, 1)
    assert b["status"] == "done" and state["meeting_status"] == "confirmed" and "stays on" in b["note"]
    assert crm(conn)["stage"] == "meeting_booked" and needs_human(conn, booked)


# ---- everything else ------------------------------------------------------------------------------------------------

def test_running_late_tells_you_and_changes_nothing(conn, booked, say):
    c = say("Running 10 min late, sorry!", kind="running_late", late_minutes=10)
    assert c["decision"] == "person" and "about 10 minutes late" in c["summary"]
    assert event()[0]["start"] == cal.parse_time(CALL)


def test_cancel(conn, say):
    assert say("Please cancel our call.", kind="cancel")["decision"] == "cancelled"
    assert event() == [] and crm(conn)["stage"] == "declined"


def test_cancel_needs_plain_words(say):
    assert say("I can't make it on Thursday.", kind="cancel")["decision"] == "person" and len(event()) == 1


def test_thanks_needs_nothing(conn, booked, say):
    c = say("Great, see you then!", kind="thanks")
    assert c["decision"] == "none" and c["resolved"] == 1 and not needs_human(conn, booked)


def test_question_goes_to_you_and_done_clears_it(conn, booked, say, path):
    say("What will we cover?", kind="other")
    client = TestClient(web.create_app(path, with_scheduler=False), base_url="http://127.0.0.1:8000")
    r = client.get("/api/replies").json()[0]
    assert r["detail"] == "booked_call" and "Please read this one" in r["change_summary"]
    assert client.get("/api/status").json()["unclear_replies"] == 1
    assert client.get("/api/meetings").json()["bookings"][0]["changes"][0]["decision"] == "person"
    assert client.post(f"/api/replies/{r['id']}/resolve", json={"label": "done"}).status_code == 200
    assert client.get("/api/status").json()["unclear_replies"] == 0 and not needs_human(conn, booked)


def test_model_unavailable_goes_to_you(say):
    assert say("Can we push to 3:15?")["decision"] == "person"


def test_opt_out_suppresses_and_asks_about_the_call(conn, say):
    c = say("Please unsubscribe me.", kind="other")
    assert c["decision"] == "person" and "still booked" in c["summary"] and len(event()) == 1
    assert guardrails.suppressed(conn, "ana@acme.example")


def test_missed_call_offers_a_new_event(conn, say, monkeypatch):
    monkeypatch.setattr(cal, "clock", lambda: at("2027-01-14T16:00"))
    assert say("So sorry, I missed our call.", kind="missed")["decision"] == "offered"
    assert "stays on" not in mails(conn)[0]
    say("The first one works.")
    assert [e["id"] == "ev1" for e in event()] == [True, False]


def test_moved_by_hand_is_respected(conn, say):
    cal.get_calendar().move("ev1", at("2027-01-14T16:00"), at("2027-01-14T16:30"))
    c = say("Push it by 15 minutes please", kind="move", shift_minutes=15, time_words="by 15 minutes")
    assert c["decision"] == "moved" and event()[0]["start"] == at("2027-01-14T16:15")


def test_deleted_event_goes_to_you(say):
    cal.get_calendar().cancel("ev1")
    c = say("Can we push to 3:15?", kind="move", new_time=f"2027-01-14T15:15:00{TZ}", time_words="push to 3:15")
    assert c["decision"] == "person" and event() == []


def test_change_limit(say):
    for m in (15, 30, 45):
        assert say(f"Push to 3:{m}", kind="move", new_time=f"2027-01-14T15:{m}:00{TZ}", time_words=f"3:{m}")["decision"] == "moved"
    assert say("Push to 4", kind="move", new_time=f"2027-01-14T16:00:00{TZ}", time_words="Push to 4")["decision"] == "person"


def test_calendar_down_keeps_the_call_and_tells_you(conn, say):
    ask = dict(kind="move", new_time=f"2027-01-14T15:15:00{TZ}", time_words="push to 3:15")
    fake = cal.get_calendar()
    fake.fail["move"] = [cal.Transient("timeout")] * 3
    assert say("Can we push to 3:15?", **ask)["decision"] == "person"
    b, state = agent.load(conn, 1)
    assert b["status"] == "done" and state["confirmed_time"] == CALL and state["meeting_status"] == "confirmed"
    fake.fail["get"] = [cal.Transient("timeout")]      # one hiccup is retried
    assert say("Can we push to 3:15?", **ask)["decision"] == "moved"


def test_away_message_is_not_a_change(conn, booked, say, monkeypatch):
    monkeypatch.setattr(replies, "classify", lambda t: {"classification": "out_of_office", "return_date": "2027-01-20"})
    assert say("Out of office until the 20th", kind="other")["detail"] is None


# ---- calendar provider and polling -------------------------------------------------------------------------------------

def test_google_calls(monkeypatch):
    seen, answers = [], []

    def handler(req):
        seen.append((req.method, req.url.path.split("/events")[-1], req.url.params.get("sendUpdates"),
                     json.loads(req.content or b"{}")))
        return answers.pop(0)
    monkeypatch.setattr(fetch, "_transport_override", httpx.MockTransport(handler))
    g = cal.GoogleCalendar()
    g._gmail._token = lambda: "test"
    s, e = at("2027-01-14T15:15"), at("2027-01-14T15:45")
    answers[:] = [httpx.Response(200, json={}), httpx.Response(204), httpx.Response(410), httpx.Response(404),
                  httpx.Response(200, json={"status": "cancelled"}), httpx.Response(409)]
    g.move("ev1", s, e)
    assert seen[0] == ("PATCH", "/ev1", "all", {"start": {"dateTime": s.isoformat()}, "end": {"dateTime": e.isoformat()}})
    g.cancel("ev1"), g.cancel("ev1")                   # cancelling twice is fine
    assert g.get("ev1") is None and g.get("ev1") is None
    assert g.insert(s, e, "x", "y", "me@inbox.example", event_id="abc") == "abc"      # an earlier try had worked


def test_own_event_does_not_block_its_own_move():
    fake = cal.reset_fake([(at("2027-01-14T15:00"), at("2027-01-14T16:00"))])        # ours and the next, merged by Google
    own = (at("2027-01-14T15:00"), at("2027-01-14T15:30"))
    assert cal.busy_except(fake, at("2027-01-14T15:15"), at("2027-01-14T15:45"), own)
    assert not cal.busy_except(fake, at("2027-01-14T14:45"), at("2027-01-14T15:15"), own)


def test_replies_are_checked_every_minute_near_a_call(conn, booked, path, monkeypatch):
    monkeypatch.setitem(scheduler._near, "call", False)
    monkeypatch.setitem(replies.poll_state, "error", None)
    assert scheduler.check_replies(path) and scheduler.reply_wait(0) == 300
    monkeypatch.setattr(cal, "clock", lambda: at("2027-01-14T14:20"))
    assert scheduler.check_replies(path) and scheduler.reply_wait(0) == 60 and scheduler.reply_wait(1) == 600
