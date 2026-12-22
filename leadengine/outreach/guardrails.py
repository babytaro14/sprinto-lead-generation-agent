"""check_send(): the one gate used by the preview and by every send. Runs against the INTENDED prospect,
even though delivery is always redirected to REDIRECT_TO (decision D4)."""
import re
from datetime import datetime, timedelta, timezone

from .. import config, db
from ..resolve import registrable

PLACEHOLDER = re.compile(r"^<.*>$|^$")


def email_status(contact):
    s = (contact.get("email_status") or "").lower()
    src = (contact.get("email_source") or "").lower()
    if s == "valid":
        return "verified"
    if s.startswith("unverified") or "pattern" in src:
        return "pattern_guess"
    if s in ("invalid", "disposable"):
        return "invalid"
    return "unknown"


def suppressed(conn, email):
    email = (email or "").lower()
    domain = email.split("@")[-1]
    return conn.execute("SELECT kind, reason FROM suppression WHERE value=? OR value=?", (email, domain)).fetchone()


def real_sends_today(conn):
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return conn.execute("SELECT COUNT(*) FROM send WHERE real=1 AND substr(sent_at,1,10)=?", (day,)).fetchone()[0]


def check_send(conn, draft, sender=None, override_facts=False):
    """Returns {ok, blocks, warnings, recipient, delivered_to}."""
    blocks, warns = [], []
    contact = db.one(conn.execute("SELECT * FROM contact WHERE id=?", (draft["contact_id"],)))
    company = db.get_company(conn, draft["company_id"])
    to = (contact or {}).get("email")
    if not to:
        blocks.append("No email address for the contact")
    else:
        sup = suppressed(conn, to)
        if sup:
            blocks.append(f"Address is on the do-not-email list ({sup['kind']})")
        st = email_status(contact)
        if st == "invalid":
            blocks.append("Email verification says the address is invalid")
        elif st == "pattern_guess":
            blocks.append("Address is an unverified pattern guess")
        elif st == "unknown":
            warns.append(f"Address not verified ({contact.get('email_status') or 'unknown'})")
        if registrable(to.split("@")[-1]) != registrable(company["website"]):
            warns.append("Email domain differs from the company website")
    if company["status"] == "dropped" and draft["kind"] == "outreach":
        blocks.append(f"The company was dropped: {company['drop_reason'] or 'no longer a fit'}")
    if company and conn.execute("SELECT 1 FROM suppression WHERE kind='customer' AND value=?",
                                (registrable(company["website"]),)).fetchone():
        blocks.append("Existing Sprinto customer: never cold-email a customer (fixed rule)")
    if draft["status"] != "approved":
        blocks.append("Draft is not approved (approve this exact text first)")
    if draft["held_reason"] and not override_facts:
        blocks.append("Draft is held: " + draft["held_reason"][:200])
    if not draft["subject"].strip() or len(draft["body"].split()) < (5 if draft["kind"] == "answer" else 15):
        blocks.append("Subject or body is empty or too short")
    newer = conn.execute("SELECT 1 FROM draft WHERE company_id=? AND kind=? AND id>? AND status<>'rejected'",
                         (draft["company_id"], draft["kind"], draft["id"])).fetchone()
    if newer:
        blocks.append("A newer version of this draft exists")
    if draft["kind"] == "outreach":
        cd = config.env_int("COMPANY_COOLDOWN_DAYS", 30)
        since = (datetime.now(timezone.utc) - timedelta(days=cd)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if conn.execute("SELECT 1 FROM send WHERE company_id=? AND kind='outreach' AND sent_at>=?",
                        (draft["company_id"], since)).fetchone():
            blocks.append(f"Company already emailed within {cd} days")
    elif draft["kind"] == "answer":
        if conn.execute("SELECT 1 FROM reply WHERE company_id=? AND id>? AND classification<>'out_of_office'",
                        (draft["company_id"], draft["reply_id"] or 0)).fetchone():
            blocks.append("They have written again since this was drafted: reject it to get an answer to both")
    elif draft["kind"] in ("follow_up_1", "follow_up_2"):       # follow-ups stop on any reply, opt-out or bounce
        if conn.execute("SELECT 1 FROM reply WHERE company_id=? AND classification<>'out_of_office'", (draft["company_id"],)).fetchone():
            blocks.append("The prospect has replied: follow-ups stop")
    redirect = config.env("REDIRECT_TO")
    if sender is not None and getattr(sender, "real", False):
        if real_sends_today(conn) >= config.env_int("DAILY_SEND_CAP", 10):
            blocks.append("Daily send cap reached")
        if not redirect or "@" not in redirect:
            blocks.append("REDIRECT_TO is not set: this build only delivers to your own inbox")
        if PLACEHOLDER.match(config.env("SENDER_NAME")):
            blocks.append("SENDER_NAME is still a placeholder")
        ready, why = sender.ready()
        if not ready:
            blocks.append(f"Provider not ready: {why}")
    return {"ok": not blocks, "blocks": blocks, "warnings": warns, "recipient": to,
            "delivered_to": redirect or "(dry run: nothing is delivered)"}
