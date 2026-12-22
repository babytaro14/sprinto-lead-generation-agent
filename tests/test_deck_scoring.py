"""Session 2 alignment: six-signal rubric, 70/40 bands, self-certification short-circuit, contact ladder."""
from leadengine import evidence as E, rubric


def test_rubric_is_the_six_deck_signals():
    assert rubric.WEIGHTS == {"enterprise_pressure": 25, "compliance_intent": 25, "growth_momentum": 15,
                              "certification_gap": 15, "security_sensitive": 10, "cloud_native": 10}


def test_bands():
    assert rubric.tier(70) == "Qualify" and rubric.tier(69) == "Review"
    assert rubric.tier(40) == "Review" and rubric.tier(39) == "Drop"


def test_hosting_wording_does_not_disqualify():
    ev = E.new_evidence()
    E.extract_rules(ev, "home", "https://e.example/",
                    "Built on HIPAA and SOC2 Type 2 compliant infrastructure, so patient data stays safe.", company="Ellipsis")
    assert ev["compliance"]["value"] == "certified"
    assert not ev["compliance"]["self_attested"]
    assert rubric.disqualifier(ev, "Series A") is None
    assert rubric.score(ev, "Series A")[1]["certification_gap"]["points"] == 5


def test_own_certification_disqualifies():
    for text, kind in [("We are SOC 2 Type II certified and audited annually.", "home"),
                       ("Acme achieves ISO 27001 certification.", "blog"),
                       ("SOC 2 Type II report available on request.", "security")]:
        ev = E.new_evidence()
        E.extract_rules(ev, kind, "https://a.example/", text, company="Acme")
        assert ev["compliance"]["self_attested"], text
        assert rubric.disqualifier(ev, "Series B").startswith("Already certified"), text


def test_in_progress_is_not_a_disqualifier():
    ev = E.new_evidence()
    E.extract_rules(ev, "home", "https://a.example/", "Our SOC 2 Type II audit is underway, expected by Q3.", company="Acme")
    assert ev["compliance"]["value"] == "in_progress"
    assert rubric.disqualifier(ev, "Series B") is None
    assert rubric.score(ev, "Series B")[1]["certification_gap"]["points"] == 15


def test_cloud_stack_signal():
    ev = E.new_evidence()
    E.apply_jobs(ev, ["Senior Platform Engineer (AWS, Kubernetes)", "Designer"], "https://jobs.example/", True)
    assert ev["cloud_stack"]["value"] is True
    assert rubric.score(ev, None)[1]["cloud_native"]["points"] == 10


def test_stage_question_answers():
    ev = E.new_evidence()
    assert rubric.stage_answer(ev, None) is None
    ev["_open_roles"] = 6
    assert rubric.stage_answer(ev, None) == "6 open roles"
    assert rubric.stage_answer(E.new_evidence(), "Series B").startswith("Series B")


def test_contact_ladder():
    assert rubric.poc_tier("CISO") == 1
    assert rubric.poc_tier("Head of Compliance") == 1
    assert rubric.poc_tier("Director of Infrastructure") == 2
    assert rubric.poc_tier("Head of IT") == 2
    assert rubric.poc_tier("VP Engineering") == 3
    assert rubric.poc_tier("Co-founder & CEO") == 4
    assert rubric.poc_tier("Security Engineer") is None          # nobody below the ladder
    # under ~50 people: straight to the CTO or Founder
    assert rubric.poc_tier("Head of Security", headcount=30) is None
    assert rubric.poc_tier("CTO", headcount=30) == 3


# ---- S2 p30/p31 scraping hygiene ----------------------------------------------------------------------
from leadengine import clean, fetch  # noqa: E402


def test_model_text_drops_short_blocks_but_keeps_evidence():
    page = "\n".join(["Home", "Pricing", "SOC 2 Type II", "Senior Security Engineer",
                      "We help finance teams close their books faster with automated reconciliation.",
                      "We help finance teams close their books faster with automated reconciliation.",
                      "Log in"])
    out = clean.model_text(page)
    assert "Home" not in out.splitlines() and "Log in" not in out
    assert "SOC 2 Type II" in out and "Senior Security Engineer" in out
    assert out.count("close their books") == 1


def test_model_text_is_capped_near_2000_tokens():
    page = "\n".join(f"Paragraph {i} says something long enough to count as a real block of text." for i in range(2000))
    assert len(clean.model_text(page)) <= 2000 * 4


def test_bot_challenge_is_a_stop_signal():
    assert fetch._CHALLENGE.search("<title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/x'>")
    assert fetch._CHALLENGE.search('<div class="g-recaptcha" data-sitekey="x">')
    assert not fetch._CHALLENGE.search("<p>We protect your data with SOC 2 controls.</p>")


def test_no_delay_or_browser_in_the_sandbox(monkeypatch):
    import httpx
    fetch.set_transport(httpx.MockTransport(lambda r: httpx.Response(200)))
    try:
        assert not fetch.headless_available()
        import time
        t = time.monotonic()
        for _ in range(5):
            fetch.polite_wait("same.example")
        assert time.monotonic() - t < 0.1
    finally:
        fetch.set_transport(None)


def test_helping_customers_get_certified_is_not_self_certification():
    for text in ["We help teams get SOC 2 compliant without the spreadsheets.",
                 "Our platform makes your ISO 27001 audit easier."]:
        ev = E.new_evidence()
        E.extract_rules(ev, "home", "https://a.example/", text, company="Acme")
        assert not ev["compliance"]["self_attested"], text
