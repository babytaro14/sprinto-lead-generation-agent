"""Copies the built-in CRM table to Zoho CRM. One way, off by default (ZOHO_SYNC=on; all = the rehearsal's too), and never part of booking a call:
the local table stays the record, and a Zoho failure is only shown on the Meetings page and tried again later.

Nobody can be emailed from what is written here:
- the Lead's address is a tagged version of REDIRECT_TO (you+le-acme@...), never the prospect's own;
- Meetings get no participants, so there is nobody for Zoho to invite;
- "trigger": [] tells Zoho not to run your workflow rules for these records.

API facts: https://www.zoho.com/crm/developer/docs/api/v8/ (upsert, insert, update records; access and refresh tokens)."""
import getpass
import hashlib
import json
import os
import re
import threading
import time
from datetime import timedelta

from . import config, db, fetch
from .booking import calendar as cal

SCOPES = "ZohoCRM.modules.leads.CREATE,ZohoCRM.modules.leads.UPDATE,ZohoCRM.modules.events.CREATE,ZohoCRM.modules.events.UPDATE"
DATA_CENTRES = ("in", "com", "eu", "com.au", "jp")
MAX_TRIES = 5
LEAD_STATUS = {"meeting_booked": "Contacted", "escalated": "Contacted", "declined": "Lost Lead", "no_response": "Attempted to Contact"}


class Later(Exception):
    """Timeout, rate limit or a Zoho fault: worth another try. It may still have been received."""


class Stop(Exception):
    """Sign-in or permission problem: the same for every record, so the whole sync stops."""


class Rejected(Exception):
    def __init__(self, msg, field=""):
        super().__init__(msg)
        self.field = field


def enabled():
    return config.DEMO or config.env("ZOHO_SYNC", "off") in ("on", "all")


def token_file():
    return config.SECRETS_DIR / "zoho.json"


def ready(conn):
    if not enabled():
        return False, "switched off (ZOHO_SYNC=off)"
    if not config.DEMO and db.dataset(conn) != "real" and config.env("ZOHO_SYNC") != "all":
        return False, "fictional companies are not copied (ZOHO_SYNC=all allows it)"
    if not config.DEMO and not token_file().exists():
        return False, "not connected (run: python -m leadengine zoho-auth)"
    if "@" not in config.env("REDIRECT_TO") and not config.DEMO:
        return False, "REDIRECT_TO is not set"
    return True, ""


def _accounts():
    dc = config.env("ZOHO_DC", "in")
    if dc not in DATA_CENTRES:
        raise Stop(f"ZOHO_DC must be one of {', '.join(DATA_CENTRES)}")
    return f"https://accounts.zoho.{dc}/oauth/v2/token"


def _api_domain(url):
    """The access token is only ever sent to Zoho's own API hosts, whatever the answer says."""
    if not re.fullmatch(r"https://(?:www|sandbox|developer)\.zohoapis\.(?:" + "|".join(map(re.escape, DATA_CENTRES)) + ")", url or ""):
        raise Stop("Zoho named an API address that is not one of its own")
    return url


def _ask_token(data):
    """Zoho's docs name the errors but not the HTTP code they come with, so the body decides."""
    try:
        with fetch.client(timeout=20) as http:
            r = http.post(_accounts(), data=data)
        d = r.json()
    except ValueError:
        raise Later(f"Zoho sign-in answered HTTP {r.status_code}")
    except Stop:
        raise
    except Exception as e:
        raise Later(f"network: {type(e).__name__}")
    if r.status_code == 429 or r.status_code >= 500:
        raise Later(f"Zoho sign-in answered HTTP {r.status_code}")
    if not isinstance(d, dict) or not d.get("access_token"):
        why = re.sub(r"[^\w .-]", "", str((d or {}).get("error") if isinstance(d, dict) else ""))[:60]
        raise Stop(f"Zoho refused the sign-in ({why or f'HTTP {r.status_code}'})")
    return d


_token, _lock = {}, threading.Lock()


def _access(fresh=False):
    with _lock:
        if not fresh and _token.get("until", 0) > time.time():
            return _token["access"], _token["domain"]
        if config.DEMO:                  # the sandbox never opens the real key file
            keep = {"client_id": "demo", "client_secret": "demo", "refresh_token": "demo"}
        elif token_file().exists():
            keep = json.loads(token_file().read_text())
        else:
            raise Stop("not connected")
        d = _ask_token({"grant_type": "refresh_token", **{k: keep[k] for k in ("client_id", "client_secret", "refresh_token")}})
        _token.update(access=d["access_token"], domain=_api_domain(d.get("api_domain") or keep.get("api_domain")),
                      until=time.time() + min(int(d.get("expires_in") or 3600), 3600) - 120)
        return _token["access"], _token["domain"]


def _call(method, path, record, **extra):
    for fresh in (False, True):
        access, domain = _access(fresh)
        try:
            with fetch.client(timeout=20) as http:
                r = http.request(method, f"{domain}/crm/v8/{path}", headers={"Authorization": f"Zoho-oauthtoken {access}"},
                                 json={"data": [record], "trigger": [], **extra})
        except Exception as e:
            raise Later(f"network: {type(e).__name__}")
        if r.status_code != 401 or "SCOPE" in r.text:
            break
    if r.status_code == 429 or r.status_code >= 500:
        raise Later(f"Zoho answered HTTP {r.status_code}")
    try:
        d = r.json()
    except ValueError:
        d = {}
    row = (d.get("data") or [d])[0] if isinstance(d, dict) else {}
    if r.status_code in (401, 403):
        raise Stop(f"Zoho refused access ({row.get('code') or r.status_code}): run zoho-auth again with the four scopes")
    if row.get("status") == "success" and (row.get("details") or {}).get("id"):
        return str(row["details"]["id"])
    det = row.get("details") if isinstance(row.get("details"), dict) else {}
    raise Rejected(f"Zoho did not accept it: {row.get('code') or r.status_code} {row.get('message') or ''} {det.get('api_name') or ''}".strip()[:200],
                   "id" if r.status_code == 404 else str(det.get("api_name") or ""))


# ---- what is written ---------------------------------------------------------------------------------------

def own_address(website):
    """you@gmail.com -> you+le-acme-com@gmail.com: unique per company, and any mail to it still lands with you."""
    local, _, domain = (config.env("REDIRECT_TO") or "you@demo.example").partition("@")
    return f"{local}+le-{re.sub(r'[^a-z0-9]+', '-', website.lower()).strip('-')}@{domain}"


def records(conn, rec):
    """(lead, meeting or None) as Zoho should show them now."""
    co = db.get_company(conn, rec["company_id"])
    name = (rec["contact_name"] or "").split()
    b = db.one(conn.execute("SELECT state_json FROM booking WHERE company_id=?", (co["id"],)))
    minutes = (json.loads(b["state_json"]) if b else {}).get("event_minutes") or cal.window()[2]
    company = co["name"] or co["website"]
    lead = {"Company": company[:200], "Last_Name": (name[-1] if name else company)[:80], "First_Name": " ".join(name[:-1])[:40],
            "Email": own_address(co["website"]), "Website": f"https://{co['website']}/", "Email_Opt_Out": True,
            "Lead_Status": LEAD_STATUS[rec["stage"]],
            "Description": f"[Demo] Written by the lead engine. {rec['stage'].replace('_', ' ').capitalize()}. {rec['notes'] or ''}\n"
                           "The email address above is your own test inbox, not the prospect's."}
    meeting = None
    if rec["stage"] == "meeting_booked" and rec["meeting_at"]:
        start = cal.parse_time(rec["meeting_at"])
        meeting = {"Event_Title": f"[Demo] Sprinto intro: {company}"[:200], "Start_DateTime": start.isoformat(),
                   "End_DateTime": (start + timedelta(minutes=minutes)).isoformat(),
                   "Description": f"First call with {rec['contact_name'] or 'the prospect'} at {company}."}
    return lead, meeting


def fingerprint(lead, meeting):
    return hashlib.sha256(json.dumps([lead, meeting], sort_keys=True).encode()).hexdigest()[:24]


def _save(conn, cid, **kw):
    conn.execute("INSERT OR IGNORE INTO crm_sync(company_id) VALUES (?)", (cid,))
    if kw:
        conn.execute(f"UPDATE crm_sync SET {', '.join(f'{k}=?' for k in kw)}, updated_at=? WHERE company_id=?", (*kw.values(), db.now(), cid))
    conn.commit()                        # never hold the database while Zoho is answering


def _lead(conn, cid, link, lead):
    if link["lead_id"]:
        try:                             # only what changes: anything else you edited in Zoho stays yours
            return _call("PUT", f"Leads/{link['lead_id']}", {"id": link["lead_id"], "Lead_Status": lead["Lead_Status"],
                                                             "Description": lead["Description"]})
        except Rejected as e:
            if e.field != "id":
                raise                    # deleted in Zoho: make it again below
    # Safe to repeat: the address is unique per company, so a second try updates the same Lead.
    lead_id = _call("POST", "Leads/upsert", lead, duplicate_check_fields=["Email"])
    _save(conn, cid, lead_id=lead_id)
    return lead_id


def _meeting(conn, cid, link, lead_id, meeting):
    if link["event_id"]:
        change = meeting or {"Event_Title": f"Cancelled: {link['event_title'] or 'call'}"[:200]}
        try:
            _call("PUT", f"Events/{link['event_id']}", {"id": link["event_id"], **change})
            return
        except Rejected as e:
            if e.field != "id":
                raise
            _save(conn, cid, event_id=None)
    if not meeting:
        return
    try:
        event_id = _new_meeting({**meeting, "What_Id": {"id": lead_id}, "$se_module": "Leads"})
    except Later as e:                   # it may exist already, and a Meeting has no key to look for: you decide
        raise Unclear(f"{e}. The meeting may be in Zoho already: look there first")
    _save(conn, cid, event_id=event_id, event_title=meeting["Event_Title"])


def _new_meeting(rec):
    """Two things Zoho's docs leave open, settled by its answer. A refused record was not created, so trying again is safe.
    Leads are not listed among the records a Meeting can belong to: if refused, the title still names the company.
    Some accounts require a venue: the field is filled in under the name Zoho gives for it."""
    for _ in range(3):
        try:
            return _call("POST", "Events", rec)
        except Rejected as e:
            if e.field in ("What_Id", "$se_module", "se_module", "id") and "What_Id" in rec:
                rec = {k: v for k, v in rec.items() if k not in ("What_Id", "$se_module")}
            elif "venue" in e.field.lower() and e.field not in rec:
                rec = {**rec, e.field: "Online"}
            else:
                raise
    raise Rejected("Zoho did not accept the meeting")


class Unclear(Exception):
    pass


_running = threading.Lock()


def sync(conn, by_hand=False, only=None):
    """Copy what changed. by_hand: also what gave up earlier. only: one company you asked for, even after an unclear answer."""
    ok, why = ready(conn)
    if not ok:
        return {"synced": 0, "failed": 0, "error": why}
    if not _running.acquire(blocking=False):
        return {"synced": 0, "failed": 0, "error": "a sync is already running"}
    done = failed = 0
    try:
        for rec in db.rows(conn.execute("SELECT * FROM crm_record ORDER BY id")):
            cid = rec["company_id"]
            if only and cid != only:
                continue
            lead, meeting = records(conn, rec)
            mark = fingerprint(lead, meeting)
            _save(conn, cid)
            link = db.one(conn.execute("SELECT * FROM crm_sync WHERE company_id=?", (cid,)))
            if link["done"] == mark and link["status"] == "synced":
                continue
            if link["status"] == "unclear" and only != cid:
                continue
            tries = link["tries"] if link["tried"] == mark else 0
            if tries >= MAX_TRIES and not (by_hand or only):
                continue
            try:
                _meeting(conn, cid, link, _lead(conn, cid, link, lead), meeting)
                _save(conn, cid, status="synced", done=mark, tried=mark, tries=0, error=None, synced_at=db.now())
                db.audit(conn, "zoho_synced", "system", cid, stage=rec["stage"])
                done += 1
            except Stop as e:
                _save(conn, cid, status="failed", error=str(e))      # not this record's fault: no try is counted
                return {"synced": done, "failed": failed + 1, "error": str(e)}
            except (Later, Rejected, Unclear) as e:
                _save(conn, cid, status="unclear" if isinstance(e, Unclear) else "failed", error=str(e), tried=mark, tries=tries + 1)
                failed += 1
            conn.commit()
        return {"synced": done, "failed": failed, "error": None}
    finally:
        _running.release()


# ---- connecting ----------------------------------------------------------------------------------------------

def zoho_auth():
    """Self Client: you make a one-time code in Zoho's API console and paste it here. Nothing typed is shown or logged."""
    print("In Zoho's API console, open your Self Client, choose Generate Code and enter this scope:\n\n  " + SCOPES
          + "\n\nThe code works once and only for the minutes you choose, so have this window ready first.\n")
    cid = getpass.getpass("Client ID (hidden): ").strip()
    secret = getpass.getpass("Client secret (hidden): ").strip()
    code = getpass.getpass("Code (hidden): ").strip()
    if not (cid and secret and code):
        raise SystemExit("All three are needed. Nothing was saved.")
    try:
        d = _ask_token({"grant_type": "authorization_code", "client_id": cid, "client_secret": secret, "code": code})
        domain = _api_domain(d.get("api_domain"))
    except (Stop, Later) as e:
        raise SystemExit(f"{e}. Nothing was saved. Codes expire quickly and work once: make a new one and try again.")
    if not d.get("refresh_token"):
        raise SystemExit("Zoho returned no refresh token. Nothing was saved. Make a new code and try again.")
    config.SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(config.SECRETS_DIR, 0o700)
    tmp = token_file().with_suffix(".new")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump({"client_id": cid, "client_secret": secret, "refresh_token": d["refresh_token"], "api_domain": domain}, f)
    os.replace(tmp, token_file())
    _token.clear()
    print("Connected to Zoho CRM. Nothing has been copied yet: set ZOHO_SYNC=on in outreach.env and restart the dashboard.")
