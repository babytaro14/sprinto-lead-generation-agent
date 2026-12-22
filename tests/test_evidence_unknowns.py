"""Unknown vs negative evidence, buyer-only sensitive-data points, and unresolved websites kept for triage.

Offline: synthetic pages served by a fake fetch_page, no LLM, no search, a temporary database (conftest `path`).
"""
import pytest
from fastapi.testclient import TestClient

from leadengine import config, db, evidence as E, fetch, pipeline, research, resolve, rubric, search, web

BENEFITS = ("Why join us. Premium health coverage: top-tier medical, dental and vision insurance for your peace of mind. "
            "401(k)/pension contributions. Life insurance and disability insurance. Generous PTO.")


# ---- sensitive-buyer points need buyer context ---------------------------------------------------------------
def test_employee_benefits_earn_no_sensitive_buyer_points():
    ev = E.new_evidence()
    E.extract_rules(ev, "careers", "https://x.example/careers", BENEFITS, company="X")
    assert ev["regulated_data"]["areas"] == []
    assert rubric.score(ev, "Series C")[1]["security_sensitive"]["points"] == 0


def test_buyer_context_still_earns_the_points():
    ev = E.new_evidence()
    E.extract_rules(ev, "home", "https://x.example/",
                    "Built for banks and credit unions. Our customers run payments and lending on our platform.",
                    company="X")
    assert ev["regulated_data"]["areas"] == ["Financial services"]
    assert rubric.score(ev, "Series C")[1]["security_sensitive"]["points"] == 7


def test_benefits_quote_from_the_model_is_rejected():
    ev = E.new_evidence()
    data = {"regulated_data": {"areas": ["Financial services", "Healthcare (HIPAA)"],
                               "evidence": "medical, dental and vision insurance for your peace of mind"}}
    E.merge_ai(ev, data, "https://x.example/careers", BENEFITS, "X", "careers")
    assert ev["regulated_data"]["areas"] == []


def test_a_product_page_behind_a_security_link_is_not_a_security_page():
    assert not E.looks_like_security_page("https://x.example/act/", "Act | X",
                                          "Automate network changes. Contact sales. Get started.")
    assert E.looks_like_security_page("https://x.example/security", "Security", "")
    assert E.looks_like_security_page("https://x.example/how-we-work", "How we work",
                                      "Data is encrypted at rest. Annual penetration test. Incident response plan.")


def test_ceiling_counts_only_unknown_signals():
    ev = E.new_evidence()
    E.set_bool(ev, "enterprise_focus", True, "enterprise plan with SSO", "https://x.example/")
    total, bd, _, _ = rubric.score(ev, "Series C")
    assert total == 22                       # 15 enterprise + 7 Series C
    assert "certification_gap" in rubric.unknown_signals(bd) and "cloud_native" in rubric.unknown_signals(bd)
    assert rubric.ceiling(total, bd) > rubric.REVIEW and rubric.at_stake(total, bd) == "review"


# ---- the research loop -----------------------------------------------------------------------------------
HOME = ("Network intelligence for enterprise teams. Enterprise plan with SSO and SAML. Contact sales. Book a demo. "
        "Trusted by platform teams at companies of every size. Integrates with your tools via our API.")
ACT = "Act. Automate network changes safely. Contact sales. Get started."
CAREERS = "Careers at Netco\nEnterprise Account Executive\nSenior Backend Engineer\nProduct Designer\n" + BENEFITS
SECURITY_NO_CERT = ("Security at Netco. Data is encrypted in transit and at rest. We run an annual penetration test "
                    "and keep an incident response plan. Report a vulnerability to our team.")
ABOUT = "About Netco. We help network engineers keep an accurate model of their infrastructure. Founded in 2020."


def fake_site(pages, monkeypatch, boards=None):
    """pages: url -> Page fields (status defaults to ok). Anything else is a 404."""
    calls = []

    def fetch_page(conn, url, *a, **k):
        calls.append(url)
        p = pages.get(url)
        if p is None:
            return fetch.Page(url, "not_found", 404, url)
        if isinstance(p, str):
            p = {"text": p}
        return fetch.Page(url, p.get("status", "ok"), p.get("code", 200), url, p.get("title", ""), p.get("text", ""),
                          p.get("links", []), p.get("note", ""))

    monkeypatch.setattr(fetch, "fetch_page", fetch_page)
    monkeypatch.setattr(config, "llm_enabled", lambda: False)
    monkeypatch.setattr(search, "serper", lambda *a, **k: [])
    monkeypatch.setattr(research, "jobs_from_board", lambda conn, board, slug, **k: (boards or {}).get((board, slug)))
    return calls


def add(conn, host="netco.example", stage="Series C"):
    cid, _ = db.add_company(conn, host, "Netco", "rss", "https://news.example/netco", f"Netco raises $85M {stage}",
                            stage, "$85M")
    conn.commit()
    return cid


def evidence_rows(conn, cid):
    return {(e["dim"], e["answer"]) for e in db.evidence_for(conn, cid)}


def test_unknown_certification_keeps_a_low_score_for_review(conn, monkeypatch):
    """NetBox case: /act/ behind a 'security' link, the real security pages unreadable, benefits on careers."""
    host = "netco.example"
    calls = fake_site({
        f"https://{host}/": {"text": HOME, "links": [(f"https://{host}/act/", "Security & compliance"),
                                                    (f"https://{host}/careers/", "Careers")]},
        f"https://{host}/act/": {"text": ACT, "title": "Act | Netco"},
        f"https://{host}/careers/": CAREERS,
        f"https://trust.{host}/": {"status": "error", "code": None, "note": "private or unresolvable address"},
        f"https://{host}/security": {"status": "blocked", "code": 403, "note": "bot challenge: stopped, not bypassed"},
    }, monkeypatch)
    cid = add(conn, host)
    assert research.research(conn, cid, log=lambda *a: None) == "flagged"
    c = db.get_company(conn, cid)
    flags = db.company_flags(c)
    assert c["score"] < rubric.REVIEW                       # thresholds unchanged: still under 40 ...
    assert "evidence_gaps" in flags and "needs_review" in flags and c["status"] != "dropped"   # ... but kept
    assert not c["disqualifier"] and not c["icp_fit"]
    ev = research.load_evidence(conn, cid)
    assert ev["compliance"]["value"] is None                # unknown, not "not mentioned"
    assert ev["regulated_data"]["areas"] == []              # no points for 401(k) / health insurance
    note = next(e["answer"] for e in db.evidence_for(conn, cid) if e["dim"] == "research_note")
    assert "certification gap" in note and "could reach" in note
    assert len(calls) <= research.MAX_EXTRA_FETCHES + 1     # page cap unchanged


def test_checked_and_empty_signals_are_negative_and_drop(conn, monkeypatch):
    """Same company, but the security page, job descriptions and about page were read and show nothing.
    (Homepage without 'via our API', so no partial cloud-delivery credit: see test_scoring_partial.)"""
    host = "netco.example"
    jd = "We build Go services and a React front end. You will own reliability for our core product. " * 4
    fake_site({
        f"https://{host}/": {"text": HOME.replace(" Integrates with your tools via our API.", ""), "links": [(f"https://{host}/security", "Security"),
                                                    (f"https://{host}/about", "About"),
                                                    ("https://boards.greenhouse.io/netco", "Open roles")]},
        f"https://{host}/security": {"text": SECURITY_NO_CERT, "title": "Security"},
        f"https://{host}/about": ABOUT,
        f"https://{host}/careers": "Careers. See our open roles.",
    }, monkeypatch, boards={("greenhouse", "netco"): (["Backend Engineer", "Designer", "Product Manager"],
                                                      [jd, jd, jd], "https://boards.greenhouse.io/netco")})
    cid = add(conn, host)
    status = research.research(conn, cid, log=lambda *a: None)
    c = db.get_company(conn, cid)
    ev = research.load_evidence(conn, cid)
    assert ev["compliance"]["value"] == "not_mentioned"     # a real security page with no certification
    assert ev["cloud_stack"]["value"] is False              # job descriptions read, no cloud named
    assert ev["regulated_data"]["value"] is False           # home + about read, no regulated buyers
    total, bd, _, _ = rubric.score(ev, "Series C")
    assert rubric.unknown_signals(bd) == [] and c["score"] == total
    assert total < rubric.REVIEW and status == "dropped" and "evidence_gaps" not in db.company_flags(c)
    assert ("cloud_stack", "False") in evidence_rows(conn, cid)


def test_no_security_page_at_all_is_negative_evidence(conn, monkeypatch):
    host = "netco.example"
    fake_site({f"https://{host}/": HOME, f"https://{host}/careers": CAREERS}, monkeypatch)   # everything else 404s
    cid = add(conn, host)
    research.research(conn, cid, log=lambda *a: None)
    ev = research.load_evidence(conn, cid)
    assert ev["compliance"]["value"] == "not_mentioned"
    assert "security_absent" in ev["_checked"]


def test_disqualifiers_still_win_over_evidence_gaps(conn, monkeypatch):
    host = "netco.example"
    fake_site({f"https://{host}/": HOME + " We are SOC 2 Type II certified and audited annually."}, monkeypatch)
    cid = add(conn, host)
    assert research.research(conn, cid, log=lambda *a: None) == "dropped"
    c = db.get_company(conn, cid)
    assert c["disqualifier"].startswith("Already certified") and "evidence_gaps" not in db.company_flags(c)


# ---- unresolved websites stay visible ------------------------------------------------------------------
def candidate(name="Mysteryco"):
    from datetime import datetime, timezone
    return {"source": "rss", "key": "k1", "title": f"{name} raises $20M Series A", "link": "https://news.example/m",
            "published": datetime.now(timezone.utc), "company": name, "stage": "Series A", "amount": "$20M",
            "b2b": True}


def test_unresolved_website_is_kept_not_guessed(conn, monkeypatch):
    c = candidate()
    conn.execute("INSERT INTO feed_item(source, item_key, title, link, company_name, stage, amount, status)"
                 " VALUES (?,?,?,?,?,?,?,'unresolved')", (c["source"], c["key"], c["title"], c["link"], c["company"],
                                                          c["stage"], c["amount"]))
    monkeypatch.setattr(resolve, "resolve_website", lambda *a, **k: (None, "website not found; add it by hand"))
    stats = {}
    pipeline.add_candidates(conn, [c], None, lambda *a: None, stats)
    assert stats["website_not_found"] == 1 and stats["shortlisted"] == 0
    assert conn.execute("SELECT COUNT(*) FROM company").fetchone()[0] == 0          # nothing guessed
    items = pipeline.unresolved_items(conn)
    assert [i["company_name"] for i in items] == ["Mysteryco"] and items[0]["skip_reason"].startswith("website not found")

    with pytest.raises(ValueError):
        pipeline.set_website_by_hand(conn, items[0]["id"], "linkedin.com/company/mysteryco")
    with pytest.raises(ValueError):
        pipeline.set_website_by_hand(conn, items[0]["id"], "not a website")
    cid, created = pipeline.set_website_by_hand(conn, items[0]["id"], "https://www.mysteryco.example/")
    co = db.get_company(conn, cid)
    assert created and co["website"] == "mysteryco.example" and co["status"] == "new" and co["funding_stage"] == "Series A"
    assert pipeline.unresolved_items(conn) == []


def test_unresolved_api_lists_and_dismisses(path, conn):
    conn.execute("INSERT INTO feed_item(source, item_key, title, link, company_name, stage, status, skip_reason)"
                 " VALUES ('rss','k2','Nameless raises Series B','https://news.example/n','Nameless','Series B',"
                 "'unresolved','website not found; add it by hand')")
    conn.commit()
    client = TestClient(web.create_app(path, with_scheduler=False), base_url="http://127.0.0.1:8000")
    items = client.get("/api/unresolved").json()
    assert [i["company_name"] for i in items] == ["Nameless"]
    r = client.post(f"/api/unresolved/{items[0]['id']}/website", json={"website": "twitter.com", "research": False})
    assert r.status_code == 400
    assert client.post(f"/api/unresolved/{items[0]['id']}/dismiss").status_code == 200
    assert client.get("/api/unresolved").json() == []


def test_softer_rules_move_the_same_company_to_review(conn, monkeypatch):
    """With 'via our API' on the homepage (+5 cloud delivery) and 3 job-board roles (+2), it reaches 41: Review."""
    host = "netco.example"
    jd = "We build Go services and a React front end. You will own reliability for our core product. " * 4
    fake_site({
        f"https://{host}/": {"text": HOME, "links": [(f"https://{host}/security", "Security"),
                                                    ("https://boards.greenhouse.io/netco", "Open roles")]},
        f"https://{host}/security": {"text": SECURITY_NO_CERT, "title": "Security"},
    }, monkeypatch, boards={("greenhouse", "netco"): (["Backend Engineer", "Designer", "Product Manager"],
                                                      [jd, jd, jd], "https://boards.greenhouse.io/netco")})
    cid = add(conn, host)
    assert research.research(conn, cid, log=lambda *a: None) == "flagged"
    c = db.get_company(conn, cid)
    assert c["score"] == 41 and c["tier"] == "Review" and "needs_review" in db.company_flags(c) and not c["icp_fit"]
    assert ("cloud_delivery", "True") in evidence_rows(conn, cid)       # the point has a stored quote
