"""Timeline, simulated history and the Zoho copy. All offline: Zoho is a practice one."""
import stat

import httpx
import pytest

from leadengine import config, db, scheduler, timeline, zoho
from leadengine.sandbox import demo, history
from leadengine.sandbox.zoho import FakeZoho


@pytest.fixture
def z(path, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SECRETS_DIR", tmp_path / "keys")
    monkeypatch.setenv("REDIRECT_TO", "me@test.example")
    monkeypatch.setattr(demo, "ZOHO", FakeZoho())
    zoho._token.clear()
    yield demo.ZOHO
    zoho._token.clear()


def book(conn, stage="meeting_booked", at="2026-12-24T13:30:00+05:30", site="acme.com"):
    cid, _ = db.add_company(conn, site, "Acme", "test")
    conn.execute("INSERT INTO crm_record(company_id, contact_name, contact_email, stage, meeting_at, notes) VALUES (?,?,?,?,?,?) "
                 "ON CONFLICT(company_id) DO UPDATE SET stage=excluded.stage, meeting_at=excluded.meeting_at",
                 (cid, "Asha Rao", "asha@acme.com", stage, at, "Call booked"))
    conn.commit()
    return cid


def row(conn):
    return db.one(conn.execute("SELECT * FROM crm_sync"))


def test_off_by_default_and_rehearsal_needs_its_own_switch(z, path, monkeypatch):
    monkeypatch.setattr(config, "DEMO", False)
    monkeypatch.delenv("ZOHO_SYNC", raising=False)
    with db.connect(path) as c:
        book(c)
        db.set_setting(c, "dataset", "real")
        assert "switched off" in zoho.sync(c)["error"]
        monkeypatch.setenv("ZOHO_SYNC", "on")
        assert "not connected" in zoho.sync(c)["error"]
        db.set_setting(c, "dataset", "dummy")
        assert "fictional" in zoho.sync(c)["error"]
        monkeypatch.setenv("ZOHO_SYNC", "all")
        assert "not connected" in zoho.sync(c)["error"]
    assert z.calls == []


def test_book_move_cancel_is_one_lead_and_one_meeting(z, path):
    with db.connect(path) as c:
        book(c)
        assert zoho.sync(c)["synced"] == 1
        assert zoho.sync(c)["synced"] == 0
        book(c, at="2026-12-24T13:45:00+05:30")
        zoho.sync(c)
        assert [e["Start_DateTime"] for e in z.Events.values()] == ["2026-12-24T13:45:00+05:30"]
        book(c, stage="declined", at=None)
        zoho.sync(c)
    (lead,), (event,) = z.Leads.values(), z.Events.values()
    assert lead["Lead_Status"] == "Lost Lead" and event["Event_Title"].startswith("Cancelled")


def test_nobody_can_be_mailed(z, path):
    with db.connect(path) as c:
        book(c)
        zoho.sync(c)
    sent = [b for m, _, b in z.calls if m != "token"]
    assert "asha@acme.com" not in str(sent) and "Participants" not in str(sent)
    assert all(b["trigger"] == [] for b in sent)
    lead = next(iter(z.Leads.values()))
    assert lead["Email"] == "me+le-acme-com@test.example" and lead["Email_Opt_Out"] is True


def test_refused_link_and_required_venue(z, path):
    z.links = False
    z.fail = [("Events", httpx.Response(400, json={"data": [{"code": "MANDATORY_NOT_FOUND", "status": "error", "message": "x",
                                                                "details": {"api_name": "Meeting_Venue"}}]}))]
    with db.connect(path) as c:
        book(c)
        assert zoho.sync(c)["synced"] == 1
    (event,) = z.Events.values()
    assert event["Meeting_Venue"] == "Online" and "What_Id" not in event


def test_a_lost_lead_answer_is_repeated_safely(z, path):
    z.fail = [("Leads", httpx.ReadTimeout("slow"))]
    with db.connect(path) as c:
        book(c)
        assert zoho.sync(c)["failed"] == 1
        assert zoho.sync(c)["synced"] == 1
    assert len(z.Leads) == len(z.Events) == 1


def test_a_lost_meeting_answer_waits_for_you(z, path):
    z.fail = [("Events", httpx.ReadTimeout("slow"))]
    with db.connect(path) as c:
        cid = book(c)
        zoho.sync(c)
        zoho.sync(c, by_hand=True)
        assert row(c)["status"] == "unclear" and len(z.Events) == 1
        z.Events.clear()
        assert zoho.sync(c, only=cid)["synced"] == 1
    assert len(z.Events) == 1


def test_gives_up_after_five_tries_until_asked(z, path):
    with db.connect(path) as c:
        book(c)
        for _ in range(7):
            z.fail = [("Leads", httpx.Response(500))]
            zoho.sync(c)
        assert row(c)["tries"] == zoho.MAX_TRIES
        z.fail = []
        assert zoho.sync(c)["synced"] == 0 and zoho.sync(c, by_hand=True)["synced"] == 1


def test_permission_problem_stops_everything(z, path):
    z.fail = [("Leads", httpx.Response(401, json={"code": "OAUTH_SCOPE_MISMATCH", "status": "error"}))]
    with db.connect(path) as c:
        book(c)
        book(c, site="other.com")
        assert "OAUTH_SCOPE_MISMATCH" in zoho.sync(c)["error"]
    assert len([x for x in z.calls if x[0] != "token"]) == 1


def test_expired_access_is_renewed_once(z, path):
    z.fail = [("Leads", httpx.Response(401, json={"code": "INVALID_TOKEN", "status": "error"}))]
    with db.connect(path) as c:
        book(c)
        assert zoho.sync(c)["synced"] == 1
    assert len([x for x in z.calls if x[0] == "token"]) == 2


def test_deleted_in_zoho_is_made_again(z, path):
    with db.connect(path) as c:
        book(c)
        zoho.sync(c)
        z.Leads.clear(), z.Events.clear()
        book(c, at="2026-12-25T10:00:00+05:30")
        assert zoho.sync(c)["synced"] == 1
    assert len(z.Leads) == len(z.Events) == 1


def test_token_never_goes_to_another_host():
    for bad in ("https://evil.example", "https://www.zohoapis.in.evil.example", "http://www.zohoapis.in", None):
        with pytest.raises(zoho.Stop):
            zoho._api_domain(bad)


def test_zoho_auth_hides_and_protects(z, monkeypatch, capsys):
    answers = iter(["CID-1", "SECRET-2", "CODE-3"])
    monkeypatch.setattr(zoho.getpass, "getpass", lambda *_: next(answers))
    zoho.zoho_auth()
    out = capsys.readouterr().out
    assert not any(x in out for x in ("CID-1", "SECRET-2", "CODE-3"))
    f = zoho.token_file()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and stat.S_IMODE(f.parent.stat().st_mode) == 0o700
    assert "CODE-3" not in f.read_text()


def test_zoho_auth_saves_nothing_when_refused(z, monkeypatch):
    z.fail = [("token", httpx.Response(200, json={"error": "invalid_code"}))]
    monkeypatch.setattr(zoho.getpass, "getpass", lambda *_: "x")
    with pytest.raises(SystemExit, match="invalid_code"):
        zoho.zoho_auth()
    assert not zoho.token_file().exists()


def test_a_zoho_crash_never_fails_the_reply_check(z, path, monkeypatch):
    monkeypatch.setattr(zoho, "sync", lambda *a, **k: 1 / 0)
    scheduler.copy_to_zoho(path)


def test_history_is_only_for_the_sandbox(path):
    with db.connect(path) as c:
        db.mark_dataset(c, "dummy")
    with pytest.raises(SystemExit):
        history.build(path)


def test_history_and_story_timeline(z, tmp_path):
    p = demo.setup(str(tmp_path / "demo.db"))
    assert history.build(p, log=lambda m: None) == 50
    from leadengine.learning import disagreement
    with db.connect(p) as c:
        cells = disagreement.weekly(c)["cells"]
        assert len({x["week"] for x in cells}) == 5 and all(x["score"] is not None for x in cells)
        by = {}
        for x in cells:
            by.setdefault(x["segment"], []).append((x["week"], x["score"]))
        for v in by.values():
            scores = [s for _, s in sorted(v)]
            assert scores == sorted(scores, reverse=True), scores
        assert not c.execute("SELECT 1 FROM send WHERE real=1").fetchone()
    demo.run_story(p, log=lambda m: None)
    with db.connect(p) as c:
        cid = c.execute("SELECT company_id FROM booking").fetchone()[0]
        assert c.execute("SELECT COUNT(*) FROM draft WHERE status='pending' AND kind LIKE 'follow%'").fetchone()[0] == 0
        T = timeline.build(c, cid)
        titles = [t["title"] for t in T]
        assert [t["at"] for t in T] == sorted(t["at"] for t in T)
        want = ["Company found", "Website researched", "First email drafted", "First email sent (dry run)", "They want a call", "Times offered",
                "Call booked", "Copied to Zoho CRM"]
        assert [titles.index(w) for w in want] == sorted(titles.index(w) for w in want), titles
        print(*T, *cells, sep="\n")


def test_a_no_to_the_times_is_not_shown_as_a_no(path):
    with db.connect(path) as c:
        cid, _ = db.add_company(c, "acme.com", "Acme", "test")
        ins = "INSERT INTO reply(company_id, body, classification, received_at) VALUES (?,?,'not_interested',?)"
        c.execute(ins, (cid, "No thanks", "2026-12-22T10:00:00Z"))
        b = c.execute("INSERT INTO booking(company_id, state_json) VALUES (?,'{}')", (cid,)).lastrowid
        c.execute("INSERT INTO booking_message(booking_id, provider, real, subject, body, at) VALUES (?,'dryrun',0,'s','- Wed 23 Dec','2026-12-22T11:00:00Z')", (b,))
        c.execute(ins, (cid, "None of these work", "2026-12-22T12:00:00Z"))
        assert [t["title"] for t in timeline.build(c, cid) if t["who"] == "them"] == ["They said no", "They replied"]
