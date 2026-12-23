"""Calendar providers: Google Calendar (free/busy, and create, read, move or cancel its own events; shares the Gmail OAuth token) and a fake one
for the sandbox and tests. Invites only ever go to REDIRECT_TO (the same rule as email, applied to invites)."""
import json
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .. import config, fetch

FREEBUSY_SCOPE = "https://www.googleapis.com/auth/calendar.events.freebusy"
EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
API = "https://www.googleapis.com/calendar/v3"


class Transient(Exception):
    """Worth retrying: timeouts, 429, 5xx."""


class Permanent(Exception):
    """Retrying changes nothing: no access, bad request, invite refused."""


class Gone(Permanent):
    """404 or 410: the event is not there (any more)."""


class Exists(Permanent):
    """409: an event with this id was already created, by an earlier try that seemed to fail."""


class Unconfirmed(Permanent):
    """No clear answer: it may have worked, so repeating it could do it twice. A person checks."""


def local_tz():
    name = config.env("BOOKING_TZ") or config.env("TIMEZONE")
    if not name:
        try:
            name = re.search(r"zoneinfo/(.+)$", os.readlink("/etc/localtime")).group(1)
        except (OSError, AttributeError):
            name = "UTC"
    return ZoneInfo(name)


def clock():
    return datetime.now(local_tz())


class FakeCalendar:
    name = "fake"

    def __init__(self, busy=None):
        self.busy = list(busy or [])        # [(start, end)] aware datetimes
        self.events = []
        self.fail = {}                      # {"freebusy": [exc, ...], "insert": [...]} raised in order

    def _maybe_fail(self, op):
        q = self.fail.get(op) or []
        if q:
            raise q.pop(0)

    def ready(self):
        return True, ""

    def freebusy(self, start, end):
        self._maybe_fail("freebusy")
        return [(s, e) for s, e in self.busy if s < end and e > start]

    def _find(self, event_id):
        return next((e for e in self.events if e["id"] == event_id), None)

    def get(self, event_id):
        self._maybe_fail("get")
        ev = self._find(event_id)
        return {"start": ev["start"], "end": ev["end"]} if ev else None

    def move(self, event_id, start, end):
        self._maybe_fail("move")
        ev = self._find(event_id)
        if not ev:
            raise Gone("no such event")
        self.busy.remove((ev["start"], ev["end"]))
        ev.update(start=start, end=end)
        self.busy.append((start, end))

    def cancel(self, event_id):
        self._maybe_fail("cancel")
        ev = self._find(event_id)
        if ev:
            self.busy.remove((ev["start"], ev["end"]))
            self.events.remove(ev)

    def insert(self, start, end, summary, description, attendee, event_id=None):
        self._maybe_fail("insert")
        ev = {"id": event_id or f"fake-event-{len(self.events) + 1}", "start": start, "end": end, "summary": summary,
              "attendees": [attendee]}
        self.events.append(ev)
        self.busy.append((start, end))
        return ev["id"]


class GoogleCalendar:
    name = "google"

    def __init__(self):
        from ..outreach.senders import GmailSender, token_file
        self._gmail, self._token_file = GmailSender(), token_file
        self.cal_id = config.env("BOOKING_CALENDAR_ID", "primary")

    def ready(self):
        ok, why = self._gmail.ready()
        if not ok:
            return False, why
        try:
            scopes = set(json.loads(self._token_file().read_text()).get("scopes", "").split())
        except (OSError, ValueError):
            scopes = set()
        if not {FREEBUSY_SCOPE, EVENTS_SCOPE} <= scopes:      # set membership: one scope is a prefix of the other
            return False, "Google sign-in has no Calendar access yet (run gmail-auth again and tick Calendar)"
        return True, ""

    def _call(self, method, path, **kw):
        from ..outreach.senders import SendError
        try:
            token = self._gmail._token()
        except SendError as e:
            raise Permanent(str(e))
        try:
            with fetch.client(timeout=20) as http:
                r = http.request(method, API + path, headers={"Authorization": f"Bearer {token}"}, **kw)
        except Exception as e:
            raise Transient(f"network: {type(e).__name__}")
        if r.status_code == 429 or r.status_code >= 500:
            raise Transient(f"Calendar HTTP {r.status_code}")
        if r.status_code >= 400:
            kind = {404: Gone, 410: Gone, 409: Exists}.get(r.status_code, Permanent)
            raise kind(f"Calendar HTTP {r.status_code}: {r.text[:160]}")
        return r.json() if r.content else {}

    def freebusy(self, start, end):
        d = self._call("POST", "/freeBusy", json={"timeMin": start.isoformat(), "timeMax": end.isoformat(),
                                                  "items": [{"id": self.cal_id}]})
        cal = (d.get("calendars") or {}).get(self.cal_id) or {}
        if cal.get("errors"):
            raise Permanent(f"no-calendar-access: {cal['errors'][0].get('reason')}")
        return [(datetime.fromisoformat(b["start"].replace("Z", "+00:00")),
                 datetime.fromisoformat(b["end"].replace("Z", "+00:00"))) for b in cal.get("busy") or []]

    def _event(self, event_id):
        return f"/calendars/{self.cal_id}/events/{event_id}"

    def get(self, event_id):
        """Start and end as they are on the calendar now, or None if the event was deleted."""
        try:
            d = self._call("GET", self._event(event_id))
        except Gone:
            return None
        start, end = (d.get("start") or {}).get("dateTime"), (d.get("end") or {}).get("dateTime")
        if d.get("status") == "cancelled" or not start or not end:
            return None
        return {"start": parse_time(start), "end": parse_time(end)}

    def move(self, event_id, start, end):
        self._call("PATCH", self._event(event_id), params={"sendUpdates": "all"},
                   json={"start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}})

    def cancel(self, event_id):
        try:
            self._call("DELETE", self._event(event_id), params={"sendUpdates": "all"})
        except Gone:
            pass

    def insert(self, start, end, summary, description, attendee, event_id=None):
        """With our own event_id, a retry after a timeout cannot create a second event."""
        if config.LOCKED and attendee != config.DEMO_INBOX:
            raise Permanent("this demo only invites the Demo Day inbox")
        body = {**({"id": event_id} if event_id else {}),
                "summary": summary, "description": description,
                "start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()},
                "attendees": [{"email": attendee}]}
        try:
            d = self._call("POST", f"/calendars/{self.cal_id}/events", params={"sendUpdates": "all"}, json=body)
        except Exists:
            return event_id
        return d.get("id")


_fake = None


def get_calendar():
    global _fake
    if config.DEMO:
        _fake = _fake or FakeCalendar()
        return _fake
    return GoogleCalendar()


def reset_fake(busy=None):
    global _fake
    _fake = FakeCalendar(busy)
    return _fake


# ---- slots --------------------------------------------------------------------------------------------

def window():
    hours = config.env("BOOKING_HOURS", "10-17")
    a, b = (int(x) for x in hours.split("-"))
    return a, b, config.env_int("MEETING_MINUTES", 30), config.env_int("BOOKING_MAX_DAYS", 30)


def busy_except(calendar, start, end, own=None):
    """Busy times in this window, leaving out our own event (own = its start and end) when that is what we move."""
    out = []
    for s, e in calendar.freebusy(start, end):
        parts = [(s, e)] if not own else [(s, min(e, own[0])), (max(s, own[1]), e)]
        out += [(x, y) for x, y in parts if x < y and x < end and y > start]
    return out


def _hours(value):
    a, b = (int(x) for x in value.split("-"))
    return a, b


def holidays():
    """Days we never offer. A prospect may still ask for one."""
    return {d.strip() for d in config.env("BOOKING_HOLIDAYS", "2026-12-25,2027-01-01,2027-01-26").split(",") if d.strip()}


def bookable(t, now=None, same_day=False, minutes=None, asked=False):
    """Code-side check of any time the model passes: weekday, working hours, tomorrow or later, within 30 days.
    same_day: moving a call that is already booked, which may stay on today.
    asked: the prospect named this time. With automatic replies, longer hours count and today is fine with an hour's notice."""
    tz = local_tz()
    now = now or clock()
    a, b, usual, max_days = window()
    minutes = minutes or usual
    asked = asked and config.env("AUTO_REPLY", "off") == "on"
    if asked:
        a, b = _hours(config.env("BOOKING_ASKED_HOURS", "9-22"))
    t = t.astimezone(tz)
    end = t + timedelta(minutes=minutes)
    if t.weekday() >= 5:
        return False, "weekend"
    if t.hour < a or end > t.replace(hour=b, minute=0, second=0, microsecond=0):
        return False, f"outside working hours ({a}:00–{b}:00)"
    notice = timedelta(minutes=config.env_int("BOOKING_ASKED_NOTICE", 60)) if asked and not same_day else timedelta(0)
    if t <= now or t < now + notice or (t.date() <= now.date() and not same_day and not asked):
        return False, "too soon"
    if t > now + timedelta(days=max_days):
        return False, f"more than {max_days} days out: not bookable yet"
    return True, ""


def parse_time(s):
    t = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=local_tz())
    return t.replace(second=0, microsecond=0)


def fmt(iso):
    t = parse_time(iso).astimezone(local_tz())
    return t.strftime("%a %d %b, %H:%M ") + (t.tzname() or "")


def next_free(cal, exclude, count=3, now=None, near=None):
    """Free slots, one per day, soonest days first.
    near: they asked for a time that is taken, so stay close to it, from that day on.
    Otherwise vary the time of day, well away from what they turned down: 10:15 is no answer to "10:00 doesn't work"."""
    now = now or clock()
    a, b, minutes, max_days = window()
    start = (now + timedelta(days=1)).replace(hour=a, minute=0, second=0, microsecond=0)
    end = now + timedelta(days=max_days)
    busy, closed = cal.freebusy(start, end), holidays()
    days, t = {}, start
    while t < end:
        if bookable(t, now)[0] and t.date().isoformat() not in closed and t.isoformat() not in exclude and not any(
                s < t + timedelta(minutes=minutes) and e > t for s, e in busy):
            days.setdefault(t.date(), []).append(t)
        t += timedelta(minutes=minutes)
        if t.hour >= b:
            t = (t + timedelta(days=1)).replace(hour=a, minute=0)

    def clock_minutes(x):
        x = x.astimezone(local_tz())
        return x.hour * 60 + x.minute
    order = sorted(days)
    if near:
        want, first = clock_minutes(near), near.astimezone(local_tz()).date()
        order = [d for d in order if d >= first] + [d for d in reversed(order) if d < first]
        picked = [min(days[d], key=lambda x: (abs(clock_minutes(x) - want), x)) for d in order[:count]]
        return [x.isoformat() for x in sorted(picked)]
    used, out = [clock_minutes(parse_time(x)) for x in exclude], []
    for d in order[:count]:
        def rank(x):
            gap = min((abs(clock_minutes(x) - u) for u in used), default=24 * 60)
            return gap < 60, x.minute % 30 != 0, -gap, x
        best = min(days[d], key=rank)
        used.append(clock_minutes(best))
        out.append(best.isoformat())
    return out
