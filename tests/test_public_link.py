"""The public Demo Day link: who may do what, the pause button, the fixed inbox, the second reader and the upload."""
import base64
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leadengine import __main__ as cli, access, config, db, hosting, llm, scheduler, web
from leadengine.outreach import second
from tests.test_auto import live, say  # noqa: F401
from tests.test_full_rehearsal import play  # noqa: F401
from tests.test_reply_reliability import gmail  # noqa: F401

URL = "https://demo.up.example"


@pytest.fixture()
def public(live, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPERATOR_PIN", "secret-42")
    monkeypatch.setattr(access, "_wrong", [])
    return live, web.create_app(live.path, with_scheduler=False)


def visitor(app):
    return TestClient(app, base_url=URL, follow_redirects=False)


def operator(app):
    c = visitor(app)
    assert c.post("/api/unlock", json={"pin": "secret-42"}).status_code == 200
    return c


def test_a_visitor_can_watch_and_nothing_else(public):
    p, app = public
    v = visitor(app)
    assert v.get("/live").status_code == v.get("/evidence").status_code == v.get("/api/evidence").status_code == v.get("/healthz").status_code == 200
    assert v.get("/").headers["location"] == "/live"
    s = v.get("/api/live").json()
    assert s["operator"] is False and s["pin"] is True
    assert all(c["email"].count("…") == 1 for c in s["fit"]) and "maya.lindqvist@" not in json.dumps(s)
    did = p.draft("Brackenly")["id"]
    skip = {"/api/unlock", "/live", "/evidence", "/", "/api/live", "/api/evidence", "/healthz"}
    tried = 0
    for r in app.routes:                                   # every other route, including ones added later
        if getattr(r, "methods", None) and r.path not in skip:
            url = r.path.replace("{did}", str(did)).replace("{cid}", "1").replace("{rid}", "1").replace("{item_id}", "1")
            for m in r.methods - {"HEAD"}:
                assert v.request(m, url, json={} if m != "GET" else None).status_code == 401, (m, url)
                tried += 1
    assert tried > 25 and not p.outbox()


def test_the_operator_can_send_and_a_made_up_cookie_cannot(public):
    p, app = public
    v = visitor(app)
    v.cookies.set(access.COOKIE, "0" * 64)
    d = p.draft("Brackenly")
    text = {"subject": d["subject"], "body": d["body"]}
    assert v.post(f"/api/drafts/{d['id']}/approve", json=text).status_code == 401
    o = visitor(app)
    r = o.post("/api/unlock", json={"pin": "secret-42"})
    assert all(w in r.headers["set-cookie"] for w in ("HttpOnly", "Secure", "SameSite=strict"))
    assert "secret-42" not in r.headers["set-cookie"]
    assert o.post(f"/api/drafts/{d['id']}/approve", json=text).status_code == 200
    assert o.post(f"/api/drafts/{d['id']}/send", json={}).json()["ok"] and len(p.outbox()) == 1
    assert "maya.lindqvist@" in json.dumps(o.get("/api/live").json())


def test_guessing_the_pin_is_stopped(public):
    v = visitor(public[1])
    assert [v.post("/api/unlock", json={"pin": str(i)}).status_code for i in range(11)] == [403] * 10 + [429]
    assert v.post("/api/unlock", json={"pin": "secret-42"}).status_code == 429


def test_without_a_pin_nothing_changes_on_your_own_computer(live, monkeypatch):  # noqa: F811
    monkeypatch.delenv("OPERATOR_PIN", raising=False)
    v = visitor(web.create_app(live.path, with_scheduler=False))
    assert v.get("/").status_code == 200 and v.get("/api/live").json()["operator"] is True


def test_pause_stops_everything_and_resume_answers_what_waited(public):
    p, app = public
    p.send("Brackenly")
    o = operator(app)
    o.post("/api/pause", json={"on": True})
    n = len(p.outbox())
    assert not p.send("Dovetide")["ok"] and len(p.outbox()) == n
    p.c.commit()
    p.readings["What does it do?"] = {"classification": "question", "words": "What does it do?", "why": "t"}
    p.gmail.add([("From", os.environ["REDIRECT_TO"])], "What does it do?", p.one("SELECT thread_id FROM send")["thread_id"])
    assert scheduler.check_replies(p.path) and not p.one("SELECT 1 FROM reply") and len(p.outbox()) == n
    assert visitor(app).get("/api/live").json()["paused"] is True
    o.post("/api/pause", json={"on": False})
    scheduler.check_replies(p.path)
    assert p.one("SELECT 1 FROM reply") and len(p.outbox()) == n + 1
    assert p.send("Dovetide")["ok"]


def test_the_real_demo_has_one_inbox_whatever_the_settings_say(monkeypatch):
    monkeypatch.setattr(config, "LOCKED", False)
    for k in ("AUTO_REPLY", "ZOHO_SYNC", "FOLLOW_UPS", "ALERT_DRAFTS", "DAILY_SEND_CAP"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("REDIRECT_TO", "somebody@else.org")
    assert cli.demo_day_settings(practice=True) == "somebody@else.org"
    assert cli.demo_day_settings(practice=False) == config.env("REDIRECT_TO") == "info@dayoneconsulting.in"
    monkeypatch.setenv("REDIRECT_TO", "somebody@else.org")                 # changed later: still the same inbox
    assert config.env("REDIRECT_TO") == "info@dayoneconsulting.in"


def test_locked_nothing_leaves_for_another_address(monkeypatch):
    from leadengine.booking import calendar as cal
    from leadengine.outreach import senders
    monkeypatch.setattr(config, "LOCKED", True)
    left = []
    monkeypatch.setattr(senders.GmailSender, "mailbox", lambda s: "me@inbox.example")
    monkeypatch.setattr(senders.GmailSender, "_api", lambda s, *a, **k: left.append(a) or {"id": "1"})
    box = senders.GmailSender()
    for to in ("ana@acme.example", "info@dayoneconsulting.in, ana@acme.example", "info@dayoneconsulting.in.example"):
        with pytest.raises(senders.SendError):
            box.send(senders.build_message(None, to, "s", "b"))
    copied = senders.build_message(None, config.DEMO_INBOX, "s", "b")
    copied["Bcc"] = "ana@acme.example"
    with pytest.raises(senders.SendError):
        box.send(copied)
    k = cal.GoogleCalendar.__new__(cal.GoogleCalendar)
    with pytest.raises(cal.Permanent):
        k.insert(None, None, "s", "d", "ana@acme.example")
    assert not left
    box.send(senders.build_message(None, config.DEMO_INBOX, "s", "b"))
    assert len(left) == 1


def test_the_public_link_is_always_the_real_demo(monkeypatch):
    started = []
    monkeypatch.setenv("PRACTICE", "on")
    monkeypatch.setattr(hosting, "prepare", lambda: None)
    monkeypatch.setattr(cli, "demo_day", lambda practice, port, host: started.append(practice))
    monkeypatch.setattr("sys.argv", ["leadengine", "host"])
    cli.main()
    assert started == [False]


# ---- the second reader ----

def test_distance():
    assert second.distance("Interested", "Interested") == 0 and second.distance("Interested", "Not interested") == 1
    assert second.distance("Hesitant", "Needs more info") == .33 and second.distance("Wrong person", "Other") == 0


def test_the_second_reader_never_sees_the_label_and_changes_nothing(live, monkeypatch):  # noqa: F811
    live.send("Brackenly")
    r, out = say(live, "Brackenly", "We have looked at a few tools already.", hesitant=True)
    asked, real = [], llm.ask_json

    def ask(prompt, **k):
        if not prompt.startswith("TASK: second_reader"):
            return real(prompt, **k)
        asked.append((prompt, k["model"]))
        return {"label": "Not interested", "why": "They have tools"}
    monkeypatch.setattr(llm, "ask_json", ask)
    n = len(live.outbox())
    assert second.read_waiting(live.path) == 1 and second.read_waiting(live.path) == 0
    got = live.one("SELECT * FROM reply WHERE id=?", r["id"])
    assert json.loads(got["second_json"])["score"] == .33 and got["reading_json"] == r["reading_json"]
    prompt, model = asked[0]
    assert len(asked) == 1 and model == second.DEFAULT_MODEL and "We have looked" in prompt
    assert json.loads(r["reading_json"])["why"] not in prompt.split("THE EMAIL THEY ANSWER:")[1] and len(live.outbox()) == n


def test_an_unusable_second_reading_is_left_out_not_invented(live, monkeypatch):  # noqa: F811
    live.send("Brackenly")
    say(live, "Brackenly", "What is it?")
    calls = []
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: calls.append(1) or {"label": "Great"})
    for _ in range(5):
        assert second.read_waiting(live.path) == 0
    assert len(calls) == second.TRIES and live.one("SELECT second_json s FROM reply")["s"] is None


# ---- the upload ----

@pytest.fixture()
def root(tmp_path, monkeypatch, path, listed):
    (tmp_path / "leadengine").mkdir()
    (tmp_path / "leadengine" / "x.py").write_text("")
    for n in ("Dockerfile", "requirements.txt", ".env", "outreach.env"):
        (tmp_path / n).write_text("TOPSECRET")
    (tmp_path / "Dockerfile").write_text("")
    (tmp_path / "requirements.txt").write_text("")
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(config, "SECRETS_DIR", tmp_path / "home")
    monkeypatch.setattr(hosting, "SEED", tmp_path / "seed")
    monkeypatch.setenv("LEADENGINE_DB", path)
    return tmp_path


def test_the_upload_holds_the_companies_and_no_keys(root):
    out = hosting.pack(log=lambda m: None)
    assert not [f for f in out.rglob("*") if f.is_file() and (b"TOPSECRET" in f.read_bytes() or f.name.endswith(".env"))]
    c = sqlite3.connect(out / "seed" / "leads.db")
    assert c.execute("SELECT name FROM company").fetchone()[0] == "Acme"
    hosting.pack(log=lambda m: None)                       # again: replaces its own folder
    (root / "mine").mkdir()
    with pytest.raises(SystemExit):
        hosting.pack(root / "mine", log=lambda m: None)    # never somebody else's


def test_settings_travel_through_input_only(root, monkeypatch, capsys):
    monkeypatch.setenv("OPERATOR_PIN", "secret-42")
    monkeypatch.setenv("LLM_API_KEY", "key-value")
    (root / "home").mkdir()
    (root / "home" / "gmail_token.json").write_text('{"refresh_token": "tok-value"}')
    calls = []
    hosting.push_settings(run=lambda cmd, **k: calls.append((cmd, k["input"])) or subprocess.CompletedProcess(cmd, 0))
    sent = {cmd[3]: value for cmd, value in calls}
    assert sent["LLM_API_KEY"] == "key-value" and b"tok-value" in base64.b64decode(sent["GMAIL_TOKEN_B64"])
    shown = capsys.readouterr().out + json.dumps([c for c, _ in calls])
    assert not any(s in shown for s in ("key-value", "secret-42", sent["GMAIL_TOKEN_B64"]))


def test_a_restart_keeps_the_demo_and_a_new_upload_replaces_only_an_unused_one(root, monkeypatch):
    for k in ("EMAIL_PROVIDER", "LEADENGINE_REPORTS"):
        monkeypatch.setenv(k, "")
    monkeypatch.setenv("OPERATOR_PIN", "")
    with pytest.raises(SystemExit):
        hosting.prepare()
    monkeypatch.setenv("OPERATOR_PIN", "secret-42")
    monkeypatch.setenv("GMAIL_TOKEN_B64", base64.b64encode(b"{}").decode())
    (root / "seed").mkdir()
    hosting.slim_copy(config.db_path(), root / "seed" / "leads.db")
    hosting.prepare()
    assert (root / "home" / "gmail_token.json").read_text() == "{}"
    here = root / "data" / "leads.db"
    with db.connect(str(here)) as c:
        c.execute("UPDATE company SET name='Changed'")
    hosting.prepare()
    name = lambda: sqlite3.connect(here).execute("SELECT name FROM company").fetchone()[0]      # noqa: E731
    assert name() == "Acme"
    with db.connect(str(here)) as c:
        c.execute("UPDATE company SET name='Changed'")
        c.execute("INSERT INTO send_attempt(key, company_id, provider, real, intended_to, subject, body) VALUES ('k',1,'x',0,'a','b','c')")
    hosting.prepare()
    assert name() == "Changed"


# ---- the page ----

def test_every_file_the_page_asks_for_is_served_without_a_sign_in(live, monkeypatch):  # noqa: F811
    import re
    monkeypatch.setenv("OPERATOR_PIN", "secret-42")
    v = visitor(web.create_app(live.path, with_scheduler=False))
    page = v.get("/live").text
    files = set(re.findall(r'(?:src|href)="(/static/[^"]+)"', page)) | set(re.findall(r"url\((/static/[^)]+)\)", v.get("/static/board.css").text))
    assert len(files) >= 6 and all(v.get(f).status_code == 200 for f in files)
    assert "https://fonts" not in page and "SIL OPEN FONT LICENSE" in v.get("/static/OFL-InstrumentSans.txt").text


def test_formatting_reaches_the_page_clean_and_only_the_operator_can_save_it(live, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPERATOR_PIN", "secret-42")
    app = web.create_app(live.path, with_scheduler=False)
    v, o = visitor(app), visitor(app)
    o.post("/api/unlock", json={"pin": "secret-42"})
    d = next(x for x in v.get("/api/live").json()["drafts"] if x["name"] == "Brackenly")
    assert d["html"] is None and d["company_id"]
    words = d["body"].split("\n")
    text = {"subject": d["subject"], "body": "ignored", "html": "".join(f"<div>{w or '<br>'}</div>" for w in words[:-1])
            + f'<div><b onclick="x()">{words[-1]}</b><script>x()</script></div>'}
    assert v.post(f"/api/drafts/{d['id']}/save", json=text).status_code == 401
    assert o.post(f"/api/drafts/{d['id']}/save", json=text).status_code == 200
    now = next(x for x in v.get("/api/live").json()["drafts"] if x["id"] == d["id"])
    old = {"subject": d["subject"], "body": d["body"] + " Changed.", "hash": d["hash"]}
    assert o.post(f"/api/drafts/{d['id']}/save", json=old).status_code == 200
    assert o.post(f"/api/drafts/{d['id']}/approve", json=old).status_code == 409                  # an old tab
    assert now["body"] == d["body"] and "<b>" in now["html"] and "onclick" not in now["html"] and "script" not in now["html"]


def test_practice_is_marked_and_only_on_the_public_page(tmp_path, monkeypatch):
    from leadengine import live
    f = tmp_path / "practice.json"
    f.write_text(json.dumps({"counters": {"sent": 1}, "conversations": [{"id": 1}], "meetings": [], "readings": [{"id": 1}], "log": [{"text": "x"}]}))
    monkeypatch.setattr(live, "PRACTICE", f)
    fresh = lambda: {"counters": {"sent": 2}, "conversations": [{"id": 1}], "meetings": [], "readings": [], "log": []}  # noqa: E731
    monkeypatch.setattr(live.config, "LOCKED", False)
    assert live.with_practice(fresh()) == fresh()
    monkeypatch.setattr(live.config, "LOCKED", True)
    s = live.with_practice(fresh())
    assert s["counters"] == {"sent": 2} and s["conversations"] == [{"id": 1}, {"id": -1, "practice": True}]    # live numbers stay live
    assert s["readings"][0]["practice"] and s["log"][0]["practice"]


def test_practice_file_holds_only_invented_people():
    from leadengine import live, rehearsal
    names = {lead[1] for lead in rehearsal.LEADS}
    p = json.loads(live.PRACTICE.read_text())
    assert {c["name"] for c in p["conversations"]} <= names and {m["name"] for m in p["meetings"]} <= names


def test_browsers_never_keep_an_old_page(live):  # noqa: F811
    v = TestClient(web.create_app(live.path, with_scheduler=False))
    assert all(v.get(u).headers["cache-control"] == "no-cache" for u in ("/live", "/evidence"))


def test_a_rehearsal_email_goes_back_to_waiting_once_and_is_really_sent_again(public, tmp_path):
    p, app = public
    o, d, until = operator(app), p.draft("Brackenly"), "2026-01-01T00:00:00Z"

    def send(did):
        w = next(x for x in o.get("/api/live").json()["drafts"] if x["id"] == did)
        assert o.post(f"/api/drafts/{did}/approve", json={"subject": w["subject"], "body": w["body"], "hash": w["hash"]}).status_code == 200
        assert o.post(f"/api/drafts/{did}/send", json={}).status_code == 200
    send(d["id"])
    n, backup = len(p.outbox()), str(tmp_path / "before.db")
    with db.connect(p.path) as c:
        assert hosting.put_back(c, "Brackenly", until, backup) is False              # sent after `until`: never touched
        c.execute("UPDATE send SET sent_at='2025-12-31T00:00:00Z' WHERE draft_id=?", (d["id"],))
        c.commit()
        assert hosting.put_back(c, "Brackenly", until, backup) is True
        assert not c.execute("PRAGMA foreign_key_check").fetchall()
    assert sqlite3.connect(backup).execute("SELECT COUNT(*) FROM send").fetchone()[0] == 1
    assert hosting.started(Path(p.path))                       # an upload still may not replace it
    s = o.get("/api/live").json()
    again = next(x for x in s["drafts"] if x["name"] == "Brackenly")
    assert (again["subject"], again["body"], again["status"]) == (d["subject"], d["body"], "pending")
    assert s["counters"]["sent"] == 0 and not s["conversations"] and not any("Sent an email" in x["text"] for x in s["log"])
    send(again["id"])
    assert len(p.outbox()) == n + 1
    with db.connect(p.path) as c:
        assert hosting.put_back(c, "Brackenly", until, backup) is False              # a restart keeps the one sent in the demo
    assert o.get("/api/live").json()["counters"]["sent"] == 1
    first = p.outbox()[0]                                 # the one email that has no send row, on purpose: the shared closing check counts the rest
    p.gmail.box.remove(first)
