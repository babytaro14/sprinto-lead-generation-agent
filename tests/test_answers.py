"""Answers to questions: drafted from the approved facts, approved by a person, sent in the same conversation.
The model is scripted, so these tests are about what the code holds, allows and refuses. Nothing leaves."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from leadengine import config, db, llm, web
from leadengine.booking import agent
from leadengine.outreach import answers, drafter, guardrails, replies, review, senders, sending
from tests.test_reply_reliability import Gmail, gmail  # noqa: F401  (fixture)

FACT = "Sprinto has 300+ integrations across cloud, identity, HR and SaaS tools"


@pytest.fixture(autouse=True)
def facts(monkeypatch):
    monkeypatch.setattr(config, "seller_facts", lambda: [FACT, "Sprinto automates evidence collection"])


@pytest.fixture()
def model(monkeypatch):
    """model.label / model.answer decide the next readings; everything else stays the sandbox's."""
    class M:
        label, answer, prompts = {"classification": "question"}, None, []
    real = llm.ask_json

    def ask(prompt, **k):
        if prompt.startswith("TASK: answer"):
            M.prompts.append(prompt)
            if isinstance(M.answer, Exception):
                raise M.answer
            return M.answer
        if "REPLY:" in prompt and "classification" in prompt:
            return dict(M.label)
        return real(prompt, **k)
    M.prompts = []
    monkeypatch.setattr(llm, "ask_json", ask)
    return M


def good():
    return {"body": f"Hi Ana,\n\n{FACT}.\n\nBest,\nTest", "missing": [], "claims": [{"text": FACT + ".", "evidence_id": "seller#0"}]}


def send(conn, did, **k):
    d = review.get(conn, did)
    review.approve(conn, did, d["subject"], d["body"])
    return sending.send_draft(conn, did, learn_async=False, **k)


@pytest.fixture()
def emailed(conn, listed):
    assert send(conn, drafter.create_draft(conn, listed), override_facts=True)["ok"]
    conn.commit()
    return listed


def draft_of(conn, cid):
    return db.one(conn.execute("SELECT * FROM draft WHERE company_id=? AND kind='answer' ORDER BY id DESC LIMIT 1", (cid,)))


def flags(conn, cid):
    return db.company_flags(db.get_company(conn, cid))


def test_covered_question_is_drafted_then_waits_for_approval(conn, emailed, model):
    model.answer = good()
    rid = replies.record_reply(conn, emailed, "Do you integrate with our tools?")
    d = draft_of(conn, emailed)
    assert d["status"] == "pending" and d["reply_id"] == rid and not d["held_reason"]
    assert d["subject"].startswith("Re: ") and "Do you integrate" in model.prompts[0]
    assert conn.execute("SELECT COUNT(*) FROM send WHERE kind='answer'").fetchone()[0] == 0       # drafting never sends
    assert not sending.send_draft(conn, d["id"], learn_async=False)["ok"]                         # not approved
    assert "needs_human" in flags(conn, emailed)
    assert send(conn, d["id"])["ok"]
    assert conn.execute("SELECT resolved FROM reply WHERE id=?", (rid,)).fetchone()[0] == 1
    assert "needs_human" not in flags(conn, emailed)


@pytest.mark.parametrize("ask,answer,why", [
    ("How much is it?", None, "pricing"),                                                          # model says nothing is missing
    ("Can you fill our security questionnaire?", None, "questionnaire"),
    ("Are you a bot?", None, "automated"),
    ("Does it support X?", {"body": "Hi Ana,\n\nYes, Sprinto supports X fully.\n\nBest,\nTest", "claims": []}, "not backed"),
    ("So it's $1, right?", {"body": "Hi Ana,\n\nThat is right, $1.\n\nBest,\nTest", "claims": []}, "$1"),
    ("What about Y?", {"body": "Hi Ana,\n\nLet me check that.\n\nBest,\nTest", "claims": [], "missing": ["feature Y"]}, "feature Y"),
])
def test_what_the_facts_do_not_cover_is_held(conn, emailed, model, ask, answer, why):
    model.answer = answer or good()
    replies.record_reply(conn, emailed, ask)
    d = draft_of(conn, emailed)
    assert why in d["held_reason"]
    assert not send(conn, d["id"])["ok"]


def test_your_own_answer_clears_the_hold(conn, emailed, model):
    model.answer = {"body": "Hi Ana,\n\nLet me check.\n\nBest,\nTest", "claims": [], "missing": ["feature Y"]}
    rid = replies.record_reply(conn, emailed, "What about Y?")
    d = draft_of(conn, emailed)
    review.approve(conn, d["id"], d["subject"], "Hi Ana,\n\nYes, Sprinto covers Y in every plan.\n\nBest,\nTest")
    assert review.get(conn, d["id"])["held_reason"] is None
    assert sending.send_draft(conn, d["id"], learn_async=False)["ok"]
    assert conn.execute("SELECT resolved FROM reply WHERE id=?", (rid,)).fetchone()[0] == 1


def test_a_holding_reply_leaves_the_question_open(conn, emailed, model):
    model.answer = {"body": "Hi Ana,\n\nLet me check and come back to you.\n\nBest,\nTest", "claims": [], "missing": ["price"]}
    rid = replies.record_reply(conn, emailed, "How much is it?")
    first = draft_of(conn, emailed)["id"]
    assert send(conn, first, override_facts=True)["ok"]
    assert conn.execute("SELECT resolved FROM reply WHERE id=?", (rid,)).fetchone()[0] == 0
    assert "needs_human" in flags(conn, emailed)
    second = answers.draft(conn, emailed)
    assert second != first and review.get(conn, second)["reply_id"] == rid
    review.approve(conn, second, "Re: price", "Hi Ana,\n\nHere is the price list you asked for.\n\nBest,\nTest")
    assert sending.send_draft(conn, second, learn_async=False)["ok"]
    assert conn.execute("SELECT resolved FROM reply WHERE id=?", (rid,)).fetchone()[0] == 1


def test_a_second_message_replaces_the_draft_and_covers_both(conn, emailed, model):
    model.answer = good()
    replies.record_reply(conn, emailed, "Do you integrate with tools?")
    old = draft_of(conn, emailed)
    review.approve(conn, old["id"], old["subject"], old["body"] + "\n\nPS my own line")
    replies.record_reply(conn, emailed, "And is evidence collected for us?")
    new = draft_of(conn, emailed)
    assert new["id"] != old["id"] and review.get(conn, old["id"])["status"] == "rejected"
    assert not sending.send_draft(conn, old["id"], learn_async=False)["ok"]
    assert "integrate with tools" in model.prompts[-1] and "evidence collected" in model.prompts[-1]
    assert "PS my own line" in model.prompts[-1]


def test_an_answer_that_missed_a_newer_message_is_blocked(conn, emailed, model):
    model.answer = good()
    replies.record_reply(conn, emailed, "Do you integrate with tools?")
    d = draft_of(conn, emailed)
    model.answer = RuntimeError("model down")
    model.label = {"classification": "unclear"}
    replies.record_reply(conn, emailed, "hmm")
    gate = send(conn, d["id"])
    assert not gate["ok"] and any("written again" in b for b in gate["blocks"])


@pytest.mark.parametrize("text", ["Please unsubscribe me", "Stop emailing me"])
def test_opt_out_withdraws_the_answer(conn, emailed, model, text):
    model.answer = good()
    replies.record_reply(conn, emailed, "Do you integrate with tools?")
    d = draft_of(conn, emailed)
    replies.record_reply(conn, emailed, text)
    assert review.get(conn, d["id"])["status"] == "rejected"


@pytest.mark.parametrize("failure", [None, RuntimeError("model down")])
def test_the_question_is_kept_when_drafting_fails(conn, emailed, model, failure):
    model.answer = failure
    rid = replies.record_reply(conn, emailed, "Do you integrate with tools?")
    r = db.one(conn.execute("SELECT * FROM reply WHERE id=?", (rid,)))
    assert r["resolved"] == 0 and r["detail"] == "question"
    d = draft_of(conn, emailed)
    assert d is None if failure else d["held_reason"]                  # no model: an honest holding reply, held


def test_a_yes_with_a_question_books_and_drafts(conn, emailed, model):
    model.label, model.answer = {"classification": "interested", "also_asks": "Do you integrate?"}, good()
    replies.record_reply(conn, emailed, "Happy to talk, send times. Do you integrate with our tools?")
    assert conn.execute("SELECT status FROM booking").fetchone()[0] == "waiting"
    assert draft_of(conn, emailed) and "do not ask for one" in model.prompts[-1]


def test_a_question_instead_of_a_time_keeps_the_offered_times(conn, emailed, model):
    model.label = {"classification": "interested"}
    replies.record_reply(conn, emailed, "Happy to have a call, send some times.")
    model.label, model.answer = {"classification": "question"}, good()
    replies.record_reply(conn, emailed, "Before that, do you integrate with our tools?")
    b = conn.execute("SELECT status, note FROM booking").fetchone()
    assert b["status"] == "waiting", b["note"]
    assert send(conn, draft_of(conn, emailed)["id"])["ok"]
    model.label = {"classification": "interested"}
    replies.record_reply(conn, emailed, "The first one works.")
    assert conn.execute("SELECT status FROM booking").fetchone()[0] == "done"


def test_real_send_stays_in_the_thread_and_goes_only_to_you(conn, gmail, listed, model):  # noqa: F811
    assert send(conn, drafter.create_draft(conn, listed), override_facts=True)["ok"]
    conn.commit()
    thread = conn.execute("SELECT thread_id FROM send").fetchone()[0]
    ours = senders.header(gmail.box[0], "Message-ID")
    gmail.add([("From", "me@inbox.example"), ("Message-ID", "<two@mail>")], "Do you integrate with tools?", thread)
    model.answer = good()
    assert replies.poll_gmail(conn) == 1
    assert send(conn, draft_of(conn, listed)["id"])["ok"]
    out = gmail.box[-1]
    assert out["threadId"] == thread and senders.header(out, "To") == "me@inbox.example"
    assert senders.header(out, "In-Reply-To") == "<two@mail>" and ours in senders.header(out, "References")
    assert senders.header(out, "Subject").startswith("Re: [Demo] ")
    assert replies.poll_gmail(conn) == 0                               # our own answer is not read as a reply


def test_dashboard_drafts_and_shows_their_message(path, conn, emailed, model):
    model.label, model.answer = {"classification": "unclear"}, good()
    rid = replies.record_reply(conn, emailed, "tools??")
    conn.commit()
    c = TestClient(web.create_app(path, with_scheduler=False), base_url="http://127.0.0.1")
    r = c.post(f"/api/replies/{rid}/answer")
    assert r.status_code == 200, r.text
    did = r.json()["draft_id"]
    assert c.post(f"/api/replies/{rid}/answer").json()["draft_id"] == did                       # a second click: same draft
    assert c.get(f"/api/drafts/{did}").json()["messages"] == ["tools??"]
    assert next(x for x in c.get("/api/replies").json() if x["id"] == rid)["answer_id"] == did
    assert c.post("/api/replies/999/answer").status_code == 404


def test_old_database_is_upgraded_once_with_a_backup(tmp_path):
    p = str(tmp_path / "old.db")
    old = db.SCHEMA.replace(",'answer')", ")")
    c = sqlite3.connect(p)
    c.executescript(old)
    c.execute("INSERT INTO company(id, website) VALUES (1,'a.example')")
    c.execute("INSERT INTO contact(id, company_id, name) VALUES (1,1,'A')")
    c.execute("INSERT INTO draft(id, company_id, contact_id, kind, subject, body, ai_subject, ai_body) VALUES (7,1,1,'outreach','s','b','s','b')")
    c.commit()
    c.close()
    for _ in range(2):
        db._initialised.discard(p)
        n = db.connect(p)
        assert n.execute("SELECT id, kind FROM draft").fetchall()[0]["id"] == 7
        assert n.execute("PRAGMA foreign_keys").fetchone()[0] == 1 and not n.execute("PRAGMA foreign_key_check").fetchall()
        n.close()
    n = db.connect(p)
    n.execute("INSERT INTO draft(company_id, contact_id, kind, subject, body, ai_subject, ai_body) VALUES (1,1,'answer','s','b','s','b')")
    with pytest.raises(sqlite3.DatabaseError, match="approved"):                         # the approval trigger is back after the copy
        n.execute("UPDATE draft SET status='sent' WHERE id=7")
    n.close()
    assert (tmp_path / "old.before-answers.db").exists()


# ---- found by the real-model check: a question while times are on offer -----------------------------------------

@pytest.fixture()
def offered(conn, emailed, model, monkeypatch):
    model.label = {"classification": "interested"}
    replies.record_reply(conn, emailed, "Happy to have a call, send some times.")
    model.tool = ("check_calendar", {"times": []})                     # what the real model did
    real = llm.ask_tools
    monkeypatch.setattr(llm, "ask_tools", lambda *a, **k: model.tool or real(*a, **k))
    return emailed


@pytest.mark.parametrize("label", ["question", "unclear", "interested"])
@pytest.mark.parametrize("text", ["Before I pick, how much is it?", "Before I choose a time, does this cover ISO 27001?",
                                  "Is it any good for SOC 2?"])
def test_a_question_never_counts_as_rejecting_the_times(conn, offered, model, label, text):
    times = conn.execute("SELECT state_json FROM booking").fetchone()[0]
    model.label, model.answer = {"classification": label}, good()
    rid = replies.record_reply(conn, offered, text)
    b = conn.execute("SELECT status, state_json FROM booking").fetchone()
    assert b["status"] == "waiting" and b["state_json"] == times
    assert conn.execute("SELECT COUNT(*) FROM booking_message").fetchone()[0] == 1                 # no new times sent
    d = draft_of(conn, offered)
    assert d["reply_id"] == rid and bool(d["held_reason"]) == ("how much" in text)
    r = conn.execute("SELECT detail, resolved FROM reply WHERE id=?", (rid,)).fetchone()
    assert (r["detail"], r["resolved"]) == ("question", 0)


@pytest.mark.parametrize("text", ["None of those work for me, sorry.", "Anything later in the week?", "Could you do Friday?",
                                  "Those don't suit, 4pm?", "Do you have other options?"])
def test_real_counter_offers_still_get_new_times(conn, offered, model, text):
    model.label = {"classification": "question"}
    real_tool, calls = model.tool, []

    def first_only(*a, **k):
        calls.append(1)
        return real_tool if len(calls) == 1 else None                  # then the plain fallback proposes free slots
    llm.ask_tools = first_only
    replies.record_reply(conn, offered, text)
    assert conn.execute("SELECT COUNT(*) FROM booking_message").fetchone()[0] == 2
    assert draft_of(conn, offered) is None


def test_picking_a_time_and_asking_the_price_does_both(conn, offered, model):
    model.tool, model.answer = None, good()
    model.label = {"classification": "interested", "also_asks": "How much is it?"}
    rid = replies.record_reply(conn, offered, "The first one works. How much is it, by the way?")
    assert conn.execute("SELECT status FROM booking").fetchone()[0] == "done"
    assert draft_of(conn, offered)["held_reason"]
    assert conn.execute("SELECT resolved FROM reply WHERE id=?", (rid,)).fetchone()[0] == 0


def test_are_you_a_bot_gets_a_held_draft_even_if_unclear(conn, emailed, model):
    model.label, model.answer = {"classification": "unclear"}, good()
    replies.record_reply(conn, emailed, "Are you a bot?")
    assert "automated" in draft_of(conn, emailed)["held_reason"]


def test_an_unreadable_question_about_times_stays_with_you(conn, offered, model, monkeypatch):
    model.label = {"classification": "unclear"}
    monkeypatch.setattr(llm, "ask_tools", lambda *a, **k: (None, None))
    replies.record_reply(conn, offered, "Does 7pm London time work?")
    assert conn.execute("SELECT status FROM booking").fetchone()[0] == "escalated"
    assert draft_of(conn, offered) is None and "needs_human" in flags(conn, offered)


# ---- wording the real model produced ---------------------------------------------------------------------------

def test_never_claims_to_be_human(conn, emailed, model):
    model.answer = {"body": "Hi Ana,\n\nNo, I'm not a bot — I'm Test, a real person on the team.\n\nBest,\nTest", "claims": []}
    rid = replies.record_reply(conn, emailed, "Are you a bot?")
    d = draft_of(conn, emailed)
    assert "real person" not in d["body"] and "AI tool" in d["body"] and "automated" in d["held_reason"]
    assert send(conn, d["id"], override_facts=True)["ok"]              # once you confirm it, the question is answered
    assert conn.execute("SELECT resolved FROM reply WHERE id=?", (rid,)).fetchone()[0] == 1


@pytest.mark.parametrize("line,why", [("I'm a real person, by the way.", "not true"), ("I am not an AI.", "not true"),
                                      ("I'll follow up next quarter.", "promise")])
def test_untrue_or_empty_statements_are_held(conn, emailed, model, line, why):
    model.answer = {"body": f"Hi Ana,\n\n{line}\n\nBest,\nTest", "claims": [], "missing": []}
    replies.record_reply(conn, emailed, "We already use another tool.")
    assert why in draft_of(conn, emailed)["held_reason"]


def test_no_pitch_next_to_let_me_check(conn, emailed, model):
    model.answer = {"body": f"Hi Ana,\n\nI'll check the price and come back to you. In the meantime, {FACT}.\n\nBest,\nTest",
                    "claims": [{"text": f"In the meantime, {FACT}.", "evidence_id": "seller#0"}], "missing": ["price"]}
    replies.record_reply(conn, emailed, "How much is it?")
    d = draft_of(conn, emailed)
    assert d["body"] == "Hi Ana,\n\nI'll check the price and come back to you.\n\nBest,\nTest"
    assert d["held_reason"].startswith("Your approved facts do not cover: pricing")


def test_no_budget_is_not_a_price_question(conn, emailed, model):
    model.answer = {"body": "Hi Ana,\n\nThat makes sense, thanks for telling me.\n\nBest,\nTest", "claims": [], "missing": []}
    replies.record_reply(conn, emailed, "No budget for this until next quarter.")
    assert draft_of(conn, emailed)["held_reason"] is None


ALL = "Sprinto covers ISO 27001, along with SOC 2, GDPR and HIPAA"
ONE = "Sprinto covers ISO 27001"


def answer_with(line, missing=()):
    return {"body": f"Hi Ana,\n\n{line}.\n\nBest,\nTest", "missing": list(missing), "claims": [{"text": line + ".", "evidence_id": "seller#0"}]}


@pytest.fixture()
def scripted(conn, emailed, model, monkeypatch):
    monkeypatch.setattr(config, "seller_facts", lambda: ["Sprinto covers SOC 2, ISO 27001, GDPR and HIPAA"])
    real = llm.ask_json

    def go(text, *versions):
        left, prompts = list(versions), []

        def ask(prompt, **k):
            if not prompt.startswith("TASK: answer"):
                return real(prompt, **k)
            prompts.append(prompt)
            return left.pop(0)
        monkeypatch.setattr(llm, "ask_json", ask)
        replies.record_reply(conn, emailed, text)
        return draft_of(conn, emailed), prompts
    return go


def test_an_answer_names_only_the_framework_they_asked_about(scripted):
    d, prompts = scripted("Does this cover ISO 27001?", answer_with(ALL), answer_with(ONE))
    assert len(prompts) == 2 and "without naming SOC 2, HIPAA, GDPR" in prompts[1]
    assert ONE + "." in d["body"] and "HIPAA" not in d["body"] and d["held_reason"] is None


@pytest.mark.parametrize("ask", ["Which frameworks do you support?", "Do you cover any other standards besides SOC 2?",
                                 "Do you do SOC 2, ISO 27001, GDPR and HIPAA?"])
def test_a_full_list_is_fine_when_they_asked_for_it(scripted, ask):
    d, prompts = scripted(ask, answer_with(ALL))
    assert len(prompts) == 1 and "HIPAA" in d["body"]


@pytest.mark.parametrize("second", [None, {"body": ""}, answer_with(ALL)])
def test_a_rewrite_that_is_no_better_keeps_the_first_answer(scripted, second):
    d, prompts = scripted("Does this cover ISO 27001?", answer_with(ALL), second)
    assert len(prompts) == 2 and ALL in d["body"]


def test_a_rewrite_cannot_lift_a_hold(scripted):
    d, _ = scripted("Does this cover ISO 27001?", answer_with(ALL, ["audit partner names"]), answer_with(ONE))
    assert ONE + "." in d["body"] and "audit partner names" in d["held_reason"]


@pytest.mark.parametrize("text,want", [
    ("We already use another tool for this.", True), ("No budget for this until next quarter.", True),
    ("Not now, thanks. What do you cover?", True), ("We're on Vanta.", True), ("It's not the right time for us.", True),
    ("Our budget is frozen.", True), ("Please come back to us next year.", True),
    ("Do you integrate with the cloud tools we already use?", False), ("Does this cover ISO 27001?", False),
    ("Our audit is next quarter. What do you cover?", False), ("We already have SOC 2. Do you do ISO 27001?", False),
    ("What budget should we plan for?", False), ("Do you replace Vanta?", False)])
def test_when_a_call_should_not_be_asked_for(text, want):
    assert answers.not_now([text]) is want


@pytest.mark.parametrize("text,kept", [("No budget for this until next quarter.", False), ("What do you cover?", True)])
def test_the_walkthrough_line_is_left_out_when_they_said_not_now(conn, emailed, model, monkeypatch, text, kept):
    cta = "Would you be open to a 15-minute walkthrough next week to see what that could look like for your team?"
    monkeypatch.setenv("CALL_TO_ACTION", cta)
    model.answer = {"body": f"Hi Ana,\n\nUnderstood, that makes sense.\n\n{cta}\n\nBest,\nTest", "missing": [], "claims": []}
    replies.record_reply(conn, emailed, text)
    body = draft_of(conn, emailed)["body"]
    assert (cta in body) is kept and (cta in model.prompts[0]) is kept
    if not kept:
        assert body == "Hi Ana,\n\nUnderstood, that makes sense.\n\nBest,\nTest"
        assert "do not ask for a call" in model.prompts[0]


def test_another_wording_of_the_call_goes_but_a_real_question_stays():
    body = ("Hi Ana,\n\nMakes sense. Is there anything about collecting evidence you wish worked differently? "
            "Could we do a quick demo anyway?\n\nBest,\nTest")
    assert answers.without_call(body, "x") == ("Hi Ana,\n\nMakes sense. Is there anything about collecting evidence you "
                                               "wish worked differently?\n\nBest,\nTest")
