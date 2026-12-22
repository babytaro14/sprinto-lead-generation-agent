"""Softer scoring inside the same six caps: partial growth credit for a few open roles, partial cloud credit for a
described hosted SaaS / API product, and a weaker compliance-intent signal for customer security questionnaires.
Every point still needs a stored quote; missing facts score nothing; nothing is counted twice."""
from leadengine import evidence as E, rubric


def pts(ev, signal, stage="Series A"):
    return rubric.score(ev, stage)[1][signal]


def part(ev, signal, dim):
    return next(p["points"] for p in pts(ev, signal)["parts"] if p["dim"] == dim)


# ---- caps and cut-offs unchanged ----------------------------------------------------------------------
def test_caps_total_and_cutoffs_unchanged():
    assert sum(rubric.WEIGHTS.values()) == 100 and rubric.QUALIFY == 70 and rubric.REVIEW == 40
    ev = E.new_evidence()
    for d in ("enterprise_focus", "enterprise_sales_hiring", "compliance_hiring", "jd_compliance", "security_hiring",
              "questionnaire", "cloud_stack", "cloud_delivery"):
        E.set_bool(ev, d, True, "quote", "https://x.example/")
    ev["compliance"]["value"] = "in_progress"
    ev["regulated_data"].update(value=True, areas=["Healthcare (HIPAA)", "Financial services"])
    ev["_open_roles"], ev["company_size"]["min"] = 40, 120
    total, bd, _, _ = rubric.score(ev, "Series B")
    assert total == 100 and all(b["points"] <= b["max"] for b in bd.values())


# ---- growth: open roles -------------------------------------------------------------------------------
def test_open_role_steps():
    for roles, want in [(None, 0), (0, 0), (1, 2), (4, 2), (5, 4), (9, 4), (10, 5), (60, 5)]:
        ev = E.new_evidence()
        ev["_open_roles"] = roles
        assert part(ev, "growth_momentum", "open_roles") == want, roles


def test_careers_page_titles_alone_are_not_counted_as_open_roles():
    """Only a job-board feed is a reliable count; job-like lines scraped from a careers page are not."""
    ev = E.new_evidence()
    E.extract_rules(ev, "careers", "https://x.example/careers", "Careers\nSenior Engineer\nProduct Designer\nAccount Executive")
    assert ev["_open_roles"] is None and part(ev, "growth_momentum", "open_roles") == 0
    E.apply_jobs(ev, ["Senior Engineer", "Designer"], "https://jobs.lever.co/x", authoritative=True)
    assert ev["_open_roles"] == 2 and part(ev, "growth_momentum", "open_roles") == 2


# ---- cloud: named stack vs described delivery ---------------------------------------------------------
def test_described_saas_or_api_earns_partial_cloud_credit_with_a_quote():
    ev = E.new_evidence()
    E.extract_rules(ev, "home", "https://x.example/", "Our SaaS platform syncs payroll. Developers use the REST API.")
    assert ev["cloud_delivery"]["value"] is True and "SaaS" in ev["cloud_delivery"]["evidence"][0]["text"]
    assert pts(ev, "cloud_native")["points"] == 5


def test_named_stack_keeps_full_points_and_delivery_is_not_added_on_top():
    ev = E.new_evidence()
    E.extract_rules(ev, "home", "https://x.example/", "Our SaaS platform runs on AWS and Kubernetes.")
    assert ev["cloud_stack"]["value"] is True and ev["cloud_delivery"]["value"] is True
    assert pts(ev, "cloud_native")["points"] == 10                      # 10, not 15


def test_a_website_or_careers_page_is_not_cloud_delivery():
    ev = E.new_evidence()
    E.extract_rules(ev, "home", "https://x.example/", "Visit our website to learn more. Read our blog. Contact us online.")
    E.extract_rules(ev, "careers", "https://x.example/careers", "Join our SaaS team!\nSenior Engineer")
    assert ev["cloud_delivery"]["value"] is None and pts(ev, "cloud_native")["points"] == 0


def test_unknown_cloud_still_counts_as_unknown_when_only_delivery_is_known():
    ev = E.new_evidence()
    E.set_bool(ev, "cloud_delivery", True, "hosted platform", "https://x.example/")
    b = pts(ev, "cloud_native")
    assert b["points"] == 5 and b["known"] is False                     # the named stack may still add 5


# ---- compliance intent: questionnaires ----------------------------------------------------------------
def test_customer_security_questionnaires_are_a_weaker_compliance_signal():
    ev = E.new_evidence()
    E.extract_rules(ev, "security", "https://x.example/security",
                    "Enterprise customers can request our completed security questionnaire and vendor risk assessment.")
    assert ev["questionnaire"]["value"] is True
    assert part(ev, "compliance_intent", "questionnaire") == 3


def test_questionnaire_is_not_counted_twice():
    ev = E.new_evidence()
    E.set_bool(ev, "questionnaire", True, "we complete security questionnaires", "https://x.example/security")
    E.set_bool(ev, "jd_compliance", True, "answer security questionnaires", "https://jobs.example/1")
    assert part(ev, "compliance_intent", "questionnaire") == 0 and pts(ev, "compliance_intent")["points"] == 5
    ev2 = E.new_evidence()
    E.extract_rules(ev2, "home", "https://x.example/",
                    "Our SOC 2 audit is underway. We are preparing for the audit and complete security questionnaires.")
    assert ev2["compliance"]["value"] == "in_progress" and part(ev2, "compliance_intent", "questionnaire") == 0


def test_job_post_questionnaire_wording_counts_once_as_jd_compliance():
    ev = E.new_evidence()
    E.apply_jobs(ev, ["Solutions Engineer"], "https://jobs.example/", True,
                 descriptions=["You will answer customer security questionnaires during deals."])
    assert ev["jd_compliance"]["value"] is True and ev["questionnaire"]["value"] is None
    assert pts(ev, "compliance_intent")["points"] == 5


def test_product_that_helps_others_with_questionnaires_does_not_count():
    ev = E.new_evidence()
    E.extract_rules(ev, "home", "https://x.example/", "We help your team answer security questionnaires in minutes.")
    assert ev["questionnaire"]["value"] is None


# ---- still true ---------------------------------------------------------------------------------------
def test_benefits_still_earn_no_sensitive_points_and_missing_facts_score_nothing():
    ev = E.new_evidence()
    E.extract_rules(ev, "careers", "https://x.example/careers",
                    "Medical, dental and vision insurance. 401(k) matching. Paid time off.")
    total, bd, _, _ = rubric.score(ev, None)
    assert total == 0 and bd["security_sensitive"]["points"] == 0


def test_rubric_text_describes_the_new_rules():
    how = {r["key"]: r["how"] for r in rubric.rubric_table()}
    assert "1–4 2" in how["growth_momentum"] and "5–9 4" in how["growth_momentum"]
    assert "hosted SaaS" in how["cloud_native"] and "website alone does not count" in how["cloud_native"]
    assert "questionnaires" in how["compliance_intent"]
