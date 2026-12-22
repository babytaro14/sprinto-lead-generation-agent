"""The hard rules: DB triggers, quote verification, cert allowlist, grounding, guardrails, replies, learning."""
import json
import sqlite3

import pytest

from leadengine import db, evidence as E, ingest, rubric
from leadengine.learning import disagreement, retrieval
from leadengine.outreach import drafter, grounding, guardrails, replies, review, sending


# ---- database rules ----------------------------------------------------------------------------------

def test_company_cannot_be_listed_without_evidence(conn):
    cid, _ = db.add_company(conn, "noev.example", "NoEv")
    with pytest.raises(sqlite3.IntegrityError, match="evidence"):
        db.set_company_status(conn, cid, "qualified")


def test_company_insert_must_start_new(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO company(website, status) VALUES ('x.example', 'qualified')")


def test_unapproved_draft_cannot_be_sent(conn, listed):
    did = drafter.create_draft(conn, listed)
    with pytest.raises(sqlite3.IntegrityError, match="approved"):
        conn.execute("UPDATE draft SET status='sent', sent_at='2026-01-01T00:00:00Z' WHERE id=?", (did,))


def test_editing_approved_text_voids_approval(conn, listed):
    did = drafter.create_draft(conn, listed)
    d = review.get(conn, did)
    review.approve(conn, did, d["subject"], d["body"], review.text_hash(d["subject"], d["body"]))
    with pytest.raises(sqlite3.IntegrityError, match="re-approval"):
        conn.execute("UPDATE draft SET body=body || ' extra' WHERE id=?", (did,))
    d = review.save_edit(conn, did, d["subject"], d["body"] + " Thanks.")
    assert d["status"] == "edited" and d["approved_at"] is None


def test_sent_draft_is_final(conn, listed):
    did = drafter.create_draft(conn, listed)
    d = review.get(conn, did)
    review.approve(conn, did, d["subject"], d["body"])
    assert sending.send_draft(conn, did, override_facts=True, learn_async=False)["ok"]
    with pytest.raises(sqlite3.IntegrityError, match="sent draft"):
        conn.execute("UPDATE draft SET reject_note='x' WHERE id=?", (did,))


def test_stale_form_refused(conn, listed):
    did = drafter.create_draft(conn, listed)
    d = review.get(conn, did)
    with pytest.raises(review.StaleDraft):
        review.approve(conn, did, d["subject"], d["body"], expected_hash="0000")


def test_real_db_cannot_become_test_data(conn, listed):
    db.mark_dataset(conn, "real")
    did = drafter.create_draft(conn, listed)
    d = review.get(conn, did)
    review.approve(conn, did, d["subject"], d["body"])
    conn.execute("INSERT INTO send(draft_id, company_id, contact_id, kind, provider, real, intended_to, subject, final_text)"
                 " VALUES (?,?,?,?,?,?,?,?,?)", (did, listed, d["contact_id"], "outreach", "gmail", 1, "x", "s", "t"))
    with pytest.raises(ValueError):
        db.mark_dataset(conn, "dummy")


# ---- sourcing --------------------------------------------------------------------------------------

@pytest.mark.parametrize("title,name", [
    ("Acme raises $20M Series B to automate payroll", "Acme"),
    ("AI search startup Perplexo raises $50M Series B - TechCrunch", "Perplexo"),
    ("Sequoia leads $12M Series A in Northwind", "Northwind"),
    ("Acme raises prices for enterprise customers", None),
    ("Artha Venture Fund II closes at Rs 619 Cr", None),
])
def test_company_name_from_headline(title, name):
    assert ingest.company_name_from_title(title) == name


def test_stage_from_headline():
    assert ingest.stage_from_title("Acme raises Series B") == "Series B"
    assert ingest.stage_from_title("Acme raises Series E") == "Series D+"
    assert ingest.stage_from_title("YC-backed Acme raises $3M") is None     # unnamed round: flag, never drop


def test_feed_with_dtd_refused():
    with pytest.raises(ValueError):
        ingest.parse_feed('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss></rss>')


# ---- evidence and scoring ----------------------------------------------------------------------------

def test_fabricated_llm_quote_is_ignored():
    ev = E.new_evidence()
    page = "Acme helps hospitals share records. Book a demo."
    E.merge_ai(ev, {"b2b_software": {"value": True, "evidence": "Trusted by Fortune 500 banks"}}, "https://a.example/", page)
    assert ev["b2b_software"]["value"] is None
    E.merge_ai(ev, {"b2b_software": {"value": True, "evidence": "Book a demo"}}, "https://a.example/", page)
    assert ev["b2b_software"]["value"] is True


def test_non_security_certifications_do_not_count():
    ev = E.new_evidence()
    E.extract_rules(ev, "home", "https://a.example/", "We are ISO 14001 and ISO 45001 certified. Cyber Essentials Plus.")
    assert ev["compliance"]["value"] is None
    E.extract_rules(ev, "home", "https://a.example/", "We are HIPAA compliant and GDPR ready.")
    assert ev["compliance"]["value"] is None
    E.extract_rules(ev, "home", "https://a.example/", "Acme is SOC 2 Type II certified.")
    assert ev["compliance"]["value"] == "certified" and ev["compliance"]["frameworks"] == ["SOC 2"]


def test_llm_certification_needs_allowlisted_framework_in_quote():
    ev = E.new_evidence()
    page = "We maintain ISO 9001 certification for quality."
    E.merge_ai(ev, {"compliance": {"status": "certified", "frameworks": ["SOC 2"],
                                   "evidence": "We maintain ISO 9001 certification"}}, "https://a.example/", page)
    assert ev["compliance"]["value"] is None


def test_testimonial_is_not_an_employee():
    assert not E.works_here("Head of Compliance, Northwind Clinics", "Medivault")
    assert E.works_here("Head of Compliance", "Medivault")


def test_rubric_totals_100_and_certified_scores_lower():
    assert sum(rubric.WEIGHTS.values()) == 100
    a, b = E.new_evidence(), E.new_evidence()
    a["compliance"]["value"] = "in_progress"
    b["compliance"].update(value="certified", frameworks=["SOC 2"])
    assert rubric.score(a, "Series A")[0] > rubric.score(b, "Series A")[0]
    assert rubric.disqualifier(b, "Series A") is None        # decision D2: certified is not dropped


def test_disqualifiers():
    ev = E.new_evidence()
    ev["compliance"]["provider"] = "Sprinto"
    assert "Sprinto customer" in rubric.disqualifier(ev, "Series A")
    assert rubric.disqualifier(E.new_evidence(), "Series D+") == "Not Series A–C"


# ---- grounding ---------------------------------------------------------------------------------------

def test_invented_fact_and_number_are_held(conn, listed):
    company = db.get_company(conn, listed)
    idx = grounding.build_index(conn, company, None)
    ok = grounding.check("Acme + SOC 2", "I saw Acme is hiring a GRC Manager.",
                         [{"text": "I saw Acme is hiring a GRC Manager.", "evidence_id": "compliance_hiring#0"}],
                         idx, company_name="Acme")
    assert ok["ok"], ok["problems"]
    bad = grounding.check("Acme", "Acme expanded into 12 countries.",
                          [{"text": "Acme expanded into 12 countries.", "evidence_id": "compliance_hiring#0"}],
                          idx, company_name="Acme")
    assert not bad["ok"]
    assert any("12" in p for p in bad["problems"])


def test_negative_evidence_is_never_citable(conn, listed):
    db.add_evidence(conn, listed, "security_hiring", "False", "https://acme.example/careers",
                    "4 open roles checked, none matching", positive=False)
    idx = grounding.build_index(conn, db.get_company(conn, listed), None)
    assert not any(v["dim"] == "security_hiring" for v in idx.values())


# ---- guardrails and sending ----------------------------------------------------------------------------

class RealSender:
    name, real = "gmail", True

    def __init__(self):
        self.sent = []

    def ready(self):
        return True, ""

    def send(self, msg, thread_id=None):
        self.sent.append(msg)
        return {"message_id": "m1", "thread_id": "t1"}


def _approved(conn, cid):
    did = drafter.create_draft(conn, cid)
    d = review.get(conn, did)
    review.approve(conn, did, d["subject"], d["body"])
    conn.execute("UPDATE draft SET held_reason=NULL WHERE id=?", (did,))
    return did


def test_real_send_always_goes_to_redirect(conn, listed, monkeypatch):
    rs = RealSender()
    monkeypatch.setattr("leadengine.outreach.senders.get_sender", lambda c=None: rs)
    monkeypatch.setenv("SENDER_NAME", "Test Person")
    did = _approved(conn, listed)
    res = sending.send_draft(conn, did, learn_async=False)
    assert not res["ok"] and any("REDIRECT_TO" in b for b in res["blocks"])
    monkeypatch.setenv("REDIRECT_TO", "me@mine.example")
    res = sending.send_draft(conn, did, learn_async=False)
    assert res["ok"], res
    assert rs.sent[0]["To"] == "me@mine.example"
    for kind in ("plain", "html"):
        text = rs.sent[0].get_body((kind,)).get_content()
        assert "[DEMO REDIRECT]" in text and "ana@acme.example" in text


def test_suppressed_and_guessed_addresses_blocked(conn, listed):
    did = _approved(conn, listed)
    conn.execute("INSERT INTO suppression(value, kind) VALUES ('acme.example', 'manual')")
    gate = guardrails.check_send(conn, review.get(conn, did))
    assert any("do-not-email" in b for b in gate["blocks"])
    conn.execute("DELETE FROM suppression")
    conn.execute("UPDATE contact SET email_source='pattern', email_status='unverified guess'")
    gate = guardrails.check_send(conn, review.get(conn, did))
    assert any("pattern guess" in b for b in gate["blocks"])


def test_cooldown_blocks_second_outreach_but_not_followups(conn, listed):
    did = _approved(conn, listed)
    assert sending.send_draft(conn, did, learn_async=False)["ok"]
    with pytest.raises(ValueError):
        drafter.create_draft(conn, listed, "outreach")
    fid = drafter.create_draft(conn, listed, "follow_up_1")
    d = review.get(conn, fid)
    review.approve(conn, fid, d["subject"], d["body"])
    conn.execute("UPDATE draft SET held_reason=NULL WHERE id=?", (fid,))
    gate = guardrails.check_send(conn, review.get(conn, fid))
    assert not any("within" in b for b in gate["blocks"]), gate["blocks"]


def test_dry_runs_do_not_count_toward_cap(conn, listed):
    did = _approved(conn, listed)
    sending.send_draft(conn, did, learn_async=False)
    assert guardrails.real_sends_today(conn) == 0


# ---- replies -------------------------------------------------------------------------------------------

def test_opt_out_beats_model_and_quoted_footer_is_ignored(conn, listed):
    did = _approved(conn, listed)
    sending.send_draft(conn, did, learn_async=False)
    assert replies.classify("Thanks, sounds good, call me Tuesday?\n\n> If this isn't relevant, unsubscribe")[
               "classification"] == "interested"
    rid = replies.record_reply(conn, listed, "Please unsubscribe me. Also keen on a demo call!")
    assert db.one(conn.execute("SELECT classification FROM reply WHERE id=?", (rid,)))["classification"] == "opt_out"
    assert guardrails.suppressed(conn, "ana@acme.example")


def test_bounce_suppresses(conn, listed):
    did = _approved(conn, listed)
    sending.send_draft(conn, did, learn_async=False)
    replies.record_reply(conn, listed, "Mail Delivery Subsystem: address not found")
    assert guardrails.suppressed(conn, "ana@acme.example")["kind"] == "bounced"


def test_followup_timing_and_cold(conn, listed):
    from datetime import timedelta
    did = _approved(conn, listed)
    sending.send_draft(conn, did, learn_async=False)
    sent_at = db.parse_ts(conn.execute("SELECT sent_at FROM send").fetchone()[0])
    assert replies.due_followups(conn, today=sent_at + timedelta(days=1)) == (0, 0)
    assert replies.due_followups(conn, today=sent_at + timedelta(days=3)) == (1, 0)
    assert replies.due_followups(conn, today=sent_at + timedelta(days=8)) == (0, 0)   # f1 not sent yet


# ---- learning ---------------------------------------------------------------------------------------------

def test_disagreement_zero_when_unchanged_and_grows():
    t = "Subject: Hi\n\nHi Ana,\n\nLine one.\nLine two.\n\nBest,\nMe"
    assert disagreement.score_edit(t, t)["score"] == 0
    small = disagreement.structural(disagreement.measure(t, t.replace("Line two.", "Line 2.")))
    big = disagreement.structural(disagreement.measure(t, "Subject: Other\n\nTotally different email."))
    assert 0 < small < big


def test_metadata_prefers_same_segment():
    p = {"stage": "Series B", "stage_rank": 2, "size_min": 80, "industries": ["Financial services"], "frameworks": [],
         "signals": ["compliance_hiring"], "lead": "compliance_hiring", "poc_tier": 1}
    same = dict(p)
    other = {**p, "stage_rank": 3, "size_min": 900, "industries": ["Healthcare (HIPAA)"], "lead": "funding", "poc_tier": 4}
    assert retrieval.metadata_score(p, same)[0] > retrieval.metadata_score(p, other)[0]


def test_single_edit_makes_no_rule(conn, listed):
    from leadengine.learning import rules
    conn.execute("INSERT INTO send(draft_id, company_id, contact_id, kind, provider, real, intended_to, subject,"
                 " final_text) SELECT id, company_id, contact_id, kind, 'x', 0, 'x', 's', 't' FROM draft WHERE 0")
    assert rules.propose(conn) == []
