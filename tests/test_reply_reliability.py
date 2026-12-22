"""Step 1 after the repo comparison: a wrong person is not a no, only a yes counts as a success, replies are checked
in the background, and an email that may have gone out is never sent twice. Gmail is simulated; nothing leaves."""
import base64
import json
from email import message_from_bytes

import httpx
import pytest
from fastapi.testclient import TestClient

from leadengine import db, fetch, llm, scheduler, web
from leadengine.booking import calendar as cal
from leadengine.learning import retrieval
from leadengine.outreach import drafter, replies, review, senders, sending
from leadengine.sandbox import demo


def plain(m):
    part = next((p for p in m.walk() if p.get_content_type() == "text/plain"), m)
    return part.get_payload(decode=True).decode()


class Gmail:
    """Just enough of the Gmail API. `mode` decides what happens to the next sends."""

    def __init__(self):
        self.box, self.mode, self.posts, self.reads_fail = [], "ok", 0, False

    def add(self, headers, body="", thread=None, labels=()):
        n = len(self.box) + 1
        self.box.append({"id": f"m{n}", "threadId": thread or f"t{n}", "labelIds": list(labels), "snippet": "",
                         "payload": {"mimeType": "text/plain", "headers": [{"name": k, "value": v} for k, v in headers],
                                     "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()}}})
        return self.box[-1]

    def __call__(self, req):
        if req.url.host != "gmail.googleapis.com":
            return demo.handle(req)
        path = req.url.path.split("/users/me/")[1]
        if path == "messages/send":
            self.posts += 1
            if self.mode == "offline":
                raise httpx.ConnectError("no route")
            if self.mode == "refused":
                return httpx.Response(400, json={"error": "bad"})
            if self.mode != "lost":
                data = json.loads(req.content)
                m = message_from_bytes(base64.urlsafe_b64decode(data["raw"]))
                sent = self.add(m.items(), plain(m), data.get("threadId"), ["SENT", "INBOX"])
            if self.mode in ("lost", "delivered_timeout"):
                raise httpx.ReadTimeout("slow")
            if self.mode == "delivered_500":
                return httpx.Response(500, text="oops")
            return httpx.Response(200, json={"id": sent["id"], "threadId": sent["threadId"]})
        if self.reads_fail:
            raise httpx.ReadTimeout("slow")
        if path == "messages":
            q = req.url.params["q"]
            hits = [m for m in self.box if ("SENT" in m["labelIds"]) == ("in:sent" in q)] if "in:sent" in q else \
                   [m for m in self.box if q.split()[0][5:] in senders.header(m, "From")]
            return httpx.Response(200, json={"messages": [{"id": m["id"]} for m in hits]})
        kind, mid = path.split("/")
        if kind == "threads":
            return httpx.Response(200, json={"messages": [m for m in self.box if m["threadId"] == mid]})
        return httpx.Response(200, json=next(m for m in self.box if m["id"] == mid))


@pytest.fixture()
def gmail(path, monkeypatch):
    g = Gmail()
    monkeypatch.setattr(fetch, "_transport_override", httpx.MockTransport(g))
    s = senders.GmailSender()
    s._token = lambda: "test"
    s.ready = lambda: (True, "")
    s.mailbox = lambda: "me@inbox.example"
    monkeypatch.setattr(senders, "get_sender", lambda c=None: s)
    monkeypatch.setenv("REDIRECT_TO", "me@inbox.example")
    monkeypatch.setenv("SENDER_NAME", "Test Person")
    monkeypatch.setitem(replies.poll_state, "error", None)
    monkeypatch.setitem(replies.poll_state, "at", None)
    return g


@pytest.fixture()
def approved(conn, listed):
    did = drafter.create_draft(conn, listed)
    d = review.get(conn, did)
    review.approve(conn, did, d["subject"], d["body"])
    conn.execute("UPDATE draft SET held_reason=NULL WHERE id=?", (did,))
    conn.commit()
    return did


def send(conn, did):
    return sending.send_draft(conn, did, learn_async=False)


def later(conn):
    """The attempt is now old enough for 'not in Sent mail' to mean 'not sent'."""
    conn.execute("UPDATE send_attempt SET created_at=strftime('%Y-%m-%dT%H:%M:%SZ','now','-10 minutes')")
    conn.commit()


def one(conn, sql):
    return conn.execute(sql).fetchone()[0]


# ---- never send twice -------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["delivered_timeout", "delivered_500"])
def test_unclear_answer_but_delivered_is_recorded_not_resent(conn, gmail, approved, mode):
    gmail.mode = mode
    assert send(conn, approved)["ok"]
    assert gmail.posts == 1 and one(conn, "SELECT message_id FROM send") == "m1"
    assert one(conn, "SELECT status FROM draft") == "sent"


def test_not_found_waits_then_allows_one_resend(conn, gmail, approved):
    gmail.mode = "lost"
    res = send(conn, approved)
    assert not res["ok"] and "may have gone out" in res["blocks"][0]
    gmail.mode = "ok"
    assert "try again in 2 minutes" in send(conn, approved)["blocks"][0]
    assert gmail.posts == 1                                # a quick second click sends nothing
    later(conn)
    assert send(conn, approved)["ok"] and gmail.posts == 2 and len(gmail.box) == 1


def test_gmail_unreadable_never_resends(conn, gmail, approved):
    gmail.mode, gmail.reads_fail = "delivered_timeout", True
    assert not send(conn, approved)["ok"]
    later(conn)
    assert "could not be checked" in send(conn, approved)["blocks"][0]
    assert gmail.posts == 1
    gmail.reads_fail = False
    res = send(conn, approved)
    assert res["ok"] and res["recovered"] and gmail.posts == 1


@pytest.mark.parametrize("mode", ["offline", "refused"])
def test_clear_failure_can_be_retried_at_once(conn, gmail, approved, mode):
    gmail.mode = mode
    assert not send(conn, approved)["ok"]
    gmail.mode = "ok"
    assert send(conn, approved)["ok"] and len(gmail.box) == 1


def test_crash_after_delivery_is_recovered(conn, gmail, approved, monkeypatch):
    real = sending._record
    monkeypatch.setattr(sending, "_record", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        send(conn, approved)
    conn.rollback()
    monkeypatch.setattr(sending, "_record", real)
    assert replies.poll_gmail(conn) == 0                   # the background check records it
    assert gmail.posts == 1 and one(conn, "SELECT status FROM draft") == "sent"


def test_second_click_while_sending(conn, path, gmail, approved, monkeypatch):
    s, seen = senders.get_sender(), []
    real = s.send

    def slow(msg, thread_id=None):
        with db.connect(path) as other:                    # the second click, in the middle of the first send
            seen.append(send(other, approved))
        return real(msg, thread_id)
    s.send = slow
    assert send(conn, approved)["ok"]
    assert "being sent right now" in seen[0]["blocks"][0] and gmail.posts == 1


def test_text_is_locked_while_unclear(conn, gmail, approved):
    gmail.mode = "lost"
    send(conn, approved)
    d = review.get(conn, approved)
    with pytest.raises(ValueError, match="may already have gone out"):
        review.save_edit(conn, approved, d["subject"], d["body"] + " More.")
    with pytest.raises(ValueError, match="may already have gone out"):
        review.reject(conn, approved, "no")


def test_unclear_followup_is_not_read_as_a_reply(conn, gmail, approved, listed):
    assert send(conn, approved)["ok"]
    fid = drafter.create_draft(conn, listed, "follow_up_1")
    d = review.get(conn, fid)
    review.approve(conn, fid, d["subject"], d["body"])
    conn.execute("UPDATE draft SET held_reason=NULL WHERE id=?", (fid,))
    conn.commit()
    s = senders.get_sender()
    find, s.find_sent = s.find_sent, lambda *a: None       # delivered, but Sent mail does not show it yet
    gmail.mode = "delivered_timeout"
    assert not send(conn, fid)["ok"]
    assert replies.poll_gmail(conn) == 0 and one(conn, "SELECT COUNT(*) FROM reply") == 0
    s.find_sent = find
    replies.poll_gmail(conn)
    assert one(conn, "SELECT COUNT(*) FROM send") == 2 and one(conn, "SELECT COUNT(*) FROM reply") == 0


def test_booking_times_unclear_goes_to_a_person_and_is_not_repeated(conn, gmail, approved, listed):
    cal.reset_fake()
    assert send(conn, approved)["ok"]
    gmail.mode, before = "lost", gmail.posts
    replies.record_reply(conn, listed, "Happy to have a call, send some times.")
    assert gmail.posts == before + 1
    assert one(conn, "SELECT status FROM booking") == "escalated"
    assert "check your Sent mail" in one(conn, "SELECT note FROM booking")


def test_booking_times_delivered_despite_timeout(conn, gmail, approved, listed):
    cal.reset_fake()
    assert send(conn, approved)["ok"]
    gmail.mode, before = "delivered_timeout", gmail.posts
    replies.record_reply(conn, listed, "Happy to have a call, send some times.")
    assert gmail.posts == before + 1 and one(conn, "SELECT status FROM booking") == "waiting"
    assert one(conn, "SELECT COUNT(*) FROM booking_message") == 1


# ---- wrong person ------------------------------------------------------------------------------------------

def label(monkeypatch, **data):
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: data or None)


def test_wrong_person_is_kept_as_a_referral_not_a_no(conn, approved, listed, monkeypatch):
    send(conn, approved)
    label(monkeypatch, classification="wrong_person", referral_name="Priya Nair", referral_email="priya@acme.example")
    rid = replies.record_reply(conn, listed, "Not me, sorry. Priya Nair (priya@acme.example) runs security.")
    r = db.one(conn.execute("SELECT * FROM reply WHERE id=?", (rid,)))
    assert r["detail"] == "wrong_person" and not r["resolved"]
    assert json.loads(r["referral_json"]) == {"name": "Priya Nair", "email": "priya@acme.example"}
    assert one(conn, "SELECT COUNT(*) FROM draft WHERE kind='case_study'") == 0
    assert {"wrong_person", "needs_human"} <= set(db.company_flags(db.get_company(conn, listed)))
    replies.resolve(conn, rid, "wrong_person")
    r = db.one(conn.execute("SELECT * FROM reply WHERE id=?", (rid,)))
    assert r["resolved"] and r["detail"] == "wrong_person"
    assert "needs_human" not in db.company_flags(db.get_company(conn, listed))


def test_invented_referral_is_dropped(monkeypatch):
    label(monkeypatch, classification="wrong_person", referral_name="Bob", referral_email="bob@acme.example")
    assert replies.classify("I'm not the right person for this.")["referral"] == {}


@pytest.mark.parametrize("text,model,want", [
    ("Wrong person, talk to Priya", "not_interested", "wrong_person"),
    ("Talk to Priya instead, she runs security.", None, "wrong_person"),
    ("Can I talk to you on Friday instead?", "unclear", "unclear"),
    ("No thanks, we already have a tool.", "not_interested", "not_interested"),
    ("Wrong person. Please unsubscribe me.", "wrong_person", "opt_out"),
    ("I'm away, talk to Priya instead.", "out_of_office", "out_of_office"),
])
def test_wrong_person_rule(monkeypatch, text, model, want):
    label(monkeypatch, **({"classification": model} if model else {}))
    assert replies.classify(text)["classification"] == want


def test_wrong_person_mid_booking_goes_to_you(conn, approved, listed, monkeypatch):
    monkeypatch.setenv("REDIRECT_TO", "me@inbox.example")
    cal.reset_fake()
    send(conn, approved)
    replies.record_reply(conn, listed, "Happy to have a call, send some times.")
    replies.record_reply(conn, listed, "Actually I'm the wrong person for this.")
    assert one(conn, "SELECT status FROM booking") == "escalated"


# ---- learning ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("labels,boosted", [
    (["interested"], True), (["not_interested"], False), (["opt_out"], False), (["unclear"], False),
    (["interested", "opt_out"], False)])
def test_only_a_yes_boosts_an_example(conn, approved, listed, monkeypatch, labels, boosted):
    send(conn, approved)
    other, _ = db.add_company(conn, "beta.example", "Beta", "paste", "https://n.example/b", "Beta raises", "Series A", "$9M")
    contact = db.one(conn.execute("SELECT * FROM contact"))
    sid = one(conn, "SELECT id FROM send")
    monkeypatch.setattr(retrieval, "SCORE_FLOOR", -1)
    real_rows, got = db.rows, []

    def rows(cur):
        out = real_rows(cur)
        got.extend(x["got_yes"] for x in out if "got_yes" in x)
        return out
    monkeypatch.setattr(db, "rows", rows)
    for l in labels:
        conn.execute("INSERT INTO reply(company_id, send_id, body, classification) VALUES (?,?,'x',?)", (listed, sid, l))
    conn.execute("UPDATE send SET outcome='replied'")
    retrieval.retrieve(conn, db.get_company(conn, other), contact, "outreach", None)
    assert got and bool(got[0]) is boosted


# ---- background check ------------------------------------------------------------------------------------------

def test_background_check_reads_a_reply_once(conn, path, gmail, approved):
    send(conn, approved)
    gmail.add([("From", "me@inbox.example")], "Not interested, thanks.", "t1", ["INBOX"])
    assert scheduler.check_replies(path) and scheduler.check_replies(path)
    assert one(conn, "SELECT COUNT(*) FROM reply") == 1 and replies.poll_state["at"]


def test_background_check_backs_off_and_survives(path, conn, gmail, approved, monkeypatch):
    send(conn, approved)
    gmail.reads_fail = True
    assert scheduler.check_replies(path) is False
    assert [scheduler.reply_wait(n) for n in (0, 1, 2, 9)] == [300, 600, 1200, 3600]
    monkeypatch.setattr(replies, "poll_gmail", lambda *a, **k: 1 / 0)
    assert scheduler.check_replies(path) is False


def test_loop_runs_on_time_and_can_be_switched_off(monkeypatch):
    calls, waits = [], []
    monkeypatch.setattr(scheduler, "check_replies", lambda p=None: calls.append(p) or True)

    class Stop:
        def wait(self, s):
            waits.append(s)
            return len(waits) > 3
    scheduler.reply_loop(Stop(), "x")
    assert calls == ["x"] * 3 and waits == [15, 300, 300, 300]
    calls.clear(), waits.clear()
    monkeypatch.setenv("REPLY_CHECK_MINUTES", "0")
    scheduler.reply_loop(Stop(), "x")
    assert calls == []


def test_checks_never_overlap(conn, gmail):
    with replies._poll_lock:
        assert replies.poll_gmail(conn) == 0
    assert replies.poll_state["at"] is None


def test_unrelated_bounce_in_your_inbox_is_ignored(conn, gmail, approved):
    send(conn, approved)
    gmail.add([("From", "mailer-daemon@google.com")], "Address not found. From: me@inbox.example Subject: Dinner", "tx")
    assert replies.poll_gmail(conn) == 0 and one(conn, "SELECT COUNT(*) FROM suppression") == 0


def test_button_reports_a_failed_check(path, conn, gmail, approved):
    send(conn, approved)
    gmail.reads_fail = True
    c = TestClient(web.create_app(path, with_scheduler=False), base_url="http://127.0.0.1:8000")
    r = c.post("/api/replies/check")
    assert r.status_code == 400 and "could not be checked" in r.json()["detail"]
    assert c.get("/api/status").json()["reply_check"]["error"]
