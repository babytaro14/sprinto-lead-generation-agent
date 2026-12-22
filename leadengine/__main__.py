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
  rehearse --check                       does the real model read replies correctly? No email, no calendar
"""
import argparse
import os

from . import config, db


def main():
    ap = argparse.ArgumentParser(prog="leadengine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--no-schedule", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int, default=None)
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
    a = ap.parse_args()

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
        rid = pipeline.run_daily("cli", research_limit=a.limit)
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
