"""CLI: python -m leadengine <command>

  serve [--port 8000] [--no-schedule]   dashboard (+ weekday scheduler) on 127.0.0.1
  run [--limit N]                        one full run now
  demo [--no-serve]                      offline sandbox: fake news, sites, Hunter, search and LLM
  demo --history                         the same, plus five weeks of made-up reviews for the Learning page
  rescore                                re-research listed companies under the current rubric
  gmail-auth                             connect your Gmail (OAuth, PKCE)
  zoho-auth                              connect your Zoho CRM (Self Client code, typed in hidden)
  zoho-sync                              copy the CRM table to Zoho now
  check-replies                          poll Gmail for replies and bounces
  rehearse [--port 8003]                 fictional leads in their own database, real Gmail and Calendar, only to REDIRECT_TO
  rehearse --redraft                     the same, with new first emails for leads not emailed yet
  demo-day [--port 8000]                 replies are answered automatically (Session 5). First emails still need you
  demo-day --practice [--port 8003]      the same with the rehearsal's fictional companies
  host                                   the public link (Railway): reads PORT, OPERATOR_PIN and PRACTICE from its settings
  host-settings                          copy your keys and Gmail sign-in to Railway, without showing them
  pack                                   collect what the public link needs in one folder (no keys), ready to upload
  evaluate [--offline]                   the graded test report (Session 5), saved in reports/. Sends nothing
  rehearse --check                       does the real model read replies correctly? No email, no calendar
"""
import argparse
import os

from . import config, db


def demo_day_settings(practice):
    """Only for this process: automatic answers on, everything that could leak or stall the demo off.
    The real demo writes to the fixed Demo Day inbox, whatever outreach.env says. Practice uses your own second inbox."""
    if not practice:
        os.environ["REDIRECT_TO"] = config.DEMO_INBOX
    to = config.env("REDIRECT_TO")
    if "@" not in to or to.lower().endswith(".example"):
        raise SystemExit("REDIRECT_TO is not set in outreach.env: automatic replies need one fixed inbox.")
    os.environ.update(AUTO_REPLY="on", ZOHO_SYNC="off", FOLLOW_UPS="off", ALERT_DRAFTS="0",
                      DAILY_SEND_CAP=str(max(60, config.env_int("DAILY_SEND_CAP", 10))))
    return to


def demo_day(practice, port, host="127.0.0.1"):
    to = demo_day_settings(practice)
    path = None
    if practice:
        from . import rehearsal
        path = rehearsal.prepare()
    import uvicorn
    from .web import create_app
    print(f"Every email goes only to {to}. Replies are answered AUTOMATICALLY; first emails wait for you.")
    print(f"Live page: http://localhost:{port}/live  (Ctrl+C stops everything)")
    uvicorn.run(create_app(path, news_runs=False), host=host, port=port, log_level="warning" if host == "0.0.0.0" else "info")


def main():
    ap = argparse.ArgumentParser(prog="leadengine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--no-schedule", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int, default=None)
    r.add_argument("--further", action="store_true")      # the past year, and job ads that mention a first certification
    d = sub.add_parser("demo")
    d.add_argument("--no-serve", action="store_true")
    d.add_argument("--port", type=int, default=8001)
    d.add_argument("--history", action="store_true")
    sub.add_parser("rescore")
    sub.add_parser("gmail-auth")
    sub.add_parser("zoho-auth")
    sub.add_parser("zoho-sync")
    sub.add_parser("check-replies")
    h = sub.add_parser("rehearse")
    h.add_argument("--port", type=int, default=8003)
    h.add_argument("--check", action="store_true")
    h.add_argument("--redraft", action="store_true")
    sub.add_parser("host")
    sub.add_parser("host-settings")
    pk = sub.add_parser("pack")
    pk.add_argument("--to", default=None)
    e = sub.add_parser("evaluate")
    e.add_argument("--offline", action="store_true")
    dd = sub.add_parser("demo-day")
    dd.add_argument("--practice", action="store_true")
    dd.add_argument("--port", type=int, default=None)
    a = ap.parse_args()

    if a.cmd == "evaluate":
        from . import graded
        raise SystemExit(1 if graded.run(offline=a.offline).totals()["Critical"]["failed"] else 0)
    if a.cmd == "host":
        from . import hosting
        demo_day(hosting.prepare(), int(config.env("PORT") or 8080), host="0.0.0.0")
        return
    if a.cmd == "host-settings":
        from . import hosting
        hosting.push_settings()
        return
    if a.cmd == "pack":
        from . import hosting
        hosting.pack(a.to)
        return
    if a.cmd == "demo-day":
        demo_day(a.practice, a.port or (8003 if a.practice else 8000))
        return

    if a.cmd == "rehearse":
        from . import rehearsal
        if a.check:
            raise SystemExit(0 if rehearsal.check() else 1)
        path = rehearsal.prepare(redraft=a.redraft)
        import uvicorn
        from .web import create_app
        print(f"Rehearsal dashboard: http://localhost:{a.port}  (Ctrl+C stops everything)")
        uvicorn.run(create_app(path, news_runs=False), host="127.0.0.1", port=a.port)
        return

    if a.cmd == "demo":
        from .sandbox import demo
        path = demo.setup()
        if a.history:
            from .sandbox import history
            history.build(path)
        demo.run_story(path, pause=1.1)
        if not a.no_serve:
            import uvicorn
            from .web import create_app
            uvicorn.run(create_app(path, with_scheduler=False), host="127.0.0.1", port=a.port)
        return
    if a.cmd == "serve":
        import uvicorn
        from .web import create_app
        uvicorn.run(create_app(with_scheduler=not a.no_schedule), host="127.0.0.1", port=a.port)
    elif a.cmd == "run":
        from . import pipeline
        rid = pipeline.run_further(limit=a.limit or 25) if a.further else pipeline.run_daily("cli", research_limit=a.limit)
        print("run id:", rid)
    elif a.cmd == "rescore":
        from . import pipeline
        res = pipeline.rescore_all()
        for ch in (res or (None, []))[1]:
            print(f"{ch['name'][:28]:28} {ch['before']:>3} -> {ch['after']:>3}  {ch['was']:>9} -> {ch['now']:9} {ch['why']}")
    elif a.cmd == "gmail-auth":
        from .outreach.senders import gmail_auth
        gmail_auth()
    elif a.cmd == "zoho-auth":
        from . import zoho
        zoho.zoho_auth()
    elif a.cmd == "zoho-sync":
        from . import zoho
        with db.connect() as conn:
            res = zoho.sync(conn, by_hand=True)
        print(f"Zoho: {res['synced']} copied, {res['failed']} not copied" + (f". {res['error']}" if res["error"] else ""))
    elif a.cmd == "check-replies":
        from .outreach import replies
        with db.connect() as conn:
            print("new replies:", replies.poll_gmail(conn))


if __name__ == "__main__":
    main()
