"""Senders: dry run (default), fake (sandbox/tests) and Gmail (OAuth loopback + PKCE, send + read replies).

Tokens live in ~/.leadengine/, never in the DB, logs or error messages.
"""
import base64
import hashlib
import html
import http.server
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
import uuid
import webbrowser
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid

import httpx

from .. import config, db, fetch

# One consent screen for everything (adding scopes later means signing in again): send + read Gmail, and for the
# booking agent the two narrowest Calendar scopes: free/busy only, and create events.
SCOPES = ("openid email https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.readonly "
          "https://www.googleapis.com/auth/calendar.events.freebusy https://www.googleapis.com/auth/calendar.events")
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"


ATTEMPT_HEADER = "X-LeadEngine-Attempt"


class SendError(Exception):
    """The call failed. For a send: nothing was delivered."""


class SendUnknown(SendError):
    """The request left but no clear answer came back: the email may have been delivered. Never just resend."""


def _scrub(msg):
    msg = re.sub(r"ya29\.[\w.-]+|1//[\w.-]+|Bearer\s+\S+", "[redacted]", str(msg))
    return msg[:300]


class DryRunSender:
    name, real = "dryrun", False

    def ready(self):
        return True, ""

    def send(self, msg, thread_id=None):
        h = hashlib.sha1(msg.as_bytes()).hexdigest()[:16]
        return {"message_id": f"dryrun-{h}", "thread_id": None}


class FakeSender(DryRunSender):
    name = "fake"

    def __init__(self):
        self.sent = []

    def send(self, msg, thread_id=None):
        self.sent.append(msg)
        return {"message_id": f"fake-{len(self.sent)}", "thread_id": f"thread-{len(self.sent)}"}


# ---- Gmail -------------------------------------------------------------------------------------------

def client_file():
    return config.SECRETS_DIR / "gmail_client.json"


def token_file():
    return config.SECRETS_DIR / "gmail_token.json"


def _load_client():
    """Either the JSON downloaded from Google Cloud ('installed' app) or GOOGLE_CLIENT_ID/SECRET in .env."""
    cid, secret = config.env("GOOGLE_CLIENT_ID"), config.env("GOOGLE_CLIENT_SECRET")
    if cid and secret:
        return cid, secret
    f = client_file()
    if f.exists():
        d = json.loads(f.read_text())
        d = d.get("installed") or d.get("web") or d
        return d.get("client_id"), d.get("client_secret")
    return None, None


class GmailSender:
    name, real = "gmail", True

    def __init__(self):
        self._access, self._exp, self._lock = None, 0, threading.Lock()

    def ready(self):
        cid, _ = _load_client()
        if not cid:
            return False, "Google OAuth client not configured"
        if not token_file().exists():
            return False, "Gmail not connected (run: python -m leadengine gmail-auth)"
        return True, ""

    def mailbox(self):
        try:
            return json.loads(token_file().read_text()).get("email")
        except (OSError, ValueError):
            return None

    def _token(self):
        with self._lock:
            if self._access and time.time() < self._exp - 60:
                return self._access
            cid, secret = _load_client()
            tok = json.loads(token_file().read_text())
            try:
                with fetch.client() as http:
                    r = http.post("https://oauth2.googleapis.com/token",
                                  data={"client_id": cid, "client_secret": secret, "grant_type": "refresh_token",
                                        "refresh_token": tok["refresh_token"]})
            except httpx.HTTPError as e:
                raise SendError(f"network: {type(e).__name__}")
            if r.status_code != 200:
                if "invalid_grant" in r.text:
                    raise SendError("Gmail access was revoked or expired: run `python -m leadengine gmail-auth` again")
                raise SendError(f"token refresh failed (HTTP {r.status_code})")
            d = r.json()
            self._access, self._exp = d["access_token"], time.time() + int(d.get("expires_in", 3600))
            return self._access

    def _api(self, method, path, **kw):
        token = self._token()            # a sign-in problem happens before anything is sent
        unclear = SendUnknown if method == "POST" else SendError
        try:
            with fetch.client(timeout=30) as http:
                r = http.request(method, f"{GMAIL}/{path}", headers={"Authorization": f"Bearer {token}"}, **kw)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:      # never reached Gmail
            raise SendError(f"network: {type(e).__name__}")
        except httpx.HTTPError as e:
            raise unclear(f"network: {type(e).__name__}")
        if r.status_code == 429:
            raise SendError("Gmail rate limit (429)")
        if r.status_code >= 400:
            raise (unclear if r.status_code >= 500 else SendError)(
                _scrub(f"Gmail HTTP {r.status_code}: {r.text[:200]}"))
        try:
            return r.json()
        except ValueError:
            raise unclear("Gmail returned an unreadable answer")

    def send(self, msg, thread_id=None):
        if config.LOCKED and ([a.lower() for _, a in getaddresses(msg.get_all("To", []))] != [config.DEMO_INBOX] or msg.get("Cc") or msg.get("Bcc")):
            raise SendError("this demo only writes to the Demo Day inbox")       # the last check before Gmail
        if not msg.get("From"):
            msg["From"] = self.mailbox() or ""
        if thread_id and not msg.get("In-Reply-To"):
            try:                         # mail apps group a conversation by these headers
                ids = [header(m, "Message-ID") for m in self.thread_messages(thread_id)]
                ids = [i for i in ids if i and not re.search(r"[\r\n]", i)]
                if ids:
                    msg["In-Reply-To"], msg["References"] = ids[-1], " ".join(ids[-10:])
            except SendError:
                pass                     # it still goes out, in the right Gmail thread
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        body = {"raw": raw}
        if thread_id:
            body["threadId"] = thread_id
        d = self._api("POST", "messages/send", json=body)
        return {"message_id": d.get("id"), "thread_id": d.get("threadId")}

    def find_sent(self, key, since):
        """Look in Sent mail for the email that carries this attempt key. None = it is not there."""
        t = int(db.parse_ts(since).timestamp())
        params = {"q": f"in:sent after:{t - 60} before:{t + 3600}", "maxResults": 100}
        while True:
            d = self._api("GET", "messages", params=params)
            for m in d.get("messages") or []:
                full = self._api("GET", f"messages/{m['id']}", params={"format": "metadata"})
                if header(full, ATTEMPT_HEADER) == key:
                    return {"message_id": full["id"], "thread_id": full.get("threadId")}
            if not d.get("nextPageToken"):
                return None
            params = {**params, "pageToken": d["nextPageToken"]}

    def thread_messages(self, thread_id):
        d = self._api("GET", f"threads/{thread_id}", params={"format": "full"})
        return d.get("messages") or []

    def bounces_since(self, days=14):
        d = self._api("GET", "messages", params={"q": f"from:(mailer-daemon OR postmaster) newer_than:{days}d",
                                                 "maxResults": 50})
        out = []
        for m in d.get("messages") or []:
            out.append(self._api("GET", f"messages/{m['id']}", params={"format": "full"}))
        return out


def message_text(gmail_msg):
    """Plain-text body of a Gmail API message."""
    def walk(part):
        if part.get("mimeType") == "text/plain" and (part.get("body") or {}).get("data"):
            return base64.urlsafe_b64decode(part["body"]["data"] + "==").decode("utf-8", "replace")
        for p in part.get("parts") or []:
            t = walk(p)
            if t:
                return t
        return ""
    payload = gmail_msg.get("payload") or {}
    return walk(payload) or gmail_msg.get("snippet", "")


def header(gmail_msg, name):
    for h in (gmail_msg.get("payload") or {}).get("headers") or []:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def gmail_auth(timeout=300):
    """Installed-app loopback flow with PKCE (S256) and a state check. Stores only the refresh token + mailbox."""
    cid, secret = _load_client()
    if not cid:
        raise SystemExit(f"Put the OAuth client JSON at {client_file()} or set GOOGLE_CLIENT_ID/SECRET in .env")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(24)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    redirect = f"http://127.0.0.1:{port}/"
    result = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if "code" in q or "error" in q:
                result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<p>Lead engine: you can close this tab.</p>")

        def log_message(self, *a):     # keep the auth code out of the console
            pass

    srv = http.server.HTTPServer(("127.0.0.1", port), H)
    srv.timeout = 1
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    print("Opening Google sign-in in your browser. If it does not open, visit:\n" + url)
    webbrowser.open(url)
    end = time.time() + timeout
    while "code" not in result and "error" not in result and time.time() < end:
        srv.handle_request()
    srv.server_close()
    if "error" in result or "code" not in result:
        raise SystemExit(f"Sign-in did not complete: {result.get('error', 'timeout')}")
    if not secrets.compare_digest(result.get("state", ""), state):
        raise SystemExit("State mismatch: sign-in refused")
    # Not "as http": that name would shadow the http.server module for this whole function (UnboundLocalError).
    with fetch.client() as web:
        r = web.post("https://oauth2.googleapis.com/token", data={
            "client_id": cid, "client_secret": secret, "code": result["code"], "code_verifier": verifier,
            "grant_type": "authorization_code", "redirect_uri": redirect})
    if r.status_code != 200:
        raise SystemExit(f"Token exchange failed (HTTP {r.status_code})")
    d = r.json()
    if "refresh_token" not in d:
        raise SystemExit("Google returned no refresh token; remove the app's access in your Google account and retry")
    granted = d.get("scope", "")
    got = set(granted.split())
    if "https://www.googleapis.com/auth/gmail.send" not in got or "https://www.googleapis.com/auth/gmail.readonly" not in got:
        raise SystemExit("Both Gmail scopes (send, read) are needed; tick both boxes on the consent screen")
    if not {"https://www.googleapis.com/auth/calendar.events.freebusy",
            "https://www.googleapis.com/auth/calendar.events"} <= got:
        print("Note: Calendar access was not granted, so the booking agent will hand meetings to you. "
              "Run gmail-auth again and tick the Calendar boxes to let it book.")
    email = None
    if d.get("id_token"):
        payload = d["id_token"].split(".")[1]
        email = json.loads(base64.urlsafe_b64decode(payload + "==")).get("email")
    config.SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(config.SECRETS_DIR, 0o700)
    token_file().write_text(json.dumps({"refresh_token": d["refresh_token"], "email": email, "scopes": granted,
                                        "at": int(time.time())}))
    os.chmod(token_file(), 0o600)
    print(f"Connected Gmail account: {email}")
    return email


_fake = None


def get_sender(conn=None):
    global _fake
    if config.DEMO:
        _fake = _fake or FakeSender()
        return _fake
    if config.env("EMAIL_PROVIDER", "dryrun") == "gmail":
        return GmailSender()
    return DryRunSender()


def envelope(subject, body, contact, company, banner):
    """What the delivered copy says about who it was written for. All mail goes to REDIRECT_TO, so it must be clear there.
    On Demo Day the inbox plays the prospect: no banner, only the company's name in the subject and the text (S5 p31)."""
    re_, base = ("Re: ", subject[4:]) if subject.lower().startswith("re: ") else ("", subject)
    if config.env("AUTO_REPLY", "off") != "on":
        return f"{re_}[Demo] {base}", banner + body       # "Re:" stays in front, so Gmail still sees the same conversation
    name = company["name"] or company["website"]
    if name.lower() not in base.lower():
        base = f"{name} - {base}"
    if name.lower() not in body.lower():
        who = ", ".join(filter(None, [contact.get("name"), contact.get("title")])) or "the team"
        body = f"For {who} at {name}\n\n{body}"
    return re_ + base, body


def build_message(sender_from, to, subject, body, reply_to=None, body_html=None):
    msg = EmailMessage()
    msg["To"] = to
    if sender_from:
        msg["From"] = sender_from
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="leadengine.local")
    if reply_to:
        msg["List-Unsubscribe"] = f"<mailto:{reply_to}?subject=unsubscribe>"
    msg.set_content(body)
    msg.add_alternative(as_html(body) if body_html is None else body_html, subtype="html")
    return msg


def as_html(body):
    """The same words as simple HTML. Gmail breaks plain text into short lines, which phones then show mid-sentence.
    No images, links, tracking or styling: only paragraphs."""
    paras = [p.strip("\n") for p in re.split(r"\n[ \t]*\n", body.replace("\r\n", "\n")) if p.strip()]
    return "<div>" + "".join("<p>" + html.escape(p, quote=False).replace("\n", "<br>\n") + "</p>\n" for p in paras) + "</div>"
