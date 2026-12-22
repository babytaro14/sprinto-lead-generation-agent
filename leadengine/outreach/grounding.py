"""Evidence index with stable IDs, and the claim check. Enforced in code: a failing draft is held."""
import re

from .. import config, db

STOP = set("""a an the and or but of to in on for with at by from as is are was were be been being it its this that these
those you your we our they their he she his her i me my us them there here which who whom whose what when where why how
not no so if then than too very can could would should will just also into about over after before up down out more most
some any each other such only own same few both all do does did have has had having""".split())
GENERIC = set("""scale scaling team teams platform company companies noticed saw see seeing seems looks like recently new
working toward towards help helps helping make makes making work works quick note reach reaching out wanted want thought
saw congrats congratulations hi hello best regards thanks great growing growth now currently usually often typically
across""".split())
NUM_RE = re.compile(r"\$?\d[\d,.]*\s?(?:%|[kmb]n?\b|million|billion)?", re.I)
LABELS = {
    "funding_stage": "funding round", "b2b_software": "what they sell", "enterprise_focus": "sells to enterprise",
    "compliance_hiring": "hiring for compliance", "security_hiring": "hiring for security",
    "enterprise_sales_hiring": "hiring enterprise sales", "jd_compliance": "job posts mention compliance work",
    "compliance": "compliance status", "regulated_data": "regulated data", "company_size": "company size",
    "cloud_stack": "cloud stack", "cloud_delivery": "hosted SaaS or API product",
    "questionnaire": "customer security reviews",
}


def tokens(text):
    return [t for t in re.findall(r"[a-z0-9][a-z0-9.+'-]*", (text or "").lower())]


def content_words(text):
    return {t.strip(".'") for t in tokens(text) if t not in STOP and t not in GENERIC and len(t) > 1}


def build_index(conn, company, contact):
    """Positive evidence only: a quote proving a negative must never become a claim."""
    idx = {}
    name = company["name"] or company["website"]
    counters = {}
    for e in db.evidence_for(conn, company["id"]):
        if not e["positive"]:
            continue
        n = counters.get(e["dim"], 0)
        counters[e["dim"]] = n + 1
        key = "funding#0" if e["dim"] == "funding_stage" and n == 0 else f"{e['dim']}#{n}"
        idx[key] = {"label": LABELS.get(e["dim"], e["dim"]), "text": e["quote"] or e["answer"], "url": e["source_url"],
                    "kind": "prospect", "dim": e["dim"], "answer": e["answer"]}
    if company.get("one_liner"):
        idx["about#0"] = {"label": "what they do", "text": company["one_liner"], "url": f"https://{company['website']}/",
                          "kind": "prospect", "dim": "about", "answer": ""}
    if company.get("funding_stage") and company.get("headline"):
        idx.setdefault("funding#0", {"label": "funding round", "text": company["headline"], "url": company["source_url"],
                                     "kind": "prospect", "dim": "funding_stage", "answer": company["funding_stage"]})
    if contact:
        idx["contact#0"] = {"label": "recipient", "text": f"{contact.get('name') or ''}, {contact.get('title') or ''}",
                            "url": contact.get("source_url") or "", "kind": "contact", "dim": "contact", "answer": ""}
    for i, fact in enumerate(config.seller_facts()):
        idx[f"seller#{i}"] = {"label": "approved Sprinto fact", "text": fact, "url": "", "kind": "seller",
                              "dim": "seller", "answer": ""}
    for v in idx.values():
        v["topic"] = content_words(v["label"] + " " + name + " " + v["answer"])
    return idx


def check(subject, body, claims, index, extra_allowed=(), company_name=""):
    problems, out = [], []
    prospect_ok = False
    for c in claims or []:
        text, eid = (c.get("text") or "").strip(), (c.get("evidence_id") or "").strip()
        item = {"text": text, "evidence_id": eid, "ok": False, "problem": None}
        src = index.get(eid)
        if not src:
            item["problem"] = f"unknown evidence id '{eid}'"
        else:
            item.update(quote=src["text"], url=src["url"], label=src["label"], kind=src["kind"])
            words = content_words(text) - content_words(company_name)
            quote_words = content_words(src["text"])
            covered = {w for w in words if w in quote_words or w in src["topic"] or
                       any(w[:5] == q[:5] for q in quote_words if len(w) >= 5 and len(q) >= 5)}
            if not words:
                item["ok"] = True
            elif len(covered) / len(words) >= 0.6 and (covered & quote_words or covered <= src["topic"] or
                                                        any(w[:5] == q[:5] for w in covered for q in quote_words)):
                item["ok"] = True
            else:
                missing = sorted(words - covered)[:5]
                item["problem"] = "not backed by the quote: " + ", ".join(missing)
        if item["ok"] and item.get("kind") == "prospect":
            prospect_ok = True
        if not item["ok"]:
            problems.append(f"Claim “{text[:60]}”: {item['problem']}")
        out.append(item)
    if not prospect_ok:
        problems.append("No grounded claim about the prospect")
    allowed_text = " ".join(v["text"] + " " + v.get("answer", "") for v in index.values()) + " " + " ".join(extra_allowed)
    allowed_nums = {_num(n) for n in NUM_RE.findall(allowed_text)}
    for n in NUM_RE.findall(subject + "\n" + body):
        if _num(n) and _num(n) not in allowed_nums:
            problems.append(f"Number “{n.strip()}” is not in the evidence")
    return {"ok": not problems, "claims": out, "problems": problems}


def _num(s):
    digits = re.sub(r"[^\d.]", "", s or "").strip(".")
    if not digits:
        return ""
    unit = re.search(r"%|million|billion|[kmb]n?\b", s or "", re.I)
    return digits + (unit.group(0)[0].lower() if unit else "")
