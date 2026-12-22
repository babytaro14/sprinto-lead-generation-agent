"""Research fetch order: links found on the site before guessed routes, without starving the certification check
(a disqualifier) or careers / job-board evidence, and never more than the homepage + 4 fetches.

Offline: synthetic pages from a fake fetch_page, fake ATS feeds, no LLM, no search, temporary database.
"""
from leadengine import config, db, fetch, research, rubric, search

H = "acme.example"
HOME = ("Compliance-ready analytics for enterprise teams. Enterprise plan with SSO and SAML. Contact sales. "
        "Book a demo. Integrates with your tools via our API. Trusted by finance teams.")
CAREERS = "Careers at Acme\nEnterprise Account Executive\nGRC Manager\nSenior Backend Engineer\nProduct Designer"
CERTIFIED = "Security at Acme. We are SOC 2 Type II certified and audited annually. Data is encrypted at rest."
NO_CERT = "Security at Acme. Data is encrypted in transit and at rest. Annual penetration test. Incident response."
JD = "You will run services on AWS and Kubernetes, managed with Terraform. " * 6


def site(monkeypatch, pages, boards=None):
    calls = []

    def fetch_page(conn, url, *a, **k):
        calls.append(url)
        p = pages.get(url)
        if p is None:
            return fetch.Page(url, "not_found", 404, url)
        if isinstance(p, str):
            p = {"text": p}
        return fetch.Page(url, "ok", 200, url, p.get("title", ""), p.get("text", ""), p.get("links", []))

    def board(conn, b, slug, **k):
        calls.append(f"ats:{b}:{slug}")
        return (boards or {}).get((b, slug))

    monkeypatch.setattr(fetch, "fetch_page", fetch_page)
    monkeypatch.setattr(research, "jobs_from_board", board)
    monkeypatch.setattr(config, "llm_enabled", lambda: False)
    monkeypatch.setattr(search, "serper", lambda *a, **k: [])
    return calls


def run(conn):
    cid, _ = db.add_company(conn, H, "Acme", "rss", "https://news.example/a", "Acme raises $30M Series B", "Series B", "$30M")
    conn.commit()
    status = research.research(conn, cid, log=lambda *a: None)
    return status, db.get_company(conn, cid), research.load_evidence(conn, cid)


def links(*pairs):
    return [(f"https://{H}{p}", t) for p, t in pairs]


MANY = links(("/pricing", "Pricing"), ("/plans", "Plans"), ("/customers", "Customers"), ("/case-studies", "Case studies"),
             ("/about", "About"), ("/company", "Company"), ("/team", "Team"), ("/leadership", "Leadership"))


def test_known_certification_is_found_and_disqualifies_despite_many_other_links(conn, monkeypatch):
    calls = site(monkeypatch, {
        f"https://{H}/": {"text": HOME, "links": MANY + links(("/careers", "Careers"), ("/trust-center", "Trust center"))},
        f"https://{H}/trust-center": {"text": CERTIFIED, "title": "Trust center"},
        f"https://{H}/careers": CAREERS,
    })
    status, c, _ = run(conn)
    assert status == "dropped" and c["disqualifier"].startswith("Already certified")
    assert calls[1] == f"https://{H}/trust-center"           # the found trust link comes first, not a guess
    assert not any("trust." + H in u for u in calls)
    assert len(calls) <= research.MAX_EXTRA_FETCHES + 1


def test_found_link_is_preferred_over_guessed_route(conn, monkeypatch):
    calls = site(monkeypatch, {
        f"https://{H}/": {"text": HOME, "links": links(("/legal/security-overview", "Security"), ("/careers", "Careers"))},
        f"https://{H}/legal/security-overview": {"text": NO_CERT, "title": "Security overview"},
        f"https://{H}/careers": CAREERS,
    })
    status, c, ev = run(conn)
    assert ev["compliance"]["value"] == "not_mentioned"      # a real security page that names no certification
    assert f"https://trust.{H}/" not in calls and f"https://{H}/security" not in calls
    assert calls.index(f"https://{H}/legal/security-overview") < 3


def test_careers_evidence_is_not_starved_by_guessed_security_routes(conn, monkeypatch):
    """The preview regression: no security link, only guesses, which all 404. Careers must still be read."""
    calls = site(monkeypatch, {
        f"https://{H}/": {"text": HOME, "links": links(("/careers", "Careers"))},
        f"https://{H}/careers": CAREERS,
    })
    status, c, ev = run(conn)
    assert f"https://{H}/careers" in calls
    assert ev["enterprise_sales_hiring"]["value"] is True and ev["compliance_hiring"]["value"] is True
    assert c["breakdown_json"] and rubric.score(ev, "Series B")[1]["enterprise_pressure"]["points"] == 25
    assert any("trust." + H in u or u.endswith("/security") for u in calls)   # certification was still checked


def test_certification_guess_is_not_starved_by_found_links_for_other_signals(conn, monkeypatch):
    calls = site(monkeypatch, {
        f"https://{H}/": {"text": HOME, "links": MANY + links(("/careers", "Careers"))},
        f"https://{H}/careers": CAREERS,
        f"https://trust.{H}/": {"text": CERTIFIED, "title": "Acme Trust Center"},
    })
    status, c, _ = run(conn)
    assert f"https://trust.{H}/" in calls and status == "dropped" and c["disqualifier"].startswith("Already certified")
    assert not any(u.endswith(("/pricing", "/plans", "/company", "/team", "/leadership")) for u in calls)


def test_found_job_board_is_read_before_guessed_boards(conn, monkeypatch):
    calls = site(monkeypatch, {
        f"https://{H}/": {"text": HOME, "links": [("https://jobs.lever.co/acme-inc", "Open roles")]},
    }, boards={("lever", "acme-inc"): (["Security Engineer", "Account Executive", "GRC Analyst"], [JD, JD, JD],
                                      "https://jobs.lever.co/acme-inc")})
    status, c, ev = run(conn)
    assert "ats:lever:acme-inc" in calls
    assert not any(u.startswith("ats:greenhouse") or u.startswith("ats:ashby") for u in calls)
    assert ev["cloud_stack"]["value"] is True and ev["_open_roles"] == 3


def test_missing_pages_are_negative_evidence_within_the_cap(conn, monkeypatch):
    calls = site(monkeypatch, {f"https://{H}/": HOME})       # no links; every other page 404s
    status, c, ev = run(conn)
    # Certification and careers take turns on guessed routes; neither takes the whole budget.
    assert calls == [f"https://{H}/", f"https://trust.{H}/", f"https://{H}/careers", f"https://{H}/security",
                     "ats:greenhouse:acme"]
    # /trust was never tried, so certification is unknown (not "none"): flagged for a human, not dropped.
    assert ev["compliance"]["value"] is None
    assert status == "flagged" and {"research_page_limit", "needs_review"} <= set(db.company_flags(c))


def test_every_security_route_404_is_negative_evidence(conn, monkeypatch):
    calls = site(monkeypatch, {f"https://{H}/": {"text": HOME, "links": links(("/careers", "Careers"))},
                               f"https://{H}/careers": CAREERS})
    status, c, ev = run(conn)
    assert {f"https://trust.{H}/", f"https://{H}/security", f"https://{H}/trust"} <= set(calls)
    assert ev["compliance"]["value"] == "not_mentioned" and "security_absent" in ev["_checked"]
    assert len(calls) <= research.MAX_EXTRA_FETCHES + 1


def test_page_cap_holds_with_many_found_links_and_boards(conn, monkeypatch):
    lots = MANY + links(("/careers", "Careers"), ("/jobs", "Jobs"), ("/security", "Security"), ("/trust", "Trust"),
                        ("/compliance", "Compliance"), ("/privacy-and-security", "Privacy"))
    lots += [("https://boards.greenhouse.io/acme", "Jobs"), ("https://jobs.ashbyhq.com/acme", "Jobs")]
    calls = site(monkeypatch, {f"https://{H}/": {"text": HOME, "links": lots}})   # every link 404s / empty board
    status, c, _ = run(conn)
    assert len(calls) == research.MAX_EXTRA_FETCHES + 1      # homepage + 4, pages and ATS feeds together
    assert c["status"] != "dropped" or c["disqualifier"]      # unanswered signals go to a human, never a silent drop
    assert rubric.QUALIFY == 70 and rubric.REVIEW == 40
