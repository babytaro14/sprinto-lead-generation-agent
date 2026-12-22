"""Session 4 alignment: Sequence 2 against the deck's checkpoint table (S4 p25), the retry table (S4 p41),
argument checks on every tool call, and invites only to REDIRECT_TO."""
import json
from datetime import datetime, timedelta

import pytest

from leadengine import db
from leadengine.booking import agent, calendar as cal, tools as T
from leadengine.outreach import drafter, replies, review, sending


@pytest.fixture()
def sent(conn, listed, monkeypatch):
    monkeypatch.setenv("REDIRECT_TO", "me@inbox.example")
    cal.reset_fake()
    did = drafter.create_draft(conn, listed, "outreach")
    d = review.get(conn, did)
    review.approve(conn, did, d["subject"], d["body"])
    assert sending.send_draft(conn, did, learn_async=False)["ok"]
    conn.commit()
    return listed


def states(conn, cid):
    b = db.one(conn.execute("SELECT * FROM booking WHERE company_id=?", (cid,)))
    return b, [(e["step"], json.loads(e["state_json"])) for e in db.rows(conn.execute(
        "SELECT * FROM booking_event WHERE booking_id=? ORDER BY id", (b["id"],)))]


def test_checkpoint_table_end_to_end(conn, sent):
    replies.record_reply(conn, sent, "Happy to have a call, send some times.")
    b, ev = states(conn, sent)
    steps = [s for s, _ in ev]
    assert steps == ["interested", "check_calendar", "propose_time"]
    assert ev[0][1] == {"reply_status": "interested", "calendar_checked": False, "times_proposed": [],
                        "reply_round": 0, "meeting_status": "unscheduled", "crm_logged": False}
    assert ev[1][1]["calendar_checked"] is True and ev[1][1]["meeting_status"] == "unscheduled"
    first = ev[2][1]["times_proposed"]
    assert len(first) == 3 and ev[2][1]["meeting_status"] == "pending_confirmation" and b["status"] == "waiting"

    replies.record_reply(conn, sent, "None of those work for me, sorry.")
    b, ev = states(conn, sent)
    tail = ev[3:]
    assert [s for s, _ in tail] == ["reply", "counter_proposal", "check_calendar", "propose_time"]
    cp = tail[1][1]
    assert cp["calendar_checked"] is False and cp["reply_round"] == 1 and cp["meeting_status"] == "unscheduled"
    assert tail[2][1]["calendar_checked"] is True
    second = tail[3][1]["times_proposed"]
    assert second and not set(second) & set(first)                    # rejected times are never re-proposed

    replies.record_reply(conn, sent, "The second one works great.")
    b, ev = states(conn, sent)
    tail = ev[7:]
    assert [s for s, _ in tail] == ["reply", "book_meeting", "update_crm"]
    assert tail[1][1]["meeting_status"] == "confirmed" and tail[1][1]["crm_logged"] is False
    assert tail[2][1]["crm_logged"] is True and b["status"] == "done"
    fake = cal.get_calendar()
    assert fake.events[0]["attendees"] == ["me@inbox.example"]          # invite only to your own inbox
    assert fake.events[0]["start"].isoformat() == second[1]
    crm = db.one(conn.execute("SELECT * FROM crm_record WHERE company_id=?", (sent,)))
    assert crm["stage"] == "meeting_booked" and crm["meeting_at"] == second[1]
    assert conn.execute("SELECT COUNT(*) FROM booking_message").fetchone()[0] == 2


def test_decline_logs_crm(conn, sent):
    replies.record_reply(conn, sent, "Happy to have a call, send some times.")
    replies.record_reply(conn, sent, "Actually, not interested, no thanks.")
    b, ev = states(conn, sent)
    assert ev[-1][0] == "update_crm" and ev[-1][1]["reply_status"] == "not_interested"
    assert db.one(conn.execute("SELECT stage FROM crm_record"))["stage"] == "declined"


def _booking(conn, cid, **st):
    state = agent.new_state()
    state.update(st)
    s = db.one(conn.execute("SELECT * FROM send WHERE company_id=?", (cid,)))
    bid = conn.execute("INSERT INTO booking(company_id, contact_id, send_id, state_json) VALUES (?,?,?,?)",
                       (cid, s["contact_id"], s["id"], json.dumps(state))).lastrowid
    return agent.load(conn, bid)


def test_book_only_a_proposed_time(conn, sent):
    slot = cal.next_free(cal.get_calendar(), set())[0]
    b, state = _booking(conn, sent, calendar_checked=True, times_proposed=[slot], meeting_status="pending_confirmation")
    other = (cal.parse_time(slot) + timedelta(hours=1)).isoformat()
    res, why = agent.act(conn, b, state, "book_meeting", {"start": other})
    assert res == "refused" and "proposed" in why
    far = (datetime.now(cal.local_tz()) + timedelta(days=40)).replace(hour=11, minute=0).isoformat()
    _, state = agent.load(conn, b["id"])
    out = T.check_calendar(conn, b, state, {"times": [far]})
    assert "not bookable" in out["results"][cal.parse_time(far).isoformat()]


def test_retry_table_lookup():
    assert T.retry_action("check_calendar", cal.Transient("x")) == "retry_then_escalate"
    assert T.retry_action("propose_time", cal.Transient("x")) == "retry_then_skip"
    assert T.retry_action("update_crm", cal.Permanent("x")) == "escalate"
    assert T.retry_action("book_meeting", cal.Permanent("bounce")) == "abort"


def test_failed_booking_resumes_without_reproposing(conn, sent):
    replies.record_reply(conn, sent, "Happy to have a call, send some times.")
    fake = cal.get_calendar()
    fake.fail["insert"] = [cal.Transient("timeout"), cal.Transient("timeout"), cal.Transient("timeout")]
    replies.record_reply(conn, sent, "The first one works.")
    b, ev = states(conn, sent)
    assert b["status"] == "escalated" and [s for s, _ in ev].count("tool_failed") == 3
    assert ev[-1][0] == "aborted"
    # The state still holds what was done: no second proposal email was sent.
    assert conn.execute("SELECT COUNT(*) FROM booking_message").fetchone()[0] == 1
    assert ev[-1][1]["calendar_checked"] is True and ev[-1][1]["times_proposed"]


def test_no_calendar_access_escalates(conn, sent, monkeypatch):
    fake = cal.get_calendar()
    fake.ready = lambda: (False, "not connected")
    replies.record_reply(conn, sent, "Happy to have a call, send some times.")
    b, ev = states(conn, sent)
    assert b["status"] == "escalated" and "no-calendar-access" in b["note"]


def test_silence_hands_off(conn, sent):
    replies.record_reply(conn, sent, "Happy to have a call, send some times.")
    conn.execute("UPDATE booking_message SET at='2020-01-01T00:00:00Z'")
    assert agent.check_silence(conn, log=lambda m: None) == 1
    assert db.one(conn.execute("SELECT stage FROM crm_record"))["stage"] == "no_response"


def test_tool_descriptions_have_four_parts():
    for t in T.TOOLS:
        d = t["function"]["description"]
        assert "Use " in d and "Do not use" in d and "Returns:" in d


def test_counter_offer_misread_as_no_still_counters(conn, sent, monkeypatch):
    """Live DeepSeek labels 'None of those work, I'm travelling' as not_interested. Mid-booking the agent decides."""
    replies.record_reply(conn, sent, "Happy to have a call, send some times.")
    real = replies.classify
    monkeypatch.setattr(replies, "classify", lambda body: {"classification": "not_interested"}
                        if "none of" in body.lower() else real(body))
    replies.record_reply(conn, sent, "None of those work for me, sorry, I'm travelling.")
    b, ev = states(conn, sent)
    assert "counter_proposal" in [s for s, _ in ev] and ev[-1][0] == "propose_time"
    assert ev[-1][1]["reply_status"] == "interested" and ev[-1][1]["reply_round"] == 1
    assert not conn.execute("SELECT 1 FROM crm_record").fetchone()
    assert not conn.execute("SELECT 1 FROM draft WHERE kind='case_study'").fetchone()
