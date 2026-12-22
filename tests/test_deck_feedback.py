"""Session 3 alignment: disagreement score, correction = before + after + why, hook/body/CTA, filtered hybrid
retrieval with a score floor, weekly rates per recipient type, fixed rules."""
import json

from leadengine import db
from leadengine.learning import disagreement, memory, parts, retrieval
from leadengine.outreach import drafter, review, sending

AI = ("Subject: Acme + compliance\n\nHi Ana,\n\nCongrats on the Series A, it is a big step for the team.\n\n"
      "Sprinto automates SOC 2 evidence so audits stop eating engineering time.\n\nWorth a 15-minute call next week?\n\nBest,\nSam")


def test_deck_score_rules():
    assert disagreement.deck_score(AI, AI) == (0.0, "untouched")
    s, o = disagreement.deck_score(AI, AI.replace("Congrats on the Series A, it is a big step for the team.",
                                                   "Saw the GRC Manager opening."))
    assert o == "edited" and 0 < s < 100
    assert disagreement.deck_score(AI, AI, rejected=True) == (100.0, "rejected")


def test_parts_split_and_compare():
    p = parts.split(AI)
    assert p["subject"] == "Acme + compliance"
    assert p["hook"].startswith("Congrats") and p["cta"].startswith("Worth") and "automates" in p["body"]
    c = parts.compare(AI, AI.replace("Congrats on the Series A, it is a big step for the team.", "Saw your GRC Manager post."))
    assert c["hook_changed"] == 1 and c["body_changed"] == 0 and c["cta_changed"] == 0


def _send(conn, cid, edit=None, why=None):
    did = drafter.create_draft(conn, cid, "outreach")
    d = review.get(conn, did)
    body = edit(d["body"]) if edit else d["body"]
    review.approve(conn, did, d["subject"], body, why=why)
    res = sending.send_draft(conn, did, learn_async=False)
    assert res["ok"], res
    return did


def test_send_records_outcome_with_why_and_memory_fields(conn, listed):
    did = _send(conn, listed, edit=lambda b: b.replace("Worth", "Open to"), why="softer ask for a compliance lead")
    o = db.one(conn.execute("SELECT * FROM review_outcome WHERE draft_id=?", (did,)))
    assert o["outcome"] == "edited" and o["segment"] == "Security / compliance head" and o["why"].startswith("softer")
    m = db.one(conn.execute("SELECT * FROM email_memory"))
    assert m["why"].startswith("softer") and m["segment"] == "Security / compliance head" and m["stage"] == "Series A"
    assert json.loads(m["embedding"]) and m["situation"]


def test_reject_scores_100(conn, listed):
    did = drafter.create_draft(conn, listed, "outreach")
    review.reject(conn, did, note="too salesy", tags=["too_pushy"])
    o = db.one(conn.execute("SELECT * FROM review_outcome WHERE draft_id=?", (did,)))
    assert o["outcome"] == "rejected" and o["score"] == 100 and "too salesy" in o["why"] and "Too pushy" in o["why"]


def _other_company(conn, name, stage, title, tier):
    cid, _ = db.add_company(conn, f"{name.lower()}.example", name, "paste", f"https://news.example/{name}",
                            f"{name} raises {stage}", stage, "$20M")
    db.add_evidence(conn, cid, "compliance_hiring", "True", f"https://{name.lower()}.example/careers", "GRC Manager",
                    positive=True)
    db.set_company_status(conn, cid, "qualified")
    conn.execute("INSERT INTO contact(company_id, name, title, tier, email, email_source, email_status, is_primary)"
                 " VALUES (?,?,?,?,?,?,?,1)", (cid, "Lee Park", title, tier, f"lee@{name.lower()}.example", "hunter", "valid"))
    conn.commit()
    return cid


def test_retrieval_filters_by_stage_before_meaning(conn, listed):
    other = _other_company(conn, "Betaco", "Series C", "Head of Compliance", 1)
    _send(conn, other, edit=lambda b: b.replace("Worth", "Open to"), why="x")
    company = db.get_company(conn, listed)
    contact = db.one(conn.execute("SELECT * FROM contact WHERE company_id=?", (listed,)))
    got = retrieval.retrieve(conn, company, contact, "outreach", None)
    assert got["trace"] == [] and "nothing passed" in got["scope"]        # a Series C email never informs a Series A one


def test_retrieval_same_stage_and_segment_passes_pairs_with_why(conn, listed):
    other = _other_company(conn, "Gammaco", "Series A", "Head of Compliance", 1)
    _send(conn, other, edit=lambda b: b.replace("Worth", "Open to"), why="softer ask for compliance leads")
    company = db.get_company(conn, listed)
    contact = db.one(conn.execute("SELECT * FROM contact WHERE company_id=?", (listed,)))
    got = retrieval.retrieve(conn, company, contact, "outreach", None)
    assert len(got["trace"]) == 1 and "same stage (Series A) and recipient" in got["scope"]
    assert "why: softer ask" in got["corrections_block"] and "before:" in got["corrections_block"]


def test_retrieval_score_floor(conn, listed, monkeypatch):
    other = _other_company(conn, "Deltaco", "Series A", "Head of Compliance", 1)
    _send(conn, other)
    monkeypatch.setattr(retrieval, "SCORE_FLOOR", 1.01)
    company = db.get_company(conn, listed)
    contact = db.one(conn.execute("SELECT * FROM contact WHERE company_id=?", (listed,)))
    got = retrieval.retrieve(conn, company, contact, "outreach", None)
    assert got["trace"] == [] and "score floor" in got["scope"]


def test_weekly_min_n_and_tripwire(conn, listed):
    for i in range(5):
        did = drafter.create_draft(conn, listed, "outreach")
        review.reject(conn, did, note=f"no {i}")
    w = disagreement.weekly(conn, min_n=5, tripwire=40)
    cell = w["cells"][-1]
    assert cell["n"] >= 5 and cell["score"] == 100 and cell["tripwire"] and cell["reject_rate"] == 100
    w2 = disagreement.weekly(conn, min_n=50)
    assert w2["cells"][-1]["score"] is None                              # not shown below N


def test_customer_list_drops_and_blocks(path, conn, listed):
    from fastapi.testclient import TestClient
    from leadengine import web
    c = TestClient(web.create_app(path, with_scheduler=False), base_url="http://127.0.0.1:8000")
    did = drafter.create_draft(conn, listed, "outreach")
    conn.commit()
    r = c.post("/api/customers", json={"text": "acme.example"}).json()
    assert r["dropped"] == ["Acme"]
    blocks = c.get(f"/api/drafts/{did}").json()["gate"]["blocks"]
    assert any("customer" in b.lower() for b in blocks)
    assert c.get("/api/learning").json()["fixed_rules"]
