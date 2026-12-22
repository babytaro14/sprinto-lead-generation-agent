import time

from fastapi.testclient import TestClient

from leadengine import web
from leadengine.outreach import drafter


def client(path):
    return TestClient(web.create_app(path, with_scheduler=False), base_url="http://127.0.0.1:8000")


def test_cross_origin_post_refused(path):
    c = client(path)
    r = c.post("/api/suppression", json={"value": "x@evil.example"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert c.post("/api/suppression", json={"value": "x@ok.example"}, headers={"Origin": "http://127.0.0.1:8000"}).status_code == 200


def test_review_flow_approve_then_send(path, conn, listed):
    did = drafter.create_draft(conn, listed, "outreach")
    conn.commit()
    c = client(path)
    d = c.get(f"/api/drafts/{did}").json()
    assert d["status"] == "pending" and d["gate"]["blocks"]
    assert c.post(f"/api/drafts/{did}/send", json={}).status_code == 400            # not approved: refused
    stale = {"subject": d["subject"], "body": d["body"] + " edited elsewhere", "hash": "0" * 16}
    assert c.post(f"/api/drafts/{did}/approve", json=stale).status_code == 409       # stale form: refused
    ok = {"subject": d["subject"], "body": d["body"].replace("Worth", "Open to"), "hash": d["hash"]}
    a = c.post(f"/api/drafts/{did}/approve", json=ok).json()
    assert a["status"] == "approved" and a["body"] == ok["body"]
    s = c.post(f"/api/drafts/{did}/send", json={}).json()
    assert s["ok"] and not s["real"]
    assert c.get("/api/companies").json()[0]["status"] == "contacted"
    for _ in range(40):                       # learning capture runs in a background thread
        if c.get("/api/learning").json()["memory"]:
            break
        time.sleep(0.05)
    assert len(c.get("/api/learning").json()["memory"]) == 1
