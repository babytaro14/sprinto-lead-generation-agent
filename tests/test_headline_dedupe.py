"""Run 6: a Finovate article tagged GoDutch was kept and 'GoDutch raises ... Series A' skipped as a duplicate, so the
website search used the wrong words. Offline: the model's answers are faked, temporary database."""
import pytest

from leadengine import ingest, pipeline

ROUNDUP = "Finovate Global Netherlands: Raising Capital and Modernizing the Mortgage Process"
NAMED = "Amsterdam\u2019s GoDutch raises over \u20ac12 million in Series A, including over \u20ac5 million crowdfunded in 24 hours"


def item(key, title, summary=""):
    return {"source": "google_news", "key": key, "title": title, "link": "", "summary": summary, "published": None}


@pytest.fixture()
def stage1(conn, monkeypatch):
    def run(items, answers):
        """answers: {headline: model result}"""
        monkeypatch.setattr(ingest, "llm_extract",
                            lambda its: {n: answers[i["title"]] for n, i in enumerate(its) if i["title"] in answers})
        passed = pipeline.stage1(conn, items, lambda *a: None, {})
        rows = {r["item_key"]: (r["status"], r["skip_reason"])
                for r in conn.execute("SELECT item_key, status, skip_reason FROM feed_item")}
        return passed, rows
    return run


def cand(title, stage="Series A", b2b=None, company="GoDutch"):
    return {"company": company, "title": title, "stage": stage, "b2b": b2b}


def test_headline_naming_the_company_is_kept(stage1):
    summary = "GoDutch raised a Series A this week."
    passed, rows = stage1([item("wrong", ROUNDUP, summary), item("right", NAMED)],
                          {ROUNDUP: {"company": "GoDutch", "stage": "Series A", "b2b_software": True}})
    assert [c["title"] for c in passed] == [NAMED]                  # one candidate, with the right headline
    assert passed[0]["b2b"] is True
    assert rows == {"right": ("unresolved", None), "wrong": ("skipped", "duplicate today")}


def test_first_headline_still_wins_when_both_name_the_company(stage1):
    a, b = "Acme raises $10M Series A", "Acme secures $10M Series A led by Example"
    passed, rows = stage1([item("a", a), item("b", b)], {})
    assert [c["title"] for c in passed] == [a] and rows["b"] == ("skipped", "duplicate today")


def test_a_different_stage_is_never_swapped_in():
    for first, later in [("Series D", "Series A"), (None, "Series A"), ("Series A", None)]:
        out = pipeline.prefer_named_headline([cand(ROUNDUP, first), cand(NAMED, later)])
        assert [c["title"] for c in out] == [ROUNDUP, NAMED]


def test_not_b2b_verdict_survives_the_swap():
    for first, later in [(False, None), (False, True), (None, False), (True, False)]:
        out = pipeline.prefer_named_headline([cand(ROUNDUP, b2b=first), cand(NAMED, b2b=later)])
        assert out[0]["title"] == NAMED and out[0]["b2b"] is False


def test_other_companies_keep_their_place():
    other = cand("Acme raises $10M Series A", company="Acme")
    out = pipeline.prefer_named_headline([cand(ROUNDUP), other, cand(NAMED)])
    assert [c["title"] for c in out] == [NAMED, other["title"], ROUNDUP]
