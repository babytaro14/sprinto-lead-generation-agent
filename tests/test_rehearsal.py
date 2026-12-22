"""Stage 0 of the rehearsal: its own database, only your inbox, no news runs, and a model check that can fail."""
import os

import pytest
from fastapi.testclient import TestClient

from leadengine import config, db, llm, pipeline, rehearsal, scheduler, web
from leadengine.booking import calendar as cal
from leadengine.outreach import replies, senders, sending, review
from tests.test_reply_reliability import Gmail, gmail  # noqa: F401  (fixture)

NEW = "Can we push to 3:15?"


@pytest.mark.parametrize("quoted", [
    "On Wed, Dec 23, 2026 at 3:41 PM Some Longname <some.longname@inbox.example>\nwrote:\n\n> [DEMO REDIRECT] old",
    "On Wed, 23 Dec 2026 at 15:41, Some One <some@inbox.example> wrote:\n\n> old",
    "On Wed, 23 Dec 2026 at 15:41, Some Very Longname <\nsome.very.longname@inbox.example>\nwrote:\n> old",
    "From: Some One <some@inbox.example>\nSent: 23 December 2026 15:41\nTo: x\nSubject: Re: call\n\nold at 4 pm",
    "________________________________\nFrom: Some One <some@inbox.example>\nDate: Wed, 23 Dec 2026 15:41\n\nold",
])
def test_quoted_history_never_reaches_the_reader(quoted):
    assert replies.strip_quoted(f"{NEW}\n\n{quoted}").strip("_\n ") == NEW


@pytest.mark.parametrize("text", ["On Wednesday at 3:15 I am free.\nThat is what I wrote: see above",
                                  "On Friday works", "From: 3 pm to 4 pm works"])
def test_their_own_words_are_kept(text):
    assert replies.strip_quoted(text) == text


@pytest.fixture()
def restore(monkeypatch):
    for k in ("LEADENGINE_DB", "HUNTER_API_KEY", "TAVILY_API_KEY", "SERPER_API_KEY"):
        monkeypatch.setenv(k, os.environ.get(k, "x"))
    monkeypatch.setenv("REDIRECT_TO", "me@second.example.org")


def test_prepare_makes_its_own_database_and_keeps_it(tmp_path, path, restore):
    p = str(tmp_path / "rehearsal.db")
    for _ in range(2):                                                 # a restart keeps the conversations
        assert rehearsal.prepare(p, log=lambda m: None) == p
        with db.connect(p) as c:
            assert db.dataset(c) == "dummy"
            assert c.execute("SELECT COUNT(*) FROM company").fetchone()[0] == 6
            assert c.execute("SELECT COUNT(*) FROM draft WHERE status='pending'").fetchone()[0] == 6
            assert c.execute("SELECT COUNT(*) FROM send").fetchone()[0] == 0
            assert all(r["email"].endswith(".example") for r in c.execute("SELECT email FROM contact"))
    assert config.db_path() == p and not os.environ["HUNTER_API_KEY"]
    with pytest.raises(RuntimeError):
        pipeline.run_daily("schedule", path=p)


@pytest.mark.parametrize("redirect", ["", "nobody", "a@b.example"])
def test_prepare_refuses_without_your_inbox(tmp_path, path, restore, monkeypatch, redirect):
    monkeypatch.setenv("REDIRECT_TO", redirect)
    with pytest.raises(SystemExit):
        rehearsal.prepare(str(tmp_path / "r.db"))
    assert not (tmp_path / "r.db").exists()


def test_prepare_refuses_a_live_database(conn, listed, path, restore, monkeypatch):
    db.mark_dataset(conn, "real")
    conn.commit()
    with pytest.raises(SystemExit):
        rehearsal.prepare(path)
    with pytest.raises(SystemExit):
        rehearsal.prepare(str(config.ROOT / "data" / "leads.db"))      # by name, whatever is in it


def test_only_reply_checks_run(tmp_path, path, restore, monkeypatch):
    started = []
    monkeypatch.setattr(scheduler.threading, "Thread", lambda **k: started.append(k["name"]) or type("T", (), {"start": lambda s: None})())
    scheduler.start_thread(path, runs=False)
    assert started == ["replies"]
    monkeypatch.undo()


def test_second_inbox_reply_is_read_in_the_same_thread(tmp_path, gmail, restore):  # noqa: F811
    p = rehearsal.prepare(str(tmp_path / "r.db"), log=lambda m: None)
    with db.connect(p) as c:
        d = db.one(c.execute("SELECT * FROM draft ORDER BY id LIMIT 1"))
        review.approve(c, d["id"], d["subject"], d["body"])
        r = sending.send_draft(c, d["id"], override_facts=True, learn_async=False)
        assert r["ok"] and r["delivered_to"] == "me@second.example.org"
        assert [senders.header(m, "To") for m in gmail.box] == ["me@second.example.org"]
        gmail.add([("From", "me@second.example.org")], "Happy to have a call, send some times.\n\nOn Wed, Dec 23, 2026 at "
                  "3:41 PM X <x@inbox.example>\nwrote:\n> old", gmail.box[0]["threadId"])
        assert replies.poll_gmail(c) == 1
        assert c.execute("SELECT status FROM booking").fetchone()[0] == "waiting"
        assert {senders.header(m, "To") for m in gmail.box if "SENT" in m["labelIds"]} == {"me@second.example.org"}


def test_dashboard_button_also_hands_over_silent_offers(path, conn, listed):
    conn.commit()
    c = TestClient(web.create_app(path, with_scheduler=False), base_url="http://127.0.0.1")
    assert c.post("/api/followups/run").json() == {"drafted": 0, "cold": 0, "silent": 0}


def test_check_fails_on_a_dangerous_misreading_and_leaves_nothing_behind(path, monkeypatch):
    before = cal.get_calendar, senders.get_sender, os.environ.get("LEADENGINE_DB")
    real, reading = llm.ask_json, {}

    def ask(prompt, **k):
        return dict(reading) if prompt.startswith("TASK: booked_change") else real(prompt, **k)
    monkeypatch.setattr(llm, "ask_json", ask)
    late = [("booked", "Running 10 minutes late, sorry!", {"you"})]
    reading.update(kind="running_late")
    lines = []
    assert rehearsal.check(late, log=lines.append) and lines[0].startswith("ok")
    cancel = [("booked", "No longer sure about lunch, see you at 3", {"unchanged"})]
    reading.update(kind="cancel")
    lines.clear()
    assert not rehearsal.check(cancel, log=lines.append) and lines[0].startswith("WRONG")
    assert (cal.get_calendar, senders.get_sender, os.environ.get("LEADENGINE_DB")) == before


def test_check_runs_every_case(path):
    lines = []
    rehearsal.check(log=lines.append)
    assert len([x for x in lines if x.startswith(("ok", "safe miss", "WRONG"))]) == len(rehearsal.CASES) == 28
    print("\n".join(lines))


@pytest.mark.parametrize("news", [True, False])
def test_the_dashboard_passes_the_setting_on(path, monkeypatch, news):
    seen = []
    monkeypatch.setattr(scheduler, "start_thread", lambda p, runs=True: seen.append(runs))
    with TestClient(web.create_app(path, news_runs=news), base_url="http://127.0.0.1") as c:
        assert bool(c.get("/api/status").json()["next_run"]) is news
    assert seen == [news]
