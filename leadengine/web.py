"""FastAPI JSON API + one static dashboard. Bound to 127.0.0.1. POSTs from another origin are refused."""
import csv
import io
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import access, config, contacts, db, evidence_page, ingest, live, llm, pipeline, research, rubric, scan, scheduler, search, timeline, zoho
from .learning import disagreement, rules
from .outreach import answers, attempts, drafter, grounding, guardrails, replies, review, senders, sending

STATIC = Path(__file__).parent / "static"


NEWEST = {"Cache-Control": "no-cache"}      # a browser asks for the page again each time: an old copy would hide an update


def create_app(path=None, with_scheduler=True, news_runs=True):
    path = path or config.db_path()

    @asynccontextmanager
    async def lifespan(app):
        db.connect(path).close()
        pipeline.mark_stale_runs(path)
        stop = scheduler.start_thread(path, news_runs) if with_scheduler else None
        yield
        if stop:
            stop.set()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin") or request.headers.get("referer")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        if not access.allowed(request):
            return JSONResponse({"detail": "Only the operator can do this. Enter the PIN first."}, status_code=401)
        return await call_next(request)

    def conn():
        return db.connect(path)

    def bg(fn, *a):
        threading.Thread(target=fn, args=a, daemon=True).start()

    @app.get("/live")
    def live_page():
        return FileResponse(STATIC / "live.html", headers=NEWEST)

    @app.get("/api/live")
    def live_state(request: Request):
        with conn() as c:
            return live.state(c, access.is_operator(request)) | {"pin": bool(access.pin())}

    @app.get("/evidence")
    def evidence_html():
        return FileResponse(STATIC / "evidence.html", headers=NEWEST)

    @app.get("/api/evidence")
    def evidence_state():
        with conn() as c:
            return evidence_page.state(c)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/api/unlock")
    def unlock(request: Request, p: dict = Body(...)):
        ok = access.try_pin(p.get("pin")) if access.pin() else True
        if not ok:
            raise HTTPException(429 if ok is None else 403, "Too many wrong tries. Wait 10 minutes." if ok is None else "That is not the PIN.")
        res = JSONResponse({"ok": True})
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        res.set_cookie(access.COOKIE, access.token() if access.pin() else "", max_age=43200, httponly=True, samesite="strict", secure=secure)
        return res

    @app.post("/api/pause")
    def pause(p: dict = Body(...)):
        """Stops every outgoing email and the reading of replies. Replies wait in Gmail and are answered after Resume."""
        on = p.get("on") is True
        with conn() as c:
            if on != attempts.paused(c):
                db.set_setting(c, "paused", "yes" if on else "no")
                db.audit(c, "paused" if on else "resumed", "human")
            return {"paused": on}

    @app.post("/api/companies/{cid}/verdict")
    def verdict(cid: int, p: dict = Body(...)):
        """Your own answer to "does it fit?", kept apart from the score so the two can be compared."""
        if p.get("fit") not in ("yes", "no"):
            raise HTTPException(400, "yes or no")
        with conn() as c:
            if not db.get_company(c, cid):
                raise HTTPException(404)
            c.execute("UPDATE company SET human_fit=? WHERE id=?", (p["fit"], cid))
            return {"ok": True}

    @app.get("/")
    def index(request: Request):
        if not access.is_operator(request):
            return RedirectResponse("/live")
        return FileResponse(STATIC / "dashboard.html", headers=NEWEST)

    # ---- status -----------------------------------------------------------------------------------
    @app.get("/api/status")
    def status():
        with conn() as c:
            last = db.one(c.execute("SELECT id, trigger, status, started_at, finished_at, stats_json FROM run "
                                    "ORDER BY id DESC LIMIT 1"))
            sender = senders.get_sender(c)
            ready, why = sender.ready()
            counts = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM company GROUP BY status")}
            pending = c.execute("SELECT COUNT(*) FROM draft WHERE status IN ('pending','edited','approved')").fetchone()[0]
            unresolved = c.execute("SELECT COUNT(*) FROM reply WHERE resolved=0 AND "
                                   "(classification='unclear' OR detail='booked_call')").fetchone()[0]
            return {"running": pipeline.is_running(), "last_run": last, "dataset": db.dataset(c),
                    "next_run": scheduler.next_run().isoformat() if with_scheduler and news_runs else None,
                    "reply_check": {**replies.poll_state,
                                    "minutes": scheduler.reply_minutes() if with_scheduler else 0},
                    "llm": config.llm_enabled(), "model": config.env("LLM_MODEL") if not config.DEMO else "sandbox",
                    "tavily": search.tavily_enabled(), "serper": search.serper_enabled(), "hunter": contacts.enabled(),
                    "hunter_account": contacts.account(c) if contacts.enabled() else None,
                    "provider": sender.name, "provider_real": sender.real, "provider_ready": ready, "provider_why": why,
                    "mailbox": sender.mailbox() if isinstance(sender, senders.GmailSender) and ready else None,
                    "redirect_to": config.env("REDIRECT_TO"), "sent_today": guardrails.real_sends_today(c),
                    "daily_cap": config.env_int("DAILY_SEND_CAP", 10), "counts": counts, "pending_drafts": pending,
                    "unclear_replies": unresolved, "sender_name": config.env("SENDER_NAME")}

    @app.get("/api/rubric")
    def rubric_api():
        return {"rows": rubric.rubric_table(), "tiers": {"Qualify": rubric.QUALIFY, "Review": rubric.REVIEW},
                "ladder": rubric.ladder_table()}

    # ---- companies --------------------------------------------------------------------------------
    @app.get("/api/companies")
    def companies():
        with conn() as c:
            rows = db.rows(c.execute(
                "SELECT c.id, c.name, c.website, c.status, c.score, c.tier, c.confidence, c.rank, c.icp_fit, c.flags,"
                " c.drop_reason, c.reasons_json, c.funding_stage, c.funding_amount, c.source, c.updated_at,"
                " k.name AS contact_name, k.title AS contact_title, k.email AS contact_email, k.email_status"
                " FROM company c LEFT JOIN contact k ON k.company_id=c.id AND k.is_primary=1"
                " ORDER BY c.rank IS NULL, c.rank, c.score DESC, c.id DESC"))
            for r in rows:
                r["reasons"] = json.loads(r.pop("reasons_json") or "[]")
            return rows

    @app.get("/api/companies/{cid}")
    def company(cid: int):
        with conn() as c:
            co = db.get_company(c, cid)
            if not co:
                raise HTTPException(404)
            co["breakdown"] = json.loads(co.pop("breakdown_json") or "{}")
            co["reasons"] = json.loads(co.pop("reasons_json") or "[]")
            co["evidence"] = db.evidence_for(c, cid)
            co["contacts"] = db.rows(c.execute("SELECT * FROM contact WHERE company_id=? ORDER BY is_primary DESC, tier",
                                               (cid,)))
            co["pages"] = db.rows(c.execute("SELECT url, kind, status, chars, note FROM page WHERE company_id=? "
                                            "ORDER BY id", (cid,)))
            co["drafts"] = db.rows(c.execute("SELECT id, kind, status, subject, created_at FROM draft WHERE company_id=?"
                                             " ORDER BY id DESC", (cid,)))
            co["sends"] = db.rows(c.execute("SELECT id, kind, provider, real, outcome, sent_at, delivered_to FROM send"
                                            " WHERE company_id=? ORDER BY id DESC", (cid,)))
            return co

    @app.get("/api/companies/{cid}/timeline")
    def company_timeline(cid: int):
        with conn() as c:
            if not db.get_company(c, cid):
                raise HTTPException(404)
            return timeline.build(c, cid)

    @app.post("/api/companies/paste")
    def paste(payload: dict = Body(...)):
        hosts, rejected = ingest.parse_paste(payload.get("text", ""))
        added, known = [], []
        with conn() as c:
            for h in hosts:
                cid, created = db.add_company(c, h, h.split(".")[0].title(), "paste")
                (added if created else known).append(h)
        if added and payload.get("research", True) and not pipeline.is_running():
            bg(pipeline.research_pasted, path)
        return {"added": added, "known": known, "rejected": rejected}

    @app.get("/api/unresolved")
    def unresolved():
        with conn() as c:
            return pipeline.unresolved_items(c)

    @app.post("/api/unresolved/{item_id}/website")
    def unresolved_website(item_id: int, payload: dict = Body(...)):
        with conn() as c:
            try:
                cid, created = pipeline.set_website_by_hand(c, item_id, payload.get("website", ""))
            except ValueError as e:
                raise HTTPException(400, str(e))
        if created and payload.get("research", True) and not pipeline.is_running():
            bg(pipeline.research_pasted, path)
        return {"company_id": cid, "created": created}

    @app.post("/api/unresolved/{item_id}/dismiss")
    def unresolved_dismiss(item_id: int):
        with conn() as c:
            try:
                pipeline.dismiss_unresolved(c, item_id)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/companies/{cid}/promote")
    def promote(cid: int):
        """S2 p5: a 40–69 lead goes to contact discovery only after the Growth Lead passes it."""
        with conn() as c:
            co = db.get_company(c, cid)
            if not co or co["status"] not in ("qualified", "flagged") or co["disqualifier"]:
                raise HTTPException(400, "Only a reviewable lead can be passed to outreach")
            flags = [f for f in db.company_flags(co) if f != "needs_review"]
            db.update_company(c, cid, icp_fit=1, flags=",".join(flags))
            db.audit(c, "lead_promoted", "human", cid, score=co["score"])
            return {"ok": True}

    @app.post("/api/companies/{cid}/draft")
    def make_draft(cid: int, payload: dict = Body(default={})):
        with conn() as c:
            co = db.get_company(c, cid)
            if not co:
                raise HTTPException(404)
            if not contacts.primary_contact(c, cid):
                if not contacts.enabled():
                    raise HTTPException(400, "No contact yet, and the Hunter key is missing")
                contacts.find_contact(c, co, research.load_evidence(c, cid), log=lambda m: None)
                c.commit()
            try:
                did = drafter.create_draft(c, cid, payload.get("kind", "outreach"), actor="human")
            except ValueError as e:
                raise HTTPException(400, str(e))
            return {"draft_id": did}

    @app.post("/api/runs")
    def run_now():
        with conn() as c:
            if db.dataset(c) == "dummy":
                raise HTTPException(400, "dummy dataset: live runs are refused")
        if pipeline.is_running():
            raise HTTPException(409, "a run is already going")
        bg(pipeline.run_daily, "manual", path)
        return {"started": True}

    @app.post("/api/scan")
    def scan_now():
        """The live page's refresh button: search for companies in a copy, so replies are never held up."""
        with conn() as c:
            if db.dataset(c) == "dummy":
                raise HTTPException(400, "These are practice companies: a live search is refused")
        if not scan.start(path):
            raise HTTPException(409, "A search is already running")
        return {"started": True}

    @app.get("/api/runs")
    def runs():
        with conn() as c:
            return db.rows(c.execute("SELECT id, trigger, status, started_at, finished_at, stats_json FROM run "
                                     "ORDER BY id DESC LIMIT 30"))

    @app.get("/api/runs/{rid}")
    def run_detail(rid: int):
        with conn() as c:
            r = db.one(c.execute("SELECT * FROM run WHERE id=?", (rid,)))
            if not r:
                raise HTTPException(404)
            return r

    # ---- drafts -----------------------------------------------------------------------------------
    def draft_view(c, did):
        d = review.get(c, did)
        co = db.get_company(c, d["company_id"])
        k = db.one(c.execute("SELECT * FROM contact WHERE id=?", (d["contact_id"],)))
        sender = senders.get_sender(c)
        gate = guardrails.check_send(c, d, sender)
        d["claims"] = json.loads(d.pop("claims_json") or "[]")
        d["examples"] = json.loads(d.pop("examples_json") or "[]")
        d["rules"] = db.rows(c.execute(f"SELECT id, rule FROM style_rule WHERE id IN "
                                       f"({','.join(str(int(x)) for x in json.loads(d.pop('rules_json') or '[]')) or '0'})"))
        for ex in d["examples"]:
            n = c.execute("SELECT name FROM company WHERE id=?", (ex["company_id"],)).fetchone()
            ex["company"] = n["name"] if n else "?"
        d["messages"] = [r["body"] for r in c.execute(
            "SELECT body FROM (SELECT id, body FROM reply WHERE company_id=? AND id<=? AND classification NOT IN "
            "('bounce','out_of_office') ORDER BY id DESC LIMIT 3) ORDER BY id", (d["company_id"], d["reply_id"]))
        ] if d["kind"] == "answer" else []
        d["hash"] = review.text_hash(d["subject"], d["body"])
        d["company"] = {"id": co["id"], "name": co["name"], "website": co["website"], "score": co["score"],
                        "tier": co["tier"], "status": co["status"], "summary": co["summary"], "angle": co["angle"],
                        "reasons": json.loads(co["reasons_json"] or "[]"), "funding_stage": co["funding_stage"]}
        d["contact"] = k
        d["gate"] = gate
        d["provider"] = {"name": sender.name, "real": sender.real}
        ai = f"Subject: {d['ai_subject']}\n\n{d['ai_body']}"
        now = f"Subject: {d['subject']}\n\n{d['body']}"
        d["disagreement_now"] = disagreement.deck_score(ai, now)[0]
        d["versions"] = db.rows(c.execute("SELECT id, status, reject_note, review_tags, created_at FROM draft "
                                          "WHERE company_id=? AND kind=? ORDER BY id DESC", (d["company_id"], d["kind"])))
        return d

    @app.get("/api/drafts")
    def drafts(status: str = "open"):
        with conn() as c:
            where = "d.status IN ('pending','edited','approved')" if status == "open" else "1=1"
            return db.rows(c.execute(
                f"SELECT d.id, d.kind, d.status, d.subject, d.held_reason, d.created_at, c.id AS company_id, c.name,"
                f" c.score, c.tier, c.rank, k.name AS contact_name, k.title AS contact_title FROM draft d"
                f" JOIN company c ON c.id=d.company_id JOIN contact k ON k.id=d.contact_id WHERE {where}"
                f" ORDER BY d.status='approved' DESC, c.rank IS NULL, c.rank, c.score DESC, d.id LIMIT 200"))

    @app.get("/api/drafts/{did}")
    def draft(did: int):
        with conn() as c:
            try:
                return draft_view(c, did)
            except ValueError:
                raise HTTPException(404)

    def _act(fn):
        try:
            return fn()
        except review.StaleDraft as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/drafts/{did}/save")
    def save(did: int, p: dict = Body(...)):
        with conn() as c:
            _act(lambda: review.save_edit(c, did, p["subject"], p["body"], p.get("hash"), why=p.get("why"), html=p.get("html")))
            return draft_view(c, did)

    @app.post("/api/drafts/{did}/approve")
    def approve(did: int, p: dict = Body(...)):
        with conn() as c:
            _act(lambda: review.approve(c, did, p["subject"], p["body"], p.get("hash"), why=p.get("why"), html=p.get("html")))
            return draft_view(c, did)

    @app.post("/api/drafts/{did}/reject")
    def reject(did: int, p: dict = Body(...)):
        with conn() as c:
            new_id = _act(lambda: review.reject(c, did, p.get("note", ""), p.get("tags", []), p.get("subject"),
                                                p.get("body"), p.get("hash")))
            return {"rejected": did, "replacement": new_id}

    @app.post("/api/drafts/{did}/send")
    def send(did: int, p: dict = Body(default={})):
        with conn() as c:
            res = sending.send_draft(c, did, override_facts=bool(p.get("override_facts")))
            if not res["ok"]:
                raise HTTPException(400, "; ".join(res["blocks"]))
            return res

    # ---- replies ----------------------------------------------------------------------------------
    @app.get("/api/replies")
    def list_replies():
        with conn() as c:
            return db.rows(c.execute(
                "SELECT r.*, c.name, (SELECT summary FROM booking_change b WHERE b.reply_id=r.id) AS change_summary, "
                "(SELECT d.id FROM draft d WHERE d.reply_id=r.id AND d.status IN ('pending','edited','approved') "
                "ORDER BY d.id DESC LIMIT 1) AS answer_id, "
                "(SELECT d.held_reason LIKE 'Your approved facts do not cover: %' FROM draft d WHERE d.reply_id=r.id "
                "AND d.status='sent' ORDER BY d.id DESC LIMIT 1) AS owed "
                "FROM reply r JOIN company c ON c.id=r.company_id ORDER BY r.id DESC LIMIT 200"))

    @app.post("/api/replies")
    def add_reply(p: dict = Body(...)):
        with conn() as c:
            rid = replies.record_reply(c, int(p["company_id"]), p.get("body", ""))
            return db.one(c.execute("SELECT * FROM reply WHERE id=?", (rid,)))

    @app.post("/api/replies/{rid}/resolve")
    def resolve_reply(rid: int, p: dict = Body(...)):
        with conn() as c:
            _act(lambda: replies.resolve(c, rid, p["label"]))
            return {"ok": True}

    @app.post("/api/replies/{rid}/answer")
    def answer_reply(rid: int):
        with conn() as c:
            r = db.one(c.execute("SELECT * FROM reply WHERE id=?", (rid,)))
            if not r:
                raise HTTPException(404)
            return {"draft_id": _act(lambda: answers.draft(c, r["company_id"], actor="human"))}

    @app.post("/api/replies/check")
    def check_replies():
        with conn() as c:
            if attempts.paused(c):
                raise HTTPException(409, "Everything is paused. Press Resume first")
            try:
                n = replies.poll_gmail(c)
            except senders.SendError as e:
                raise HTTPException(400, str(e))
            if replies.poll_state["error"]:
                c.commit()               # keep what was read before the failure
                raise HTTPException(400, f"Gmail could not be checked: {replies.poll_state['error']}")
            return {"new": n}

    @app.post("/api/followups/run")
    def followups():
        with conn() as c:
            d, cold = replies.due_followups(c, log=lambda m: None)
            from .booking import agent as booking
            return {"drafted": d, "cold": cold, "silent": booking.check_silence(c, log=lambda m: None)}

    # ---- learning ----------------------------------------------------------------------------------
    @app.get("/api/learning")
    def learning():
        with conn() as c:
            mem = db.rows(c.execute("SELECT m.id, m.send_id, m.score, m.severity, m.reasons_json, m.tags, m.created_at,"
                                    " m.words_added, m.words_removed, c.name FROM email_memory m JOIN company c"
                                    " ON c.id=m.company_id ORDER BY m.id"))
            for m in mem:
                m["reasons"] = json.loads(m.pop("reasons_json") or "[]")
            scores = [m["score"] for m in mem]
            sends = c.execute("SELECT COUNT(*) n, SUM(outcome='replied') r FROM send").fetchone()
            from .learning import embed as _embed
            chart = [o["score"] for o in db.rows(c.execute("SELECT score FROM review_outcome ORDER BY id"))]
            outcomes = db.rows(c.execute("SELECT o.*, c.name FROM review_outcome o JOIN company c ON c.id=o.company_id"
                                         " ORDER BY o.id DESC LIMIT 50"))
            return {"simulated": db.get_setting(c, "simulated_history"), "memory": mem, "trend": disagreement.trend(chart), "chart": chart, "weekly": disagreement.weekly(c),
                    "outcomes": outcomes, "fixed_rules": [{"rule": r, "how": h} for r, h in rules.FIXED_RULES],
                    "customers": db.rows(c.execute("SELECT * FROM suppression WHERE kind='customer' ORDER BY value")),
                    "embedder": _embed.model_name(),
                    "rules": db.rows(c.execute("SELECT * FROM style_rule ORDER BY status='proposed' DESC, id DESC")),
                    "suppression": db.rows(c.execute("SELECT * FROM suppression ORDER BY id DESC")),
                    "sends": sends["n"], "replied": sends["r"] or 0,
                    "audit": db.rows(c.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 60"))}

    # ---- DP7: how do we know it works? -----------------------------------------------------------------
    @app.get("/api/results")
    def results():
        with conn() as c:
            q = lambda sql: c.execute(sql).fetchone()[0] or 0          # noqa: E731
            found = q("SELECT COUNT(*) FROM company")
            fit = q("SELECT COUNT(*) FROM company WHERE icp_fit=1 OR status IN ('contacted','replied','cold')")
            emailed = q("SELECT COUNT(DISTINCT company_id) FROM send WHERE kind='outreach'")
            replied = q("SELECT COUNT(DISTINCT company_id) FROM reply WHERE classification NOT IN ('bounce','out_of_office')")
            interested = q("SELECT COUNT(DISTINCT company_id) FROM reply WHERE classification='interested'")
            booked = q("SELECT COUNT(*) FROM crm_record WHERE stage='meeting_booked'")
            cost = 0.0
            for r in c.execute("SELECT stats_json FROM run"):
                cost += (json.loads(r[0] or "{}").get("cost") or {}).get("total_usd", 0) or 0
            rate = lambda a, b: round(100 * a / b) if b else None   # noqa: E731
            return {"funnel": [{"step": "Companies found", "n": found}, {"step": "Fit the profile", "n": fit},
                               {"step": "Emailed", "n": emailed}, {"step": "Replied", "n": replied},
                               {"step": "Said yes to a call", "n": interested}, {"step": "Meeting booked", "n": booked}],
                    "reply_rate": rate(replied, emailed), "meeting_rate": rate(booked, emailed),
                    "cost_usd": round(cost, 3), "cost_per_meeting": round(cost / booked, 3) if booked else None}

    # ---- meetings (Sequence 2) -----------------------------------------------------------------------
    @app.get("/api/meetings")
    def meetings():
        from .booking import agent as booking, calendar as bcal, tools as btools
        with conn() as c:
            items = db.rows(c.execute("SELECT b.*, c.name, c.website FROM booking b JOIN company c ON c.id=b.company_id"
                                      " ORDER BY b.updated_at DESC"))
            for r in items:
                st = json.loads(r.pop("state_json"))
                r["state"] = btools.public(st)
                r["confirmed_time"] = st.get("confirmed_time")
                r["events"] = db.rows(c.execute("SELECT step, tool, args_json, result_json, state_json, at FROM "
                                                "booking_event WHERE booking_id=? ORDER BY id", (r["id"],)))
                r["changes"] = db.rows(c.execute("SELECT kind, decision, summary, at FROM booking_change WHERE "
                                                 "booking_id=? ORDER BY id DESC", (r["id"],)))
                r["messages"] = db.rows(c.execute("SELECT subject, body, provider, real, delivered_to, at FROM "
                                                  "booking_message WHERE booking_id=? ORDER BY id", (r["id"],)))
            calendar = bcal.get_calendar()
            ready, why = calendar.ready()
            a, z, minutes, max_days = bcal.window()
            return {"bookings": items, "crm": db.rows(c.execute(
                        "SELECT r.*, c.name, z.status AS zoho, z.error AS zoho_error FROM crm_record r JOIN company c ON "
                        "c.id=r.company_id LEFT JOIN crm_sync z ON z.company_id=r.company_id ORDER BY r.updated_at DESC")),
                    "zoho": dict(zip(("ready", "why"), zoho.ready(c)), enabled=zoho.enabled(), practice=config.DEMO),
                    "retry_table": btools.retry_table(), "tools": [t["function"] for t in btools.TOOLS],
                    "calendar": {"provider": calendar.name, "ready": ready, "why": why, "tz": str(bcal.local_tz()),
                                 "hours": f"{a}:00–{z}:00", "minutes": minutes, "max_days": max_days},
                    "framework": booking.framework(), "enabled": booking.enabled()}

    @app.post("/api/zoho/sync")
    def zoho_sync(p: dict = Body(default={})):
        with conn() as c:
            res = zoho.sync(c, by_hand=True, only=int(p["company_id"]) if p.get("company_id") else None)
        if res["error"]:
            raise HTTPException(400, f"Zoho: {res['error']}")
        return res

    @app.post("/api/rules/{rid}")
    def decide_rule(rid: int, p: dict = Body(...)):
        with conn() as c:
            rules.decide(c, rid, bool(p.get("approve")))
            return {"ok": True}

    @app.post("/api/customers")
    def add_customers(p: dict = Body(...)):
        """Existing customers: a fixed exclusion list (S3 p39). Listed companies still in play are dropped."""
        hosts, rejected = ingest.parse_paste(p.get("text", ""))
        added, dropped = [], []
        from .resolve import registrable
        with conn() as c:
            for h in hosts:
                dom = registrable(h)
                c.execute("INSERT INTO suppression(value, kind, reason) VALUES (?, 'customer', 'existing customer')"
                          " ON CONFLICT(value) DO UPDATE SET kind='customer', reason='existing customer'", (dom,))
                added.append(dom)
                for co in db.rows(c.execute("SELECT * FROM company WHERE status IN ('new','qualified','flagged')")):
                    if registrable(co["website"]) == dom and co["status"] != "new":
                        db.set_company_status(c, co["id"], "dropped", drop_reason="Existing Sprinto customer (on your customer list)")
                        db.update_company(c, co["id"], icp_fit=0, rank=None, disqualifier="Existing Sprinto customer")
                        dropped.append(co["name"] or co["website"])
            db.audit(c, "customers_added", "human", count=len(added))
        return {"added": added, "dropped": dropped, "rejected": rejected}

    @app.post("/api/customers/remove")
    def remove_customer(p: dict = Body(...)):
        with conn() as c:
            c.execute("DELETE FROM suppression WHERE kind='customer' AND value=?", (p.get("value", ""),))
            db.audit(c, "customer_removed", "human", value=p.get("value", ""))
        return {"ok": True}

    @app.post("/api/suppression")
    def add_suppression(p: dict = Body(...)):
        v = (p.get("value") or "").strip().lower()
        if not v or ("@" not in v and "." not in v):
            raise HTTPException(400, "give an email address or a domain")
        with conn() as c:
            c.execute("INSERT OR IGNORE INTO suppression(value, kind, reason) VALUES (?, 'manual', ?)",
                      (v, p.get("reason") or "added by hand"))
            db.audit(c, "suppressed", "human", value=v)
            return {"ok": True}

    @app.get("/api/export/companies.csv")
    def export_csv():
        with conn() as c:
            rows = db.rows(c.execute("SELECT id, name, website, status, score, tier, rank, flags, drop_reason,"
                                     " funding_stage FROM company ORDER BY score DESC"))
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()) if rows else ["id"])
        w.writeheader()
        w.writerows(rows)
        return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": "attachment; filename=companies.csv"})

    return app
