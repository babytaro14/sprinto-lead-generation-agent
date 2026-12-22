"""Numbers for /evidence (S5 p24: proof beats claims). Read only: the last graded report and this database."""
import json
import statistics

from . import config, db, rubric
from .outreach import second


def report():
    try:
        return json.loads((config.reports_dir() / "test-report.json").read_text())
    except (OSError, ValueError):
        return None


def scoring(conn):
    out = {"labelled": 0, "agree": 0, "differs": []}
    for r in conn.execute("SELECT name, website, score, disqualifier, human_fit FROM company WHERE human_fit IS NOT NULL ORDER BY id"):
        engine = "yes" if not r["disqualifier"] and r["score"] >= rubric.QUALIFY else "no"
        out["labelled"] += 1
        out["agree"] += engine == r["human_fit"]
        if engine != r["human_fit"]:
            out["differs"].append({"name": r["name"] or r["website"], "person": r["human_fit"], "engine": engine, "score": r["score"],
                                   "why": r["disqualifier"] or ""})
    return out


REASONS = (("Already", "Already certified"), ("Company size", "Too big or too small"), ("Not Series", "Wrong funding stage"),
           ("Not B2B", "Not business software"), ("Compliance-automation", "Sells what Sprinto sells"), ("Wrong website", "Wrong website matched"),
           ("Score", "Too little evidence of need"))
SOURCES = {"google_news": "Google News", "tavily_news": "News search", "job_ad": "Compliance and security job ads",
           "yc_directory": "Startup directory (Y Combinator)", "paste": "Added by hand", "manual": "Added by hand"}


def ruled_out(conn):
    """The engine's own reasons, grouped, so "SOC 2" and "SOC 2, ISO 27001" are one line."""
    out = {}
    for (why,) in conn.execute("SELECT COALESCE(disqualifier, drop_reason) FROM company WHERE status='dropped'"):
        label = next((b for a, b in REASONS if (why or "").startswith(a)), "Another reason")
        if (why or "").startswith(("Already a Sprinto", "Existing Sprinto")):
            label = "Already a Sprinto customer"
        out[label] = out.get(label, 0) + 1
    early = conn.execute("SELECT COUNT(*) FROM feed_item WHERE source='yc_directory' AND skip_reason LIKE 'already %'").fetchone()[0]
    return {"why": [{"why": k, "n": n} for k, n in sorted(out.items(), key=lambda x: -x[1])], "early": early}


def by_source(conn):
    out = {}
    for r in conn.execute("SELECT source, status, icp_fit FROM company"):
        s = (r["source"] or "").removesuffix("_roundup")
        row = out.setdefault(SOURCES.get(s, "News feeds"), {"checked": 0, "dropped": 0, "fit": 0})
        row["checked"] += 1
        row["dropped"] += r["status"] == "dropped"
        row["fit"] += bool(r["icp_fit"])
    return [{"source": k, **v} for k, v in sorted(out.items(), key=lambda x: (-x[1]["fit"], -x[1]["checked"]))]


def state(conn):
    rep = report()
    if rep:
        rep = {k: rep.get(k) for k in ("at", "verdict", "totals", "cases", "seconds", "model")}
        plain = [c for c in rep["cases"] or [] if c["area"] != "ICP tree"]
        tree = [c for c in rep["cases"] or [] if c["area"] == "ICP tree"]
        rep["cases"] = plain + [c for c in tree if c["ok"] is not True]
        rep["tree"] = {"cases": len(tree), "passed": sum(c["ok"] is True for c in tree)}
    runs = [json.loads(r[0] or "{}") for r in conn.execute("SELECT stats_json FROM run WHERE status='done'")]
    costs = [c for c in ((r.get("cost") or {}).get("total_usd") for r in runs) if c]
    q = lambda sql: conn.execute(sql).fetchone()[0] or 0                    # noqa: E731
    took = [r[0] for r in conn.execute("SELECT answered_s FROM reply WHERE answered_s IS NOT NULL")]
    reads = [json.loads(r[0])["score"] for r in conn.execute("SELECT second_json FROM reply WHERE second_json IS NOT NULL")]
    talk = float(db.get_setting(conn, "conversation_cost_usd") or 0)
    meetings = q("SELECT COUNT(*) FROM booking WHERE json_extract(state_json,'$.event_id') IS NOT NULL")
    rate = float(config.env("USD_INR") or 0) or None
    return {"report": rep, "scoring": scoring(conn), "dataset": db.dataset(conn), "inr": rate,
            "funnel": {"checked": q("SELECT COUNT(*) FROM company"), "dropped": q("SELECT COUNT(*) FROM company WHERE status='dropped'"),
                       "fit": q("SELECT COUNT(*) FROM company WHERE icp_fit=1"),
                       **ruled_out(conn), "sources": by_source(conn)},
            "cost": {"runs": len(costs), "run_usd": round(statistics.mean(costs), 4) if costs else None,
                     "conversations_usd": round(talk, 4), "meetings": meetings,
                     "meeting_usd": round(talk / meetings, 4) if meetings and talk else None},
            "live": {"answered": len(took), "median_s": round(statistics.median(took), 1) if took else None,
                     "slowest_s": round(max(took), 1) if took else None, "second": len(reads),
                     "disagreement": round(statistics.mean(reads), 2) if reads else None, "second_model": second.model(),
                     "model": config.env("LLM_MODEL"),
                     "unapproved_first": q("SELECT COUNT(*) FROM send s JOIN draft d ON d.id=s.draft_id WHERE s.kind='outreach' AND "
                                           "d.approved_at IS NULL"),
                     "first": q("SELECT COUNT(*) FROM send WHERE kind='outreach'")}}
