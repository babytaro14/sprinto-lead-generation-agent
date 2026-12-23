"""The four tools of Sequence 2 (S4 p43), each with the four-part description (S4 p13): what it does, when to use
it, when not to use it, what it returns. The model only sees these descriptions; the code checks every argument.

Retry table (S4 p40–p41), written once before the build and looked up, never improvised:
  two questions -> would trying again help (transient/permanent)? does anything downstream need it?"""
import uuid
from datetime import timedelta

from .. import config, db
from . import calendar as cal
from .calendar import Permanent, Transient, Unconfirmed

TOOLS = [
    {"type": "function", "function": {
        "name": "check_calendar",
        "description": (
            "Checks whether specific dates and times are free on the Growth Lead's calendar, and finds the next free "
            "slots. Use when the prospect has said yes to a call and no times have been proposed yet (pass no times), "
            "or when the prospect proposes, rejects or counters times (pass the times they named). Do not use to list "
            "upcoming meetings, and do not use for dates more than 30 days out: those are not bookable yet. "
            "Returns: free / busy / no-calendar-access for each time passed, plus up to three free slots."),
        "parameters": {"type": "object", "properties": {
            "times": {"type": "array", "items": {"type": "string"},
                      "description": "ISO 8601 start times the prospect named, with timezone offset. Empty if none."}},
            "required": ["times"]}}},
    {"type": "function", "function": {
        "name": "propose_time",
        "description": (
            "Emails the prospect two or three meeting times. Use only after check_calendar has returned free slots in "
            "this round, and only with times from those free slots. Do not use to confirm a booking, to answer a "
            "question, or to write anything other than the times. Returns: sent, with the times proposed."),
        "parameters": {"type": "object", "properties": {
            "times": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 3,
                      "description": "ISO start times copied exactly from the free slots."}},
            "required": ["times"]}}},
    {"type": "function", "function": {
        "name": "book_meeting",
        "description": (
            "Creates the calendar event for a time the prospect has confirmed. Use only when the prospect's reply "
            "accepts one of the times already proposed. Do not use for a time that was never proposed, for a "
            "tentative 'maybe', or when they suggest a different time (that is a counter-proposal: use "
            "check_calendar). Returns: booked with the event id, or the reason it could not book."),
        "parameters": {"type": "object", "properties": {
            "start": {"type": "string", "description": "ISO start time, copied exactly from the times proposed."}},
            "required": ["start"]}}},
    {"type": "function", "function": {
        "name": "update_crm",
        "description": (
            "Writes the outcome of this conversation to the CRM. Use once the meeting is booked, or when the prospect "
            "clearly declines the call itself. Do not use while times are still being agreed: 'none of those times work' "
            "is not a decline, it is a counter-proposal. Do not use to store notes mid-conversation. "
            "Returns: logged."),
        "parameters": {"type": "object", "properties": {
            "outcome": {"type": "string", "enum": ["meeting_booked", "declined"]}},
            "required": ["outcome"]}}},
]
NAMES = [t["function"]["name"] for t in TOOLS]

# (failure kind, downstream demand) -> action. Downstream: none | human (a person can supply it) | no_substitute.
GRID = {("transient", "none"): "retry_then_skip", ("transient", "human"): "retry_then_escalate",
        ("transient", "no_substitute"): "retry_until_cap_then_abort",
        ("permanent", "none"): "skip", ("permanent", "human"): "escalate", ("permanent", "no_substitute"): "abort"}
DOWNSTREAM = {"propose_time": "none",          # S4 p41: send_email on timeout -> retry, then skip
              "check_calendar": "human",       # propose_time depends on it; retry max 3, then escalate
              "update_crm": "human",           # a person can log it by hand -> escalate
              "book_meeting": "no_substitute"}  # an invite that bounces -> abort
RETRY_CAP = 3


def retry_action(tool, exc):
    if isinstance(exc, Unconfirmed):
        return "escalate"
    kind = "transient" if isinstance(exc, Transient) else "permanent"
    return GRID[(kind, DOWNSTREAM[tool])]


def retry_table():
    rows = []
    for t in NAMES:
        rows.append({"tool": t, "downstream": DOWNSTREAM[t], "transient": GRID[("transient", DOWNSTREAM[t])],
                     "permanent": GRID[("permanent", DOWNSTREAM[t])]})
    return rows


# ---- executors: they read and write the state; every argument is checked here, not trusted ----------------

class Refused(Exception):
    """The model asked for something the rules do not allow. Not a tool failure: nothing ran."""


def _length(state):
    return timedelta(minutes=state.get("event_minutes") or cal.window()[2])


def _own(state):
    """The slot our own booked event fills, when this conversation is about moving it."""
    if not state.get("event_id") or not state.get("confirmed_time"):
        return None
    start = cal.parse_time(state["confirmed_time"])
    return start, start + _length(state)


def check_calendar(conn, b, state, args):
    calendar = cal.get_calendar()
    ok, why = calendar.ready()
    if not ok:
        raise Permanent(f"no-calendar-access: {why}")
    if state["meeting_status"] == "pending_confirmation":      # a counter-proposal: back to the calendar
        state["rejected_times"] = sorted(set(state["rejected_times"]) | set(state["times_proposed"]))
        state["reply_round"] += 1
        state["calendar_checked"] = False
        state["meeting_status"] = "unscheduled"
        state["free_slots"] = []
        checkpoint(conn, b, state, "counter_proposal", None, {}, {"rejected": state["rejected_times"]})
        if state["reply_round"] > config.env_int("BOOKING_MAX_ROUNDS", 3):
            raise Refused(f"{state['reply_round']} rounds of counter-proposals: a person should take this over")
    state.pop("lead", None)
    state.pop("book_now", None)
    results, asked, taken = {}, [], []
    for s in (args.get("times") or [])[:5]:
        try:
            t = cal.parse_time(s)
        except ValueError:
            continue
        okb, reason = cal.bookable(t, same_day=bool(state.get("event_id")), asked=True)
        if not okb:
            results[t.isoformat()] = f"not bookable ({reason})"
            taken.append(t)
            continue
        if t.isoformat() in state["rejected_times"]:
            results[t.isoformat()] = "already rejected"
            continue
        busy = cal.busy_except(calendar, t, t + _length(state), _own(state))
        results[t.isoformat()] = "busy" if busy else "free"
        (taken if busy else asked).append(t if busy else t.isoformat())
    free = asked or cal.next_free(calendar, set(state["rejected_times"]), near=taken[0] if taken else None)
    if len(asked) > 1:
        state["lead"] = "Thanks, these work on my side. Which one suits you best?"
    elif taken and not asked:
        clash = results[taken[0].isoformat()] == "busy"
        state["lead"] = (f"Thanks. {'I am already booked on' if clash else 'I am not available on'} {cal.fmt(taken[0].isoformat())}. "
                         "Would one of these work instead?")
    state["free_slots"] = free[:3]
    state["calendar_checked"] = True
    return {"results": results, "free_slots": state["free_slots"]}


def propose_time(conn, b, state, args):
    if not state["calendar_checked"]:
        raise Refused("check_calendar has not run in this round")
    times = [cal.parse_time(t).isoformat() for t in (args.get("times") or [])][:3]
    if not times or any(t not in state["free_slots"] for t in times):
        raise Refused("propose_time may only use the free slots check_calendar returned")
    from . import mail
    mail.send_times(conn, b, state, times)          # raises Transient / Permanent
    state.pop("lead", None)
    state["times_proposed"] = times
    state["meeting_status"] = "pending_confirmation"
    return {"sent": True, "times": times}


def book_meeting(conn, b, state, args):
    named = state.get("book_now")                    # set by code: the one exact time they asked for, checked as free
    if state["meeting_status"] != "pending_confirmation" and not named:
        raise Refused("nothing is waiting for confirmation")
    try:
        start = cal.parse_time(args.get("start", ""))
    except ValueError:
        raise Refused("start is not a time")
    if start.isoformat() not in ([named] if named else state["times_proposed"]):
        raise Refused("book_meeting may only book a time that was proposed and confirmed")

    def refuse(why):
        if state.pop("book_now", None):              # look at the calendar again, then offer times as usual
            state["calendar_checked"], state["free_slots"] = False, []
        raise Refused(why)
    moving = state.get("event_id")                              # a booked call: move that event, never add a second
    okb, reason = cal.bookable(start, same_day=bool(moving or state.get("same_day")), minutes=state.get("event_minutes"), asked=True)
    if not okb:
        refuse(f"time is not bookable: {reason}")
    redirect = config.env("REDIRECT_TO")
    if not redirect or "@" not in redirect:
        if not config.DEMO:
            raise Permanent("REDIRECT_TO is not set: invites only go to your own inbox in this build")
        redirect = "you@demo.local"
    calendar = cal.get_calendar()
    end = start + _length(state)
    if cal.busy_except(calendar, start, end, _own(state)):                           # re-check right before booking
        refuse("that slot is no longer free")
    if moving:
        calendar.move(moving, start, end)
        state.pop("book_now", None)
        state.pop("answer_first", None)
        state.update(meeting_status="confirmed", confirmed_time=start.isoformat(), new_time=None, moved=True)
        return {"booked": True, "moved": True, "event_id": moving, "start": start.isoformat(), "invited": redirect}
    company = db.get_company(conn, b["company_id"])
    contact = db.one(conn.execute("SELECT * FROM contact WHERE id=?", (b["contact_id"],))) or {}
    name = company["name"] or company["website"]
    summary = f"[Demo] Sprinto intro: {name}"
    desc = (f"Booked by the lead engine. Meant for {contact.get('name') or 'the prospect'} "
            f"<{contact.get('email', '?')}>; this build invites only {redirect}.")
    if config.env("AUTO_REPLY", "off") == "on":      # Demo Day: the inbox plays the prospect, as in the emails
        summary = f"Sprinto intro: {name}"
        desc = f"An intro call between {contact.get('name') or name} and {config.env('SENDER_NAME', 'Sprinto')}."
    state["next_event_id"] = state.get("next_event_id") or uuid.uuid4().hex      # kept across retries
    event_id = calendar.insert(start, end, summary, desc, redirect, event_id=state["next_event_id"])
    state.pop("book_now", None)
    state.pop("answer_first", None)                             # it goes into the confirmation
    state["next_event_id"] = None                               # the attendee is never chosen by the model
    state["meeting_status"] = "confirmed"
    state["confirmed_time"] = start.isoformat()
    state["event_id"] = event_id
    return {"booked": True, "event_id": event_id, "start": start.isoformat(), "invited": redirect}


def update_crm(conn, b, state, args):
    outcome = args.get("outcome")
    if outcome not in ("meeting_booked", "declined"):
        raise Refused("outcome must be meeting_booked or declined")
    if outcome == "meeting_booked" and state["meeting_status"] != "confirmed":
        raise Refused("no meeting is booked yet")
    if outcome == "declined":
        if state["meeting_status"] == "confirmed" or state.get("event_id"):
            raise Refused("a call is on the calendar: a person should take this over")
        state["reply_status"] = "not_interested"
    # Written from the state, not by the model: its own note once named a time they had not picked.
    note = ("Declined the call." if outcome == "declined" else
            f"Call {'moved to' if state.get('moved') else 'booked for'} {cal.fmt(state['confirmed_time'])}.")
    write_crm(conn, b, outcome, state.get("confirmed_time"), state.get("event_id"), note)
    state["crm_logged"] = True
    return {"logged": True, "stage": outcome}


def write_crm(conn, b, stage, meeting_at=None, event_id=None, note=None, by="agent"):
    contact = db.one(conn.execute("SELECT * FROM contact WHERE id=?", (b["contact_id"],))) or {}
    conn.execute("INSERT INTO crm_record(company_id, contact_name, contact_email, stage, meeting_at, event_id, notes,"
                 " updated_by, updated_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(company_id) DO UPDATE SET"
                 " stage=excluded.stage, meeting_at=excluded.meeting_at, event_id=excluded.event_id,"
                 " notes=excluded.notes, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                 (b["company_id"], contact.get("name"), contact.get("email"), stage, meeting_at, event_id, note, by,
                  db.now()))


EXEC = {"check_calendar": check_calendar, "propose_time": propose_time, "book_meeting": book_meeting,
        "update_crm": update_crm}


def checkpoint(conn, b, state, step, tool, args, result):
    import json
    conn.execute("INSERT INTO booking_event(booking_id, step, tool, args_json, result_json, state_json) VALUES "
                 "(?,?,?,?,?,?)", (b["id"], step, tool, json.dumps(args, default=str), json.dumps(result, default=str),
                                   json.dumps(public(state))))
    conn.execute("UPDATE booking SET state_json=?, updated_at=? WHERE id=?", (json.dumps(state), db.now(), b["id"]))


FIELDS = ["reply_status", "calendar_checked", "times_proposed", "reply_round", "meeting_status", "crm_logged"]


def public(state):
    """The six fields of S4 p24, in the deck's order."""
    return {k: state[k] for k in FIELDS}
