"""The first email: a peer asking about their work, one framework at most, a 15-minute ask, a subject about them."""
import pytest

from leadengine import config, db, llm, rehearsal
from leadengine.outreach import drafter, grounding, review
from leadengine.rehearsal import LEADS

CTA = "Would you be open to a 15-minute walkthrough next week?"
GOOD = {"subject": "Who collects the SOC 2 evidence?", "claims": [{"text": "your job post mentions the upcoming SOC 2 audit", "evidence_id": "jd_compliance#0"}],
        "body": f"Hi Owen,\n\nI saw your job post mentions the upcoming SOC 2 audit. Is engineering pulling the access logs by hand?\n\n{CTA}\n\nBest,\nTest"}
BAD = {"subject": "Tallyfern + compliance automation", "claims": GOOD["claims"],
       "body": "Hi Owen,\n\nI saw your job post mentions the upcoming SOC 2 audit. That usually means less time to ship.\n\n"
               "Sprinto automates SOC 2, ISO 27001, GDPR and HIPAA.\n\nWorth a 30-minute call next week?\n\nBest,\nTest"}


@pytest.fixture()
def write(conn, monkeypatch):
    monkeypatch.setenv("CALL_TO_ACTION", CTA)
    monkeypatch.setattr(config, "seller_facts", lambda: ["Sprinto automates SOC 2, ISO 27001, GDPR and HIPAA compliance programs",
                                                         "Sprinto connects to the tools a SaaS team already uses to collect audit evidence"])

    def go(lead, *versions):
        prompts, left = [], list(versions)
        monkeypatch.setattr(llm, "ask_json", lambda p, **k: prompts.append(p) or (left.pop(0) if left else None))
        cid, = rehearsal.seed(conn, [LEADS[lead]])
        return review.get(conn, drafter.create_draft(conn, cid)), prompts
    return go


def test_a_good_draft_is_kept_as_written(write):
    d, prompts = write(1, GOOD)
    assert len(prompts) == 1 and d["body"] == GOOD["body"] and d["held_reason"] is None
    for part in ("the CTO would recognise", "name only SOC 2", "Never state it as a fact", "STARTS with what gets easier", "knowledgeable peer", CTA):
        assert part in prompts[0]


def test_a_template_like_draft_is_sent_back_once_with_reasons(write):
    d, prompts = write(1, BAD, GOOD)
    assert len(prompts) == 2 and d["body"] == GOOD["body"]
    for why in ("Do not name ISO 27001, HIPAA, GDPR: only SOC 2", "states a guess as a fact", "Ask one short question", CTA, "subject about their situation"):
        assert why in prompts[1].split("Rewrite it and fix:")[1]


@pytest.mark.parametrize("second", [None, BAD, {"subject": "x"}])
def test_a_rewrite_that_is_no_better_is_ignored(write, second):
    d, prompts = write(1, BAD, second)
    assert len(prompts) == 2 and d["body"] == BAD["body"]


@pytest.mark.parametrize("lead,want", [(0, None), (1, "SOC 2"), (2, "HIPAA"), (3, None), (4, None), (5, None)])
def test_only_the_framework_their_evidence_points_to(conn, lead, want):
    cid, = rehearsal.seed(conn, [LEADS[lead]])
    index = grounding.build_index(conn, db.get_company(conn, cid), None)
    assert drafter.relevant_framework(index, drafter.lead_signal(index)[0]) == want


@pytest.mark.parametrize("lead", range(6))
def test_the_fallback_without_a_model_follows_the_same_rules(write, lead):
    d, _ = write(lead)
    assert d["source"] == "template"
    assert drafter.style_problems(d["subject"], d["body"], CTA, None) == []


def test_redraft_keeps_what_you_edited_or_sent(tmp_path, path, monkeypatch):
    for k in ("LEADENGINE_DB", "HUNTER_API_KEY", "TAVILY_API_KEY", "SERPER_API_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("REDIRECT_TO", "me@second.example.org")
    p = rehearsal.prepare(str(tmp_path / "r.db"), log=lambda m: None)
    with db.connect(p) as c:
        d = review.get(c, 2)
        review.save_edit(c, 2, d["subject"], d["body"] + "\n\nPS mine")
    rehearsal.prepare(p, log=lambda m: None, redraft=True)
    with db.connect(p) as c:
        assert review.get(c, 2)["status"] == "edited"
        assert c.execute("SELECT COUNT(*) FROM draft WHERE status='pending'").fetchone()[0] == 5
        assert c.execute("SELECT COUNT(*) FROM draft WHERE status='rejected'").fetchone()[0] == 5
        assert c.execute("SELECT COUNT(*) FROM review_outcome").fetchone()[0] == 0        # not counted as your rejections


@pytest.mark.parametrize("line,why", [
    ("Sprinto connects to the tools you use, so your team saves time.", "Start the sentence about Sprinto"),
    ("If so, Sprinto connects to the tools you use.", "Start the sentence about Sprinto"),
    ("Your team could do less by hand, and that comes off engineering's plate.", "promises too much"),
    ("I noticed the audit, and you're the CTO.", "job title"), ("For a CTO, does that take long?", "job title"),
    ("Your engineers could spend less time on evidence, because Sprinto collects it from the tools you use.", None)])
def test_outcome_first_without_overpromising(line, why):
    got = drafter.style_problems("Who collects the evidence?", f"Hi Owen,\n\nWho gathers it today?\n\n{line}\n\n{CTA}", CTA, "SOC 2", "CTO")
    assert (why in " ".join(got)) if why else got == []
