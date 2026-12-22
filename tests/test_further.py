"""`run --further` looks further back, and passes the same Stage 1."""
from leadengine import db, pipeline, search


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
