"""Selection accuracy: a guessed job board must belong to the company, hosted trust centres count as the company's own,
and a company name proposed by the model must be in the news item.
Offline: synthetic pages and feeds, faked model answers, temporary database."""
import httpx
import pytest

from leadengine import config, db, evidence as E, fetch, ingest, pipeline, research, search
from test_fetch_order import CAREERS, H, HOME, NO_CERT, links, run

CENTRE = "https://app.vanta.com/acme/trust/abc123"
CERTIFIED = "Acme Trust Center\nCompliance\nSOC 2 Type II\nISO 27001\nPenetration test. Subprocessors. Encryption at rest."
SEC = f"https://{H}/security"


# ---- 1. guessed job boards ------------------------------------------------------------------------
def feed(monkeypatch, jobs):
    monkeypatch.setattr(fetch, "robots_allows", lambda *a: True)
    monkeypatch.setattr(fetch, "client", lambda **k: httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"jobs": jobs}))))


def job(content, url="https://boards.greenhouse.io/acme/jobs/1"):
    return {"title": "GRC Manager", "content": content, "absolute_url": url}


def test_a_namesakes_guessed_board_is_refused(conn, monkeypatch):
    feed(monkeypatch, [job("Acme makes garden furniture. Apply at jobs@acme-garden.example")])
    assert research.jobs_from_board(conn, "greenhouse", "acme", owner=H) is None
    assert research.jobs_from_board(conn, "greenhouse", "acme")[0] == ["GRC Manager"]     # linked boards: unchanged


@pytest.mark.parametrize("content,url", [
    ("Join us", f"https://www.{H}/careers?gh_jid=1"),
    (f"&lt;a href=&quot;https://{H}/about&quot;&gt;About&lt;/a&gt;", "https://boards.greenhouse.io/acme/jobs/1"),
    (f"Questions? Write to jobs@{H}.", "https://boards.greenhouse.io/acme/jobs/1")])
def test_a_guessed_board_naming_the_domain_is_used(conn, monkeypatch, content, url):
    feed(monkeypatch, [job(content, url)])
    assert research.jobs_from_board(conn, "greenhouse", "acme", owner=H)[0] == ["GRC Manager"]


def test_lookalike_domains_do_not_count():
    for text in (f"https://not{H}", f"https://my-{H}", f"https://{H}.br/jobs"):
        assert not research.names_domain({"jobs": [text]}, H)


def test_only_guessed_boards_are_checked_during_research(conn, monkeypatch):
    seen = {}
    monkeypatch.setattr(research, "jobs_from_board",
                        lambda conn, b, slug, owner=None: seen.update({slug: owner}))
    cid, _ = db.add_company(conn, H, "Acme", "rss", "https://news.example/a", "Acme raises", "Series B", None)
    inv = research.Investigation(conn, db.get_company(conn, cid), log=lambda *a: None)
    inv.boards = [("lever", "linked", False)]
    inv.act("ats:lever:linked", "ats")
    inv.act("ats:greenhouse:guessed", "ats")
    assert seen == {"linked": None, "guessed": H}


# ---- 2. hosted trust centres ----------------------------------------------------------------------
def site(monkeypatch, pages):
    """pages: {url: Page fields}; anything else is a 404."""
    calls = []

    def fetch_page(conn, url, *a, **k):
        calls.append(url)
        p = pages.get(url)
        if p is None:
            return fetch.Page(url, "not_found", 404, url)
        p = {"text": p} if isinstance(p, str) else p
        return fetch.Page(url, p.get("status", "ok"), 200, p.get("final", url), p.get("title", ""), p.get("text", ""),
                          p.get("links", []))
    monkeypatch.setattr(fetch, "fetch_page", fetch_page)
    monkeypatch.setattr(research, "jobs_from_board", lambda *a, **k: None)
    monkeypatch.setattr(config, "llm_enabled", lambda: False)
    monkeypatch.setattr(search, "serper", lambda *a, **k: [])
    return calls


def home(*extra):
    return {"text": HOME, "links": links(("/careers", "Careers")) + list(extra)}


def test_which_addresses_are_hosted_trust_centres():
    assert E.trust_host(CENTRE) == "Vanta" and E.trust_host("https://acme.safebase.io/") == "SafeBase"
    for url in ("https://www.vanta.com/products/trust-center", "https://vanta.com/", "https://app.vanta.com/",
                "https://notvanta.com/acme", "https://trust.acme.example/", ""):
        assert E.trust_host(url) is None


def test_linked_trust_centre_is_read_first_and_disqualifies(conn, monkeypatch):
    calls = site(monkeypatch, {f"https://{H}/": home((CENTRE, "Trust")), CENTRE: CERTIFIED, f"https://{H}/careers": CAREERS})
    status, c, _ = run(conn)
    assert calls[1] == CENTRE
    assert status == "dropped" and c["disqualifier"].startswith("Already certified")


def test_own_address_redirecting_to_a_hosted_centre_counts(conn, monkeypatch):
    text = CERTIFIED.replace("Acme ", "")          # reached from trust.acme.example, so no name is needed
    site(monkeypatch, {f"https://{H}/": home(), f"https://trust.{H}/": {"text": text, "final": "https://app.safebase.io/portal/9f"},
                       f"https://{H}/careers": CAREERS})
    assert run(conn)[1]["disqualifier"].startswith("Already certified")


def test_a_hosting_providers_certificate_on_a_trust_centre_is_not_theirs():
    ev = E.new_evidence()
    E.extract_rules(ev, "security", CENTRE, "Acme Trust Center\nHosted on AWS, which is SOC 2 certified\nPolicies")
    assert not ev["compliance"]["self_attested"]


def test_another_companys_trust_centre_is_ignored(conn, monkeypatch):
    other = "https://app.vanta.com/hostco/trust/1"
    site(monkeypatch, {f"https://{H}/": home((other, "Our host")), other: CERTIFIED.replace("Acme", "Hostco"),
                       f"https://{H}/careers": CAREERS})
    _, c, ev = run(conn)
    assert not c["disqualifier"] and not ev["compliance"]["frameworks"]


@pytest.mark.parametrize("pages", [
    {f"https://{H}/": home((CENTRE, "Trust")), CENTRE: {"status": "error"}, SEC: NO_CERT},
    # the centre is only linked from the security page, which itself names no certification
    {f"https://{H}/": home((SEC, "Security")), SEC: {"text": NO_CERT, "links": [(CENTRE, "Trust center")]},
     CENTRE: {"status": "error"}},
    {f"https://{H}/": home(), f"https://trust.{H}/": {"status": "error", "final": CENTRE}, SEC: NO_CERT}])
def test_unreadable_trust_centre_leaves_certification_unknown(conn, monkeypatch, pages):
    calls = site(monkeypatch, pages | {f"https://{H}/careers": CAREERS})
    _, c, ev = run(conn)
    assert ev["compliance"]["value"] is None
    assert c["breakdown_json"] and '"certification_gap": {"parts": [{"dim": "compliance", "points": 0}]' in str(c["breakdown_json"])
    assert "evidence_gaps" in db.company_flags(c)
    assert len(calls) <= research.MAX_EXTRA_FETCHES + 1


def test_sprinto_hosted_centre_is_an_existing_customer(conn, monkeypatch):
    url = "https://app.sprinto.com/trust-vault/view/acme"
    site(monkeypatch, {f"https://{H}/": home((url, "Trust")), url: "Acme trust vault. Policies and controls.",
                       f"https://{H}/careers": CAREERS})
    assert "Already a Sprinto customer" in run(conn)[1]["disqualifier"]


# ---- 3. the model's company name --------------------------------------------------------------------
def stage1(conn, monkeypatch, title, summary, company):
    monkeypatch.setattr(ingest, "llm_extract", lambda its: {0: {
        "company": company, "stage": "Series A", "b2b_software": True, "amount": "$9M", "one_liner": "x"}})
    item = {"source": "t", "key": "k", "title": title, "link": "", "summary": summary, "published": None}
    passed = pipeline.stage1(conn, [item], lambda *a: None, {})
    return passed, conn.execute("SELECT company_name, amount, skip_reason FROM feed_item WHERE item_key='k'").fetchone()


def test_invented_company_name_is_rejected(conn, monkeypatch):
    passed, row = stage1(conn, monkeypatch, "Mortgage startup news from Amsterdam: Series A", "A lender raised money.", "GoDutch")
    assert passed == [] and tuple(row) == (None, None, "company name not found in the news item")


@pytest.mark.parametrize("title,summary,company", [
    ("Funding news: Series A for a fintech", "Amsterdam\u2019s GoDutch raised a Series A.", "GoDutch"),
    ("Funding news: Series A for O\u2019Neil Labs", "", "O'Neil Labs"),
    ("Funding news: Series A for Acme", "", "Acme Inc.")])
def test_named_company_is_accepted(conn, monkeypatch, title, summary, company):
    passed, row = stage1(conn, monkeypatch, title, summary, company)
    assert len(passed) == 1 and row["skip_reason"] is None
