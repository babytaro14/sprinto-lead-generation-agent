"""One row per attempt to send an email, written BEFORE the provider is called.

If a send ends without a clear answer (a timeout, a server error, the app stopping halfway), the email may or may
not have gone out. It is never resent blindly: the attempt stays open until Gmail's Sent mail says which it was.
Each email carries its attempt key in a header, so it can be recognised there."""
import sqlite3
import time
import uuid
from datetime import datetime, timezone

from .. import config, db
from . import senders

CHECK_WAITS = (0, 3, 6)      # seconds before each look in Sent mail, right after an unclear send
SETTLE_AFTER_S = 120         # only after this long does "not in Sent mail" mean "it was not sent"


PAUSED = "everything is paused: press Resume on the live page first"


def paused(conn):
    return db.get_setting(conn, "paused") == "yes"


def deliver(conn, sender, msg, *, company_id, subject, body, intended_to, delivered_to, thread_id=None,
            draft_id=None, booking_id=None):
    """Send once. Returns the provider's result; raises SendError (not sent) or SendUnknown (cannot tell)."""
    if paused(conn):                     # the one place every email passes through
        raise senders.SendError(PAUSED)
    key = uuid.uuid4().hex
    msg[senders.ATTEMPT_HEADER] = key
    try:
        aid = conn.execute("INSERT INTO send_attempt(key, draft_id, booking_id, company_id, provider, real, thread_id,"
                           " intended_to, delivered_to, subject, body) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (key, draft_id, booking_id, company_id, sender.name, 1 if sender.real else 0, thread_id,
                            intended_to, delivered_to, subject, body)).lastrowid
    except sqlite3.IntegrityError:       # a second click while the first send is still running
        raise senders.SendError("this email is already being sent")
    conn.commit()                        # on disk before anything leaves
    try:
        res = sender.send(msg, thread_id=thread_id)
    except senders.SendUnknown as e:
        _close(conn, aid, "unknown", error=e)
        res = _look(sender, key, conn.execute("SELECT created_at FROM send_attempt WHERE id=?", (aid,)).fetchone()[0])
        if not res:
            raise
    except senders.SendError as e:
        _close(conn, aid, "failed", error=e)
        raise
    _close(conn, aid, "sent", res)
    return res


def _close(conn, aid, status, res=None, error=None):
    res = res or {}
    conn.execute("UPDATE send_attempt SET status=?, message_id=?, thread_id=COALESCE(?, thread_id), error=? WHERE id=?",
                 (status, res.get("message_id"), res.get("thread_id"), str(error)[:300] if error else None, aid))
    conn.commit()


def _look(sender, key, since):
    for wait in CHECK_WAITS:
        if wait and not config.DEMO:
            time.sleep(wait)
        try:
            found = sender.find_sent(key, since)
        except senders.SendError:
            continue
        if found:
            return found
    return None


def open_for_draft(conn, draft_id):
    """The attempt that may have (or has) delivered this draft, if any."""
    return db.one(conn.execute("SELECT * FROM send_attempt WHERE draft_id=? AND status<>'failed'", (draft_id,)))


def settle(conn, sender, a):
    """Did this attempt go out? ('sent', result) | ('not_sent', None) | ('wait', why)."""
    if a["status"] == "sent":
        return "sent", {"message_id": a["message_id"], "thread_id": a["thread_id"]}
    if not a["real"]:                    # a dry run delivers nothing
        _close(conn, a["id"], "failed", error="dry run interrupted")
        return "not_sent", None
    age = (datetime.now(timezone.utc) - db.parse_ts(a["created_at"])).total_seconds()
    if a["status"] == "sending" and age < SETTLE_AFTER_S:
        return "wait", "This email is being sent right now"
    if not sender.real or not sender.ready()[0]:
        return "wait", "This email may already have gone out. Connect Gmail so its Sent mail can be checked"
    try:
        found = sender.find_sent(a["key"], a["created_at"])
    except senders.SendError as e:
        return "wait", f"This email may already have gone out, and Gmail could not be checked ({e}). Try again later"
    if found:
        _close(conn, a["id"], "sent", found)
        return "sent", found
    if age < SETTLE_AFTER_S:
        return "wait", "This email may already have gone out. It is not in Gmail's Sent mail yet; try again in 2 minutes"
    _close(conn, a["id"], "failed", error="not in Gmail's Sent mail: it was not sent")
    return "not_sent", None
