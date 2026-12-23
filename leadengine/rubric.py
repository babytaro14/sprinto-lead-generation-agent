"""The 100-point ICP rubric, disqualifiers and contact tiers. RUBRIC is the one definition; the dashboard renders it."""
import re

# The six signals of S2 p5. Each is a weighted sum of evidence fields, so evidence ids (compliance_hiring#0 ...)
# stay stable for grounding and retrieval.
RUBRIC = [
    # key, label, points, how it scores
    ("enterprise_pressure", "Enterprise buyer pressure", 25,
     "Sells to enterprise (SSO, SLAs, enterprise plan, contact sales) 15 · hiring enterprise sales 10"),
    ("compliance_intent", "Active compliance intent", 25,
     "Open compliance / GRC role 15 · job posts mention SOC 2, ISO 27001 or audits 5 · working toward a "
     "certification 5 · security roles open 5 · customer security questionnaires or audit preparation described 3, "
     "only when neither job posts nor a certification in progress already count (max 25)"),
    ("growth_momentum", "Growth momentum", 15,
     "Series A–C named 7 · open roles in the job-board feed: 10+ 5, 5–9 4, 1–4 2 · 10–1,000 people 3"),
    ("certification_gap", "Certification gap", 15,
     "Working toward one 15 · none shown + sells to enterprise 12 · none shown 9 · only via hosting/partner wording 5 "
     "· the company's own certification disqualifies"),
    ("security_sensitive", "Security-sensitive buyers", 10,
     "Healthcare, financial, HR, public-sector or large personal data: one area 7 · two or more 10"),
    ("cloud_native", "Cloud-native stack", 10,
     "AWS, GCP, Azure, Kubernetes, Terraform or similar named 10 · otherwise the product described as hosted SaaS or "
     "an API 5 (a website alone does not count)"),
]
WEIGHTS = {k: p for k, _, p, _ in RUBRIC}
LABEL = {k: l for k, l, _, _ in RUBRIC}
assert sum(WEIGHTS.values()) == 100, "rubric must total 100"
TARGET_STAGES = {"Series A", "Series B", "Series C"}
GROWTH_SIZE = (10, 1000)          # earns the growth points; what rules a company out is SIZE_LIMITS
QUALIFY, REVIEW = 70, 40          # S2 p5: 70+ qualify · 40–69 flag for review · <40 drop before contact discovery
PHRASES = {
    "compliance_hiring": "hiring for compliance", "jd_compliance": "job posts mention compliance work",
    "security_hiring": "hiring security staff", "enterprise_focus": "sells to enterprise",
    "enterprise_sales_hiring": "hiring enterprise sales", "cloud_stack": "cloud-native stack",
    "cloud_delivery": "sells a hosted SaaS or API product", "questionnaire": "customers ask for security reviews",
}


def tier(score):
    return "Qualify" if score >= QUALIFY else "Review" if score >= REVIEW else "Drop"


def stage_answer(ev, stage):
    """S2 p36 'Right stage?': a named Series A–C, five or more open roles, or an enterprise tier on pricing."""
    if stage in TARGET_STAGES:
        return f"{stage} named in the funding news"
    if (ev["_open_roles"] or 0) >= 5:
        return f"{ev['_open_roles']} open roles"
    if ev.get("_enterprise_tier"):
        return "enterprise tier on the pricing page"
    return None


def _cert_gap(ev):
    c = ev["compliance"]
    v = c["value"]
    if v == "in_progress":
        return 15, "working toward a certification"
    if v == "not_mentioned":
        return (12, "no certification shown") if ev["enterprise_focus"]["value"] else (9, "no certification shown")
    if v == "certified" and not c["self_attested"]:
        return 5, "certification only in hosting or partner wording"
    return 0, None


def score(ev, stage):
    """Returns (total, breakdown {signal: {points, max, known, parts:[{dim, points}]}}, confidence, reasons)."""
    yes = lambda d: ev[d]["value"] is True          # noqa: E731
    known = lambda d: ev[d]["value"] is not None    # noqa: E731
    bd, reasons = {}, []

    parts = [("enterprise_focus", 15 if yes("enterprise_focus") else 0),
             ("enterprise_sales_hiring", 10 if yes("enterprise_sales_hiring") else 0)]
    bd["enterprise_pressure"] = {"parts": parts, "known": known("enterprise_focus") or known("enterprise_sales_hiring")}

    parts = [("compliance_hiring", 15 if yes("compliance_hiring") else 0),
             ("jd_compliance", 5 if yes("jd_compliance") else 0),
             ("compliance", 5 if ev["compliance"]["value"] == "in_progress" else 0),
             ("security_hiring", 5 if yes("security_hiring") else 0),
             # weaker, and never on top of the same idea already counted from job posts or a certification in progress
             ("questionnaire", 3 if yes("questionnaire") and not yes("jd_compliance")
              and ev["compliance"]["value"] != "in_progress" else 0)]
    bd["compliance_intent"] = {"parts": parts, "known": known("compliance_hiring") or known("security_hiring")}

    roles = ev["_open_roles"] or 0
    m = ev["company_size"]["min"]
    parts = [("funding_stage", 7 if stage in TARGET_STAGES else 0),
             ("open_roles", 5 if roles >= 10 else 4 if roles >= 5 else 2 if roles >= 1 else 0),
             ("company_size", 3 if m is not None and GROWTH_SIZE[0] <= m <= GROWTH_SIZE[1] else 0)]
    bd["growth_momentum"] = {"parts": parts, "known": stage is not None or ev["_open_roles"] is not None or m is not None}

    pts, why = _cert_gap(ev)
    bd["certification_gap"] = {"parts": [("compliance", pts)], "known": ev["compliance"]["value"] is not None}

    areas = ev["regulated_data"]["areas"]
    bd["security_sensitive"] = {"parts": [("regulated_data", 10 if len(areas) >= 2 else 7 if areas else 0)],
                                "known": ev["regulated_data"]["value"] is not None or bool(areas)}
    bd["cloud_native"] = {"parts": [("cloud_stack", 10 if yes("cloud_stack") else 0),
                                    ("cloud_delivery", 5 if yes("cloud_delivery") and not yes("cloud_stack") else 0)],
                          "known": known("cloud_stack")}

    for k, b in bd.items():
        b["max"] = WEIGHTS[k]
        b["points"] = min(WEIGHTS[k], sum(p for _, p in b["parts"]))
        b["parts"] = [{"dim": d, "points": p} for d, p in b["parts"]]
    total = sum(b["points"] for b in bd.values())
    confidence = round(sum(1 for b in bd.values() if b["known"]) / len(bd), 2)
    # reasons: the strongest scoring evidence, in plain words
    scored = sorted(((p["points"], p["dim"]) for b in bd.values() for p in b["parts"] if p["points"] > 0), reverse=True)
    for _, d in scored:
        if d in PHRASES:
            r = PHRASES[d]
        elif d == "compliance":
            r = why or "working toward a certification"
        elif d == "regulated_data":
            r = "handles " + ", ".join(areas[:2]).lower()
        else:
            continue
        if r not in reasons:
            reasons.append(r)
        if len(reasons) == 3:
            break
    if ev["company_size"].get("own") and size_fit(m)[0] == "near":
        reasons.append(size_fit(m)[1])
    return min(100, total), bd, confidence, reasons


def unknown_signals(bd):
    """Signals with no evidence either way. 'Looked and found nothing' is negative evidence and is known."""
    return [k for k, b in bd.items() if not b["known"]]


def ceiling(total, bd):
    """The highest score the company could reach if every unknown signal turned out positive."""
    return min(100, total + sum(b["max"] - b["points"] for b in bd.values() if not b["known"]))


def at_stake(total, bd):
    """The band boundary an unknown signal could still push the company across, or None."""
    top = ceiling(total, bd)
    if total < REVIEW <= top:
        return "review"
    if total < QUALIFY <= top:
        return "qualify"
    return None


SIZE_BAND, SIZE_LIMITS = (50, 200), (20, 500)     # S5 p16: 45 and 220 are close enough, 600 is not


def size_fit(n):
    """('in' | 'near' | 'far' | None, why). Unknown size never decides anything."""
    if n is None:
        return None, "company size not stated"
    low, high = SIZE_BAND
    if low <= n <= high:
        return "in", f"{n} employees, inside the {low}-{high} band"
    if SIZE_LIMITS[0] <= n <= SIZE_LIMITS[1]:
        return "near", f"{n} employees, just outside the {low}-{high} band but close enough"
    return "far", f"{n} employees is far outside the {low}-{high} band"


def disqualifier(ev, stage, customer=False):
    """Short-circuits of the Evidence Map (S2 p36): one of these ends the assessment."""
    if customer:
        return "Existing Sprinto customer (on your customer list)"
    if ev["b2b_software"]["value"] is False:
        return "Not B2B software"
    if ev["_competitor"]:
        return "Compliance-automation vendor (competitor)"
    if ev["compliance"]["provider"] == "Sprinto":
        return "Already a Sprinto customer (trust centre powered by Sprinto)"
    if stage is not None and stage not in TARGET_STAGES:
        return "Not Series A–C"
    c = ev["compliance"]
    if c["value"] == "certified" and c["self_attested"] and c["frameworks"]:
        return "Already certified (" + ", ".join(c["frameworks"][:3]) + ")"
    size = ev["company_size"]
    if size.get("own") and size_fit(size["min"])[0] == "far":
        return "Company size: " + size_fit(size["min"])[1]
    return None


# ---- point-of-contact ladder (S2 p6; lower is better) -------------------------------------------------
POC_TIERS = [
    (1, "Head of Security / CISO / Head of Compliance", re.compile(
        r"chief compliance officer|\bcco\b|(?:head|vp|vice president|director|lead|manager|officer) (?:of )?(?:global )?"
        r"(?:compliance|grc|risk|governance)|compliance (?:lead|manager|officer|head|director)|privacy officer|\bdpo\b|"
        r"data protection officer|\bciso\b|\bcso\b|chief (?:information )?security officer|security officer|"
        r"(?:head|vp|vice president|director) (?:of )?(?:information |cyber |product )?security|"
        r"security (?:lead|manager|head|director)\b(?!.*engineer)", re.I)),
    (2, "Head of IT / Director of Infrastructure", re.compile(
        r"\bcio\b|chief information officer|(?:head|vp|vice president|director) (?:of )?(?:it|information technology|"
        r"infrastructure|platform|devops|cloud operations)\b|\bit (?:director|head|manager)\b|infrastructure (?:lead|head|director)",
        re.I)),
    (3, "CTO / VP Engineering", re.compile(
        r"\bcto\b|chief (?:technology|technical) officer|(?:vp|vice president|head|svp) (?:of )?engineering", re.I)),
    (4, "Founder / CEO", re.compile(r"\bceo\b|chief executive|\bco-?founder\b|\bfounder\b", re.I)),
]
EARLY_STAGE_HEADCOUNT = 50        # under ~50 people: go straight to the CTO or Founder
EXACT_TITLES = re.compile(r"^(?:chief compliance officer|head of compliance|ciso|chief information security officer|"
                          r"cto|chief technology officer|ceo|chief executive officer|co-?founder|founder)$", re.I)
EXCLUDE_TITLE = re.compile(r"\b(former|ex-|assistant|deputy|interim|intern|advis[eo]r|board|investor)\b|"
                           r"\bto (?:the )?(?:ceo|cto)\b", re.I)


def poc_tier(title, headcount=None):
    """Rung on the ladder, or None (nobody below the ladder: no junior ICs). Small companies skip rungs 1–2."""
    if not title or EXCLUDE_TITLE.search(title):
        return None
    for t, _, rx in POC_TIERS:
        if rx.search(title):
            if headcount is not None and headcount < EARLY_STAGE_HEADCOUNT and t < 3:
                return None
            return t
    return None


def rubric_table():
    return [{"key": k, "group": g, "points": p, "how": h} for k, g, p, h in RUBRIC]


def ladder_table():
    return [{"rung": t, "who": w} for t, w, _ in POC_TIERS]
