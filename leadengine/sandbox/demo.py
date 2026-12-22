"""Offline sandbox: every host (news, company sites, ATS, Serper, Tavily, Hunter, the LLM) is served by
httpx.MockTransport from fictional fixtures on .example domains. No keys, no network, nothing is emailed."""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx

from .. import config, db, fetch
from .zoho import FakeZoho

NOW = datetime.now(timezone.utc)
ZOHO = FakeZoho()


def _rss(items):
    out = ['<?xml version="1.0"?><rss version="2.0"><channel><title>Fixture</title>']
    for i, (title, slug) in enumerate(items):
        date = format_datetime(NOW - timedelta(days=i % 5))
        out.append(f"<item><title>{title}</title><link>https://techcrunch.com/2026/12/{slug}/</link>"
                   f"<guid>tc-{slug}</guid><pubDate>{date}</pubDate><description>{title}</description></item>")
    out.append("</channel></rss>")
    return "".join(out)


HEADLINES = [
    ("Medivault raises $30M Series B to secure patient data workflows", "medivault-series-b"),
    ("Ledgerly lands $12M Series A for small-business lending software", "ledgerly-series-a"),
    ("ComplyFast raises $20M Series B for its compliance automation platform", "complyfast-series-b"),
    ("Snackbox raises $15M Series A to deliver healthy office snacks", "snackbox-series-a"),
    ("Shellapp raises $8M Series A for developer workflows", "shellapp-series-a"),
    ("PayrollNimbus raises $25M Series A to run payroll for mid-size employers", "payrollnimbus-series-a"),
    ("Orbital Freight raises $9M Series A as logistics SaaS for shippers", "orbital-series-a"),
    ("BigCo raises $200M Series D at a $2B valuation", "bigco-series-d"),
    ("Tinyco raises $2M seed round", "tinyco-seed"),
    ("Medivault raises $30M Series B to secure patient data workflows", "medivault-dup"),
    ("Apple unveils a new laptop lineup", "apple-laptop"),
]

SITES = {
    "medivault.example": {
        "/": """<html><head><title>Medivault: secure clinical workflows for hospitals</title></head><body>
<nav><a href="/about">About</a><a href="/pricing">Pricing</a><a href="/security">Security</a>
<a href="/careers">Careers</a></nav>
<h1>Medivault: secure clinical workflows for hospitals</h1>
<p>Medivault is the platform for hospitals and clinical teams to share patient data safely. Book a demo.</p>
<p>Trusted by 40 hospitals. Integrates with your EHR. HIPAA-ready workflows for healthcare providers.</p>
<p>Enterprise plan with SSO, SAML and audit logs. Contact sales.</p></body></html>""",
        "/security": """<html><body><h1>Security at Medivault</h1>
<p>Our SOC 2 Type II audit is underway and expected by Q3. We encrypt all patient data at rest.</p></body></html>""",
        "/careers": """<html><body><h1>Careers</h1><p>We're hiring.</p>
<a href="https://boards.greenhouse.io/medivault">See open roles</a></body></html>""",
        "/about": """<html><body><h1>About</h1><p>Our team</p>
<p>Priya Raman — Head of Compliance</p><p>Arjun Mehta — CTO</p>
<p>"Medivault saved us weeks." Dana Fox — Head of Compliance, Northwind Clinics</p>
<p>We are a team of 85 employees in Bengaluru and Boston.</p></body></html>""",
        "/pricing": "<html><body><h1>Pricing</h1><p>Team and Enterprise plans. SSO and SLA on Enterprise.</p></body></html>",
    },
    "ledgerly.example": {
        "/": """<html><head><title>Ledgerly | Lending software for banks</title></head><body>
<h1>Ledgerly</h1><p>Ledgerly gives banks and credit unions a lending platform for small-business loans.</p>
<p>Request a demo. Built for lending teams. API-first. KYC and AML checks built in for financial institutions.</p>
<a href="/trust">Trust</a> <a href="https://jobs.lever.co/ledgerly">Jobs</a></body></html>""",
        "/trust": """<html><body><h1>Trust Center</h1><p>Ledgerly is SOC 2 Type II certified and ISO 27001 certified.</p>
<p>Trust center powered by Vanta</p></body></html>""",
        "/pricing": "<html><body><h1>Pricing</h1><p>Enterprise: SSO, SCIM, dedicated account manager.</p></body></html>",
    },
    "complyfast.example": {
        "/": """<html><head><title>ComplyFast</title></head><body><h1>ComplyFast</h1>
<p>The compliance automation platform for startups. Get SOC 2 compliant in weeks. Book a demo. For teams.</p>
</body></html>""",
    },
    "snackbox.example": {
        "/": """<html><head><title>Snackbox</title></head><body><h1>Snackbox healthy snacks</h1>
<p>Shop now. Add to cart. Free shipping on your first box. Download the app.</p></body></html>""",
    },
    "payrollnimbus.example": {
        "/": """<html><head><title>PayrollNimbus | Payroll and HRIS for growing companies</title></head><body>
<h1>PayrollNimbus</h1><p>Payroll and HRIS software for HR teams at companies with 50 to 2,000 employees.</p>
<p>Book a demo. Trusted by 300 businesses. Employee data, payroll and background checks in one place.</p>
<p>Enterprise plan: SSO, SCIM, audit logs and a dedicated account manager.</p>
<a href="/security">Security</a> <a href="https://jobs.ashbyhq.com/payrollnimbus">Careers</a></body></html>""",
        "/security": """<html><body><h1>Security</h1><p>We are working towards ISO 27001 certification this year.</p>
<p>Employee data is encrypted at rest and in transit.</p></body></html>""",
    },
    "shellapp.example": {"/": "<html><head><title>Shellapp</title></head><body><div id=root></div></body></html>"},
    "orbitalfreight.example": {
        "/": """<html><head><title>Orbital Freight: logistics SaaS for shippers</title></head><body>
<h1>Orbital Freight</h1><p>Logistics software for shipping teams. Start your free trial. Integrates with your ERP.</p>
<p>Contact sales for enterprise.</p></body></html>""",
    },
}
ATS = {
    ("boards-api.greenhouse.io", "medivault"): {"jobs": [
        {"title": "GRC Manager", "content": "&lt;p&gt;Own our SOC 2 audit readiness and security questionnaires.&lt;/p&gt;"},
        {"title": "Senior Backend Engineer", "content": "<p>Build APIs.</p>"},
        {"title": "Enterprise Account Executive", "content": "<p>Sell to hospitals.</p>"}]},
    ("api.ashbyhq.com", "payrollnimbus"): {"jobs": [
        {"title": "Compliance Manager", "descriptionPlain": "Lead our ISO 27001 certification and vendor security reviews."},
        {"title": "Security Engineer", "descriptionPlain": "Cloud security."},
        {"title": "Account Executive", "descriptionPlain": "Sell."}]},
    ("api.lever.co", "ledgerly"): [
        {"text": "Security Engineer", "descriptionPlain": "Harden our cloud."},
        {"text": "Product Designer", "descriptionPlain": "Design."},
        {"text": "Enterprise Account Executive", "descriptionPlain": "Sell to banks."}],
}
HUNTER = {
    "medivault.example": {"pattern": "{first}", "emails": [
        {"value": "priya@medivault.example", "first_name": "Priya", "last_name": "Raman", "position": "Head of Compliance",
         "confidence": 94, "verification": {"status": "valid"}},
        {"value": "arjun@medivault.example", "first_name": "Arjun", "last_name": "Mehta", "position": "CTO",
         "confidence": 90, "verification": {"status": "valid"}}]},
    "ledgerly.example": {"pattern": "{first}.{last}", "emails": [
        {"value": "sam.lee@ledgerly.example", "first_name": "Sam", "last_name": "Lee", "position": "Chief Technology Officer",
         "confidence": 88, "verification": {"status": "accept_all"}},
        {"value": "info@ledgerly.example", "first_name": None, "last_name": None, "position": None, "confidence": 99}]},
    "orbitalfreight.example": {"pattern": None, "emails": []},
    "payrollnimbus.example": {"pattern": "{first}", "emails": [
        {"value": "lena@payrollnimbus.example", "first_name": "Lena", "last_name": "Okafor", "position": "CISO",
         "confidence": 91, "verification": {"status": "valid"}}]},
}


def _json(data, code=200):
    return httpx.Response(code, json=data)


def _html(body, code=200):
    return httpx.Response(code, text=body, headers={"content-type": "text/html; charset=utf-8"})


def handle(request: httpx.Request):
    host, path = request.url.host, request.url.path
    if path == "/robots.txt":
        return httpx.Response(404)
    if host == "techcrunch.com":
        if path.endswith("/feed/"):
            items = HEADLINES if "venture" in path else []
            return httpx.Response(200, text=_rss(items), headers={"content-type": "application/rss+xml"})
        slug = path.strip("/").split("/")[-1]
        name = slug.split("-")[0]
        site = next((h for h in SITES if h.startswith(name)), None)
        link = f'<a href="https://{site}/">{name.title()}</a>' if site else ""
        return _html(f"<html><body><h1>{slug}</h1><p>Funding news story text long enough to be read.</p>{link}"
                     f"<p>More words so the page is not empty. More words. More words.</p></body></html>")
    if host in SITES:
        page = SITES[host].get(path.rstrip("/") or "/") or SITES[host].get(path)
        return _html(page) if page else httpx.Response(404)
    if host.startswith(("accounts.zoho.", "www.zohoapis.")):
        return ZOHO(request)
    if host.startswith("trust.") or host.startswith("www."):
        return httpx.Response(404)
    if host in ("boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com", "apply.workable.com"):
        parts = [p for p in path.split("/") if p]
        slug = parts[2] if host == "boards-api.greenhouse.io" else parts[-1]
        data = ATS.get((host, slug))
        return _json(data) if data is not None else httpx.Response(404)
    if host == "google.serper.dev":
        return _json({"organic": []})
    if host == "api.tavily.com":
        return _json({"results": []})
    if host == "api.hunter.io":
        q = dict(request.url.params)
        if path.endswith("domain-search"):
            return _json({"data": HUNTER.get(q.get("domain"), {"emails": []})})
        if path.endswith("email-verifier"):
            return _json({"data": {"status": "valid"}})
        if path.endswith("email-finder"):
            return _json({"data": {"email": None, "score": 0}})
        if path.endswith("account"):
            return _json({"data": {"plan_name": "Sandbox", "requests": {"searches": {"used": 3, "available": 25},
                                                                         "verifications": {"used": 2, "available": 50}}}})
    if host == "llm.demo.local":
        req = json.loads(request.content)
        prompt = req["messages"][1]["content"]
        if req.get("tools"):
            name, args = fake_tool(prompt, [t["function"]["name"] for t in req["tools"]])
            calls = [{"id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}] if name else []
            return _json({"choices": [{"message": {"content": "", "tool_calls": calls}, "finish_reason": "tool_calls"}]})
        return _json({"choices": [{"message": {"content": json.dumps(fake_llm(prompt))}, "finish_reason": "stop"}]})
    return httpx.Response(404)


def fake_tool(prompt, allowed):
    """A stand-in for the model's tool choice in the booking agent. Reads the STATE, the slot lists and the reply."""
    state = json.loads(re.search(r"^STATE.*?\n(\{.*?\})$", prompt, re.M | re.S).group(1))
    reply = prompt.split("REPLY:", 1)[-1].split("\n\nPick exactly", 1)[0].lower()
    free = re.findall(r"(\d{4}-\d\d-\d\dT[\d:]+[+-][\d:]+)", prompt.split("Free slots", 1)[-1].split("\n", 1)[0])
    proposed = re.findall(r"(\d{4}-\d\d-\d\dT[\d:]+[+-][\d:]+)", prompt.split("Times proposed so far:", 1)[-1].split("\n", 1)[0])
    if "update_crm" in allowed and len(allowed) == 1:
        return "update_crm", {"outcome": "declined" if state["reply_status"] == "not_interested" else "meeting_booked",
                              "note": "first call booked" if state["meeting_status"] == "confirmed" else "declined"}
    if state["meeting_status"] == "pending_confirmation":
        if "not interested" in reply or "no thanks" in reply:
            return "update_crm", {"outcome": "declined", "note": "declined the call"}
        if "none of" in reply or "don't work" in reply or "do not work" in reply:
            return "check_calendar", {"times": []}
        for i, word in enumerate(("first", "second", "third")):
            if word in reply and i < len(proposed):
                return "book_meeting", {"start": proposed[i]}
        if "works" in reply and proposed:
            return "book_meeting", {"start": proposed[0]}
        return "", {}
    if not state["calendar_checked"]:
        return "check_calendar", {"times": []}
    return "propose_time", {"times": free[:3]}


def fake_llm(prompt):
    task = re.match(r"TASK: (\w+)", prompt)
    task = task.group(1) if task else ""
    if task == "stage1":
        out = []
        for m in re.finditer(r"^(\d+)\. (.+?) \|\|", prompt, re.M):
            title = m.group(2)
            name = re.split(r"\s(?:raises|lands|unveils)\b", title)[0]
            st = re.search(r"Series [A-D]|seed", title, re.I)
            out.append({"i": int(m.group(1)), "company": name, "stage": st.group(0).title() if st else None,
                        "b2b_software": None if "snack" not in title.lower() else False})
        return {"results": out}
    if task == "page":
        return {"one_liner": None}
    if task == "summary":
        return {"summary": "Fixture company with compliance signals.", "angle": "Open with their strongest signal."}
    if task == "draft":
        ev = re.findall(r"^\[((?:compliance_hiring|compliance|jd_compliance|regulated_data|funding)#\d+)\] ([^:]+): (.*?)(?: \(source|$)",
                        prompt, re.M)
        facts = re.findall(r"^\[(seller#\d+)\] [^:]+: (.*?)$", prompt, re.M)
        to = re.search(r"to (\w+)", prompt.split("\n")[1])
        sender = re.search(r"sign-off '([^']*)'", prompt).group(1)
        claims, lines = [], []
        if ev:
            eid, label, text = ev[0]
            s = f"I noticed {label} at your company."
            lines.append(s)
            claims.append({"text": s, "evidence_id": eid})
        if facts:
            lines.append(facts[0][1])
            claims.append({"text": facts[0][1], "evidence_id": facts[0][0]})
        if "Write a clearly different one" in prompt:
            lines.insert(0, "Quick question.")
        body = (f"Hi {to.group(1) if to else 'there'},\n\nHope you're doing great! " + " ".join(lines)
                + "\n\nWorth a 15-minute call next week?\n\nBest,\n" + sender)
        return {"subject": "Quick idea for your compliance roadmap", "body": body, "claims": claims}
    if task == "disagreement":
        return {"score": 35, "categories": ["opener", "length"], "reasons": ["removed small-talk opener", "shorter"],
                "summary": "removed small-talk opener; shorter"}
    if task == "style_rules":
        return {"rules": [{"rule": "Skip small-talk openers; start with the reason for writing.", "support": [1, 2]}]}
    if task == "booked_change":
        body = prompt.split("MESSAGE:", 1)[-1].split("\n\nReply with JSON", 1)[0].strip()
        low, day = body.lower(), re.search(r"booked for: \w+ (\d+) (\w+)", prompt)
        out = {"kind": "other", "new_time": None, "shift_minutes": None, "time_words": None, "late_minutes": None}
        at = re.search(r"(?:push|move)(?: it| the call)? to (\d{1,2})(?::(\d\d))?", low)
        if "cancel" in low:
            out["kind"] = "cancel"
        elif at:
            year = re.search(r"Now: \w+ \d+ \w+ (\d{4})", prompt).group(1)
            when = datetime.strptime(f"{day.group(1)} {day.group(2)} {year}", "%d %b %Y")
            h = int(at.group(1))
            when = when.replace(hour=h + 12 if h < 8 else h, minute=int(at.group(2) or 0))
            out.update(kind="move", new_time=when.isoformat(), time_words=at.group(0))
        elif "another day" in low or "can't make it" in low:
            out["kind"] = "move"
        elif "late" in low:
            n = re.search(r"(\d+) min", low)
            out.update(kind="running_late", late_minutes=int(n.group(1)) if n else None)
        elif "see you" in low or "thanks" in low:
            out["kind"] = "thanks"
        return out
    if task == "answer":
        asked = prompt.split("(cite", 1)[0].lower()
        facts = re.findall(r"^\[(seller#\d+)\] [^:]+: (.*?)$", prompt, re.M)
        to = re.search(r" to (\w+)", prompt.split("\n")[1])
        sender = re.search(r"sign-off '([^']*)'", prompt).group(1)
        hi = f"Hi {to.group(1) if to else 'there'},\n\n"
        if ("integrat" in asked or "tools" in asked) and len(facts) > 1:
            return {"body": f"{hi}Good question. {facts[1][1]}.\n\nBest,\n{sender}", "missing": [],
                    "claims": [{"text": facts[1][1] + ".", "evidence_id": facts[1][0]}]}
        return {"body": f"{hi}Thanks for asking. Let me check and come back to you with a clear answer.\n\nBest,\n{sender}",
                "missing": ["what they asked"], "claims": []}
    if task == "reply":
        body = prompt.split("REPLY:", 1)[-1].lower()
        if "how much" in body or "do you integrate" in body or "does it work with" in body:
            return {"classification": "question"}
        if "out of office" in body:
            return {"classification": "out_of_office", "return_date": None}
        if "call" in body or "demo" in body or "tuesday" in body:
            return {"classification": "interested"}
        if "not interested" in body or "no thanks" in body:
            return {"classification": "not_interested"}
        return {"classification": "unclear", "suggested_response": "Thanks! Could you say a bit more?"}
    return {}


def enable():
    config.DEMO = True
    fetch.set_transport(httpx.MockTransport(handle))
    os.environ["SENDER_NAME"] = "Demo Sender"
    os.environ["EMAIL_PROVIDER"] = "dryrun"


def setup(path=None):
    enable()
    from ..booking import calendar as _cal
    _cal.reset_fake()
    path = path or str(config.ROOT / "data" / "demo.db")
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    db._initialised.discard(path)
    with db.connect(path) as conn:
        db.mark_dataset(conn, "demo")
    return path


def run_story(path, log=print, pause=0):
    """Discovery, then a scripted human: edit + approve + send, a reply, learning, a rule.
    pause: seconds between the prospect's messages, so the timeline (kept to the second) shows them in turn."""
    from .. import pipeline
    from ..outreach import replies, review, sending
    from ..learning import rules
    pipeline.run_daily("demo", path=path)
    with db.connect(path) as conn:
        drafts = db.rows(conn.execute("SELECT * FROM draft WHERE status='pending' AND kind='outreach' ORDER BY id"))
        for d in drafts[:1]:      # send one; leave the rest in the review queue
            body = d["body"].replace("Hope you're doing great! ", "")
            r = review.approve(conn, d["id"], d["subject"], body, review.text_hash(d["subject"], d["body"]))
            res = sending.send_draft(conn, r["id"], learn_async=False)
            log(f"demo: sent draft {d['id']} -> {res.get('ok')} {res.get('blocks') or ''}")
        sent = db.rows(conn.execute("SELECT s.* FROM send s JOIN company c ON c.id=s.company_id WHERE c.source IS NOT 'simulated' ORDER BY s.id"))
        if sent:
            replies.record_reply(conn, sent[0]["company_id"], "Sounds useful. Can we do a call on Tuesday?",
                                 sent[0]["id"], actor="human")
            time.sleep(pause)
            # Sequence 2: the agent proposed times; the prospect turns them down, then takes the second new one.
            replies.record_reply(conn, sent[0]["company_id"], "None of those work, sorry, I'm travelling.",
                                 sent[0]["id"], actor="human")
            time.sleep(pause)
            replies.record_reply(conn, sent[0]["company_id"], "The second one works.", sent[0]["id"], actor="human")
            b = db.one(conn.execute("SELECT * FROM booking WHERE company_id=?", (sent[0]["company_id"],)))
            if b:
                log(f"demo: booking agent finished as '{b['status']}': {b['state_json'][:160]}")
            from .. import zoho
            res = zoho.sync(conn)
            log(f"demo: {res['synced']} CRM row copied to a practice Zoho")
        for r in db.rows(conn.execute("SELECT id FROM style_rule WHERE status='proposed'")):
            rules.decide(conn, r["id"], True)
    log("demo story finished")
