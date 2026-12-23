"""The live page's refresh buttons: search in a copy, add in one step, never touch a conversation."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from leadengine import db, live as page, pipeline, scan, web
from tests.test_auto import live  # noqa: F401
from tests.test_full_rehearsal import play  # noqa: F401
from tests.test_reply_reliability import gmail  # noqa: F401


def company(c, site, name, fit=1, status="qualified"):
    cid, _ = db.add_company(c, site, name, "paste", f"https://news.example/{name}", f"{name} raises $10M Series A", "Series A", "$10M")
    db.add_evidence(c, cid, "enterprise_focus", "True", f"https://{site}/", "Built for enterprise", positive=True)
    db.set_company_status(c, cid, status)
    db.update_company(c, cid, icp_fit=fit, score=80)
    k = c.execute("INSERT INTO contact(company_id, name, title, tier, email, email_source, email_status, is_primary) VALUES (?,?,?,1,?,?,?,1)",
                  (cid, "Ana Diaz", "CISO", f"ana@{site}", "hunter", "valid")).lastrowid
    c.execute("INSERT INTO draft(company_id, contact_id, kind, subject, body, ai_subject, ai_body) VALUES (?,?,'outreach','Hi','A body of some length','Hi','A body')", (cid, k))
    db.set_setting(c, f"evidence:{cid}", {"_people": [name]})
    c.commit()
    return cid


@pytest.fixture()
def two(tmp_path):
    a, b = str(tmp_path / "found.db"), str(tmp_path / "real.db")
    with db.connect(b) as c:
        company(c, "old.example", "Old", fit=0, status="flagged")
        c.execute("DELETE FROM draft")
        c.execute("DELETE FROM contact")
    with db.connect(a) as c:
        company(c, "pad.example", "Pad")
        company(c, "new.example", "New")
        company(c, "old.example", "Old")
    return a, b


def test_merge_adds_new_companies_whole_and_only_once(two):
    a, b = two
    with db.connect(b) as c:
        assert scan.merge(a, c) == ["Pad", "New"]
        r = db.one(c.execute("SELECT c.name, k.email, d.status, d.contact_id=k.id ok FROM company c JOIN contact k ON k.company_id=c.id "
                             "JOIN draft d ON d.company_id=c.id JOIN evidence e ON e.company_id=c.id WHERE c.website='new.example'"))
        assert r == {"name": "New", "email": "ana@new.example", "status": "pending", "ok": 1}
        assert not db.one(c.execute("SELECT icp_fit FROM company WHERE name='Old'"))["icp_fit"]           # a search never overrules
        new = c.execute("SELECT id FROM company WHERE name='New'").fetchone()[0]
        assert db.get_setting(c, f"evidence:{new}") == {"_people": ["New"]}
        assert scan.merge(a, c) == []
        assert scan.merge(a, c, passed=True) == ["Old"] and scan.merge(a, c, passed=True) == []           # an upload does
        assert c.execute("SELECT COUNT(*) FROM draft").fetchone()[0] == 3


def test_scan_works_in_a_copy_and_then_adds(two, monkeypatch):
    _, b = two
    seen = []
    monkeypatch.setattr(pipeline, "collect_news", lambda c, *a: seen.append(c.execute("PRAGMA database_list").fetchone()[2]) or [])
    monkeypatch.setattr(scan, "further", lambda path, fields: [])
    monkeypatch.setattr(pipeline, "stage1", lambda *a: [{"company": "Fresh"}])
    monkeypatch.setattr(pipeline, "add_candidates", lambda c, *a: db.add_company(c, "fresh.example", "Fresh", "paste", "https://n.example/f"))

    def research(c, cid, log):
        with db.connect(b) as other:                                 # the real database is free meanwhile
            db.set_setting(other, "written_during_scan", "yes")
        db.add_evidence(c, cid, "enterprise_focus", "True", "https://fresh.example/", "Enterprise", positive=True)
        db.set_company_status(c, cid, "qualified")
        db.update_company(c, cid, icp_fit=1, score=75)
    monkeypatch.setattr(scan.research, "research", research)
    monkeypatch.setattr(pipeline, "rank_and_contact", lambda *a: None)
    assert scan.search_now(b)["fit"] == ["Fresh"]
    assert seen and seen[0] != b
    with db.connect(b) as c:
        assert c.execute("SELECT 1 FROM settings WHERE key='written_during_scan'").fetchone()


def test_one_scan_at_a_time_and_a_failure_changes_nothing(two, monkeypatch):
    go = threading.Event()

    def broken(path):
        go.wait(5)
        raise RuntimeError("secret detail")
    monkeypatch.setattr(scan, "search_now", broken)
    assert scan.start(two[1]) and not scan.start(two[1])
    go.set()
    for _ in range(100):
        if not scan.state["running"]:
            break
        time.sleep(.02)
    assert "Nothing was changed" in scan.state["error"] and "secret" not in scan.state["error"]
    assert not pipeline.is_running()


def test_buttons_need_the_pin_and_respect_pause(live, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPERATOR_PIN", "test-pin-123")
    app = web.create_app(live.path, with_scheduler=False)
    v, o = TestClient(app), TestClient(app)
    assert v.post("/api/scan", json={}).status_code == 401 and v.post("/api/replies/check", json={}).status_code == 401
    o.post("/api/unlock", json={"pin": "test-pin-123"})
    assert o.post("/api/scan", json={}).status_code == 400           # practice companies
    assert o.post("/api/replies/check", json={}).json() == {"new": 0}
    o.post("/api/pause", json={"on": True})
    assert o.post("/api/replies/check", json={}).status_code == 409


def test_rubric_points_add_up(listed, conn):
    import json
    from leadengine import rubric
    bd = {k: {"points": 0, "max": m, "known": True, "parts": []} for k, m in rubric.WEIGHTS.items()}
    bd["growth_momentum"] |= {"points": 10, "parts": [{"dim": "funding_stage", "points": 7}, {"dim": "company_size", "points": 3}]}
    conn.execute("UPDATE company SET breakdown_json=?, score=10, icp_fit=1 WHERE id=?", (json.dumps(bd), listed))
    c = next(x for x in page.companies(conn) if x["id"] == listed)
    assert sum(r["points"] for r in c["rubric"]) == c["score"] == 10 and len(c["rubric"]) == 6
    assert ("Series A", 7) in [tuple(w) for r in c["rubric"] for w in r["why"]]
