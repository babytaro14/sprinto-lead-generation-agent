"""Weekdays at SCHEDULE_HOUR:SCHEDULE_MINUTE in TIMEZONE (default 08:00 Asia/Kolkata). Sleeps in steps of <= 60 s.
A second thread checks Gmail for replies every REPLY_CHECK_MINUTES (default 5, 0 = off),
and every minute around a booked call."""
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import config, db, pipeline


def tz():
    return ZoneInfo(config.env("TIMEZONE", "Asia/Kolkata"))


def next_run(now=None):
    now = now or datetime.now(tz())
    h, m = config.env_int("SCHEDULE_HOUR", 8), config.env_int("SCHEDULE_MINUTE", 0)
    cand = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if cand <= now:
        cand += timedelta(days=1)
    while cand.weekday() >= 5:
        cand += timedelta(days=1)
    return cand


def loop(stop=None):
    stop = stop or threading.Event()
    target = next_run()
    while not stop.is_set():
        now = datetime.now(tz())
        if now >= target:
            pipeline.run_daily("schedule")
            time.sleep(61)
            target = next_run()
        stop.wait(min(60, max(1, (target - now).total_seconds())))


def reply_minutes():
    return max(0, config.env_int("REPLY_CHECK_MINUTES", 5))


_near = {"call": False}


def check_replies(path=None):
    """One background check. Returns False when Gmail could not be read, so the next one waits longer."""
    from .outreach import attempts, auto, replies, second
    try:
        with db.connect(path) as conn:
            if attempts.paused(conn):    # replies stay in Gmail, unread by the agent, until Resume
                return True
            replies.poll_gmail(conn, log=lambda m: None)
            from .booking import agent
            _near["call"] = agent.call_is_near(conn)
    except Exception as e:               # a failed check never stops the loop
        replies.poll_state["error"] = f"check failed: {type(e).__name__}"
    if auto.enabled():
        second.in_background(path)       # after the answers are out, so it never slows one down
    copy_to_zoho(path)
    return not replies.poll_state["error"]


def copy_to_zoho(path=None):
    """After the replies, so a change they caused goes too. A Zoho problem never counts as a failed reply check."""
    from . import zoho
    if not zoho.enabled():
        return
    try:
        with db.connect(path) as conn:
            zoho.sync(conn)
    except Exception as e:
        print(f"Zoho sync: {type(e).__name__}")


def reply_wait(fails):
    """Seconds to the next check: the normal gap, doubled after each failure in a row, up to an hour."""
    from .outreach import auto
    if auto.enabled():                   # Demo Day: someone is waiting for the answer
        fast = max(2, config.env_int("REPLY_CHECK_SECONDS", 4))
        return min(60, fast * 2 ** min(fails, 5))
    gap = reply_minutes() * 60
    if gap and not fails and _near["call"]:
        return 60
    return min(gap * 2 ** min(fails, 10), max(3600, gap)) if gap else 60


def reply_loop(stop, path=None, first=15):
    from .outreach import auto
    wait, fails = 3 if auto.enabled() else first, 0
    while not stop.wait(wait):
        if reply_minutes() or auto.enabled():
            fails = 0 if check_replies(path) else fails + 1
        wait = reply_wait(fails)


def start_thread(path=None, runs=True):
    """runs=False: only the reply checks, never a news run (the rehearsal)."""
    stop = threading.Event()
    threading.Thread(target=reply_loop, args=(stop, path), daemon=True, name="replies").start()
    if not runs:
        return stop
    t = threading.Thread(target=loop, args=(stop,), daemon=True, name="scheduler")
    t.start()
    return stop
