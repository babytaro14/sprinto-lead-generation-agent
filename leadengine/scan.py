"""The refresh button on the live page: look for companies now.

It works in a copy of the database, so a long search never blocks the reply agent, never reads Gmail and never sends. What
it found is added to the real database at the end, in one short step. Same news, rules, research and scoring as a full run."""
import json
import os
import random
import sqlite3
import tempfile
import threading
import time

from . import config, contacts, db, ingest, llm, pipeline, research, rubric, search

state = {"running": False, "step": "", "done": None, "error": None, "lines": []}
FIRST, RESEARCH, SECONDS = 7, 5, 150      # stories to look up, companies to research, and when to stop starting new ones

# Each search also looks a year back in a few of these, a different few every time, so a second click is not the same search.
FIELDS = ("healthcare AI", "hospital workflow", "lending", "wealth management", "banking infrastructure", "contract management", "AI agents enterprise",
          "customer data", "identity", "HR tech", "employee benefits", "insurtech", "legal AI", "tax", "revenue cycle", "pharma", "clinical documentation",
          "field service", "energy management", "real estate", "travel management", "developer tools", "data infrastructure", "voice AI", "document processing",
          "procurement AI", "audit", "treasury", "life sciences", "dental", "senior care", "mortgage")


def further(path, fields):
    from concurrent.futures import ThreadPoolExecutor
    asked = [f"raises {stage} {field} software startup" for field in fields for stage in ("Series A", "Series B")]
    with ThreadPoolExecutor(6) as pool:      # its own connection for each: the searches are the slow part
        def one(q):
            with db.connect(path) as own:
                return search.serper(own, q, num=10, ttl=search.NEWS_TTL, kind="news", tbs="qdr:y") or []
        found = [r for rows in pool.map(one, asked) for r in rows]
    return [{"title": r["title"], "link": r["link"], "key": r["link"], "summary": r["snippet"][:300], "published": None, "source": "google_news"}
            for r in found if ingest.FUNDING_FILTER.search(r["title"]) and not ingest.ROUNDUP_TITLE.search(r["title"])]


def say(text):
    """For visitors too: company names and results, never a person's address."""
    state["step"] = text
    state["lines"] = (state["lines"] + [text])[-12:]


def _rows(c, sql, *a):
    return db.rows(c.execute(sql, a))


def _insert(dst, table, row):
    have = {r[1] for r in dst.execute(f"PRAGMA table_info({table})")}
    row = {k: v for k, v in row.items() if k in have and k != "id"}
    return dst.execute(f"INSERT INTO {table}({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values())).lastrowid


def _outreach(src, dst, old, new):
    """The contact people and the waiting first email of one company, unless it already has them."""
    people = {}
    if not dst.execute("SELECT 1 FROM contact WHERE company_id=?", (new,)).fetchone():
        for k in _rows(src, "SELECT * FROM contact WHERE company_id=?", old):
            people[k["id"]] = _insert(dst, "contact", k | {"company_id": new})
    if not dst.execute("SELECT 1 FROM draft WHERE company_id=?", (new,)).fetchone():
        for d in _rows(src, "SELECT * FROM draft WHERE company_id=? AND kind='outreach' AND status IN ('pending','edited') ORDER BY id DESC LIMIT 1", old):
            if d["contact_id"] in people:
                _insert(dst, "draft", d | {"company_id": new, "contact_id": people[d["contact_id"]], "status": "pending", "replaces_id": None, "reply_id": None})


def merge(src_path, dst, passed=False):
    """Add companies the real database does not have. passed: also those a person has since passed. Returns the new names."""
    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    added = []
    try:
        known = {r["website"]: dict(r) for r in dst.execute("SELECT id, website, icp_fit, status FROM company")}
        for c in _rows(src, "SELECT * FROM company WHERE status<>'new' ORDER BY id"):
            old, here = c["id"], known.get(c["website"])
            if here:
                if passed and c["icp_fit"] and not here["icp_fit"] and here["status"] in ("qualified", "flagged"):
                    dst.execute("UPDATE company SET icp_fit=1, human_fit=?, flags=? WHERE id=?", (c["human_fit"], c["flags"], here["id"]))
                    _outreach(src, dst, old, here["id"])
                    added.append(c["name"])
                continue
            proof = _rows(src, "SELECT * FROM evidence WHERE company_id=? ORDER BY id", old)
            if not proof:
                continue
            new = _insert(dst, "company", c | {"status": "new", "run_id": None})
            for e in proof:
                _insert(dst, "evidence", e | {"company_id": new})
            dst.execute("UPDATE company SET status=? WHERE id=?", ("flagged" if c["status"] in ("contacted", "replied") else c["status"], new))
            for key in ("evidence", "stage_quote"):
                for s in _rows(src, "SELECT value FROM settings WHERE key=?", f"{key}:{old}"):
                    db.set_setting(dst, f"{key}:{new}", json.loads(s["value"]))
            _outreach(src, dst, old, new)
            added.append(c["name"])
        dst.commit()
    except BaseException:
        dst.rollback()
        raise
    finally:
        src.close()
    return added


def _result(r):
    if r["disqualifier"] or r["status"] == "dropped":
        why = str(r["disqualifier"] or r["drop_reason"] or "score too low").split(" (")[0]
        return f"{r['name']}: ruled out, {why[:1].lower() + why[1:90]}"
    return f"{r['name']}: {r['score']} points, {'fits' if r['icp_fit'] else 'needs your review' if r['score'] >= rubric.REVIEW else 'too low'}"


def search_now(path=None, first=FIRST, count=RESEARCH, seconds=SECONDS, wide=False, fields=6):
    path, quiet, began = path or config.db_path(), lambda m: None, time.monotonic()
    folder = tempfile.mkdtemp(prefix="scan")
    copy = os.path.join(folder, "copy.db")
    try:
        a, b = sqlite3.connect(path, timeout=30), sqlite3.connect(copy)
        a.backup(b)
        a.close()
        b.close()
        with db.connect(copy) as c:
            search.reset_run()
            contacts.reset_run()
            llm.reset_usage()
            stats = {}
            say("Reading funding news from the feeds and searches")
            items = pipeline.collect_news(c, quiet, stats, wide)
            c.commit()
            say(f"{len(items)} recent stories. Looking further back in a few more fields")
            items += further(copy, random.sample(FIELDS, min(fields, len(FIELDS))))
            items = list({i["key"]: i for i in items}.values())
            say(f"{len(items)} funding stories found. Checking stage and type")
            known = {pipeline.norm_name(r[0]) for r in c.execute("SELECT name FROM company WHERE name IS NOT NULL")}
            found = [x for x in pipeline.stage1(c, items, quiet, stats) if pipeline.norm_name(x["company"]) not in known][:first]
            c.commit()
            say(f"{len(found)} new Series A to C software companies. Finding their websites" if found else "No new company in the news")
            pipeline.add_candidates(c, found, None, quiet, stats)
            todo = _rows(c, "SELECT id, name FROM company WHERE status='new' ORDER BY id DESC LIMIT ?", count)
            for i, r in enumerate(todo, 1):
                if time.monotonic() - began > seconds:
                    break
                say(f"Researching {r['name']} ({i} of {len(todo)})")
                try:
                    research.research(c, r["id"], quiet)
                    c.commit()
                    say(_result(db.get_company(c, r["id"])))
                except Exception as e:
                    c.rollback()
                    say(f"{r['name']}: could not be researched ({type(e).__name__})")
            if any(db.get_company(c, r["id"])["icp_fit"] for r in todo):
                say("Finding the right contact and writing a first email for you to review")
                pipeline.rank_and_contact(c, quiet, stats, None)
            c.commit()
        with db.connect(path) as real:
            names = merge(copy, real)
            fits = [r["name"] for r in _rows(real, "SELECT name FROM company WHERE icp_fit=1") if r["name"] in names]
            db.audit(real, "scan", "human", None, checked=len(names), fit=fits)
        return {"stories": len(items), "checked": len(names), "fit": fits}
    finally:
        for f in os.listdir(folder):
            os.remove(os.path.join(folder, f))
        os.rmdir(folder)


def start(path=None):
    """False when a search is already going."""
    if not pipeline._lock.acquire(blocking=False):
        return False
    state.update(running=True, step="Starting", done=None, error=None, lines=[])

    def work():
        try:
            state["done"] = search_now(path)
        except Exception as e:
            print(f"scan failed: {type(e).__name__}: {e}", flush=True)
            state["error"] = f"The search stopped ({type(e).__name__}). Nothing was changed."
        finally:
            state["running"] = False
            pipeline._lock.release()
    threading.Thread(target=work, daemon=True, name="scan").start()
    return True
