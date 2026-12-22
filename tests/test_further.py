"""`run --further` looks further back, and passes the same Stage 1."""
from leadengine import db, evidence_page, fetch, pipeline, search


def test_job_ads_and_older_news_go_through_the_same_stage1(tmp_path, monkeypatch):
    asked = []

    def serper(conn, q, num=10, ttl=0, kind="search", tbs=None):
        asked.append((kind, tbs))
        if q.startswith("Monoline"):
            assert tbs == "qdr:y"         # a round from years ago does not count
            return [{"title": "Otherco raises $9M Series A", "link": "https://n.example/8", "snippet": "Monoline"},
                    {"title": "Monoline raises $30M Series A", "link": "https://n.example/9", "snippet": ""}]
        if q.startswith("Nostory"):
            return []
        if kind == "news":
            return [{"title": "Brackenly raises $20M Series B", "link": "https://n.example/1", "snippet": ""},
                    {"title": "Ten tips for founders", "link": "https://n.example/2", "snippet": ""},
                    {"title": "Seedling raises $2M seed round", "link": "https://n.example/3", "snippet": ""}]
        if q.startswith("site:"):
            return [{"title": "GRC Analyst @ Monoline", "link": "https://j.example/1", "snippet": "first compliance hire"},
                    {"title": "Compliance Lead @ Nostory", "link": "https://j.example/2", "snippet": "Series A"}]
        return []
    monkeypatch.setattr(search, "serper", serper)
    with db.connect(tmp_path / "x.db") as c:
        items = pipeline.collect_further(c, lambda m: None)
        assert [i["title"] for i in items] == ["Monoline raises $30M Series A", "Brackenly raises $20M Series B", "Seedling raises $2M seed round"]
        assert [p["company"] for p in pipeline.stage1(c, items, lambda m: None, {})] == ["Monoline", "Brackenly"]
    assert ("news", "qdr:y") in asked and ("search", None) in asked


def test_the_directory_is_searched_for_certificates_first_and_never_supplies_a_round(tmp_path, monkeypatch):
    e = lambda n, size=60, **k: {"name": n, "website": f"https://{n.lower()}.example", "url": f"https://yc.example/{n}", "one_liner": "Health data software",  # noqa: E731
                                 "team_size": size, "isHiring": True, "status": "Active", "tags": ["B2B"], "industries": [], "batch": "Summer 2024", **k}
    data = [e("Openly"), e("Certly"), e("Custly"), e("Tiny", 4), e("Huge", 900), e("Quiet", isHiring=False), e("Gone", status="Inactive")]
    monkeypatch.setattr(fetch, "get_json", lambda *a, **k: (200, data))

    def serper(conn, q, **k):
        if q == "site:certly.example SOC 2":
            return [{"title": "Security", "snippet": "Certly is SOC 2 Type II certified.", "link": "https://certly.example/security"}]
        if q == "site:custly.example SOC 2":
            return [{"title": "Custly Trust Center", "snippet": "Powered by Sprinto.", "link": "https://trust.custly.example/"}]
        return []
    monkeypatch.setattr(search, "serper", serper)
    with db.connect(tmp_path / "x.db") as c:
        assert pipeline.collect_directory(c, lambda m: None, {}) == 1
        r = c.execute("SELECT name, funding_stage, source_url, headline FROM company").fetchall()
        assert [tuple(x) for x in r] == [("Openly", None, "https://yc.example/Openly", None)]
        assert evidence_page.ruled_out(c)["early"] == 2
        assert evidence_page.by_source(c) == [{"source": "Startup directory (Y Combinator)", "checked": 1, "dropped": 0, "fit": 0}]
        assert pipeline.collect_directory(c, lambda m: None, {}) == 0           # nobody is looked at twice
