"""Who may do what on a public link (S5 p31: no login). Anyone can watch the live page and the evidence page. Everything
else, and every button, needs the operator's PIN. Without OPERATOR_PIN (your own computer) nothing changes."""
import hashlib
import hmac
import secrets
import time

from . import config

COOKIE = "operator"
PUBLIC = {"/", "/live", "/evidence", "/api/live", "/api/evidence", "/api/unlock", "/healthz"}
_key = secrets.token_bytes(32)          # new at every start: a restart signs everybody out
WINDOW, MAX_TRIES = 600, 10
_wrong = []


def pin():
    return config.env("OPERATOR_PIN")


def token():
    return hmac.new(_key, pin().encode(), hashlib.sha256).hexdigest()


def is_operator(request):
    return not pin() or hmac.compare_digest(request.cookies.get(COOKIE, ""), token())


def allowed(request):
    path = request.url.path
    if path.startswith("/static/") or path == "/api/unlock":
        return True
    return is_operator(request) or (path in PUBLIC and request.method in ("GET", "HEAD"))


def try_pin(given):
    """True, False, or None when there were too many wrong tries (for everyone: the link has one operator)."""
    now = time.time()
    _wrong[:] = [t for t in _wrong if now - t < WINDOW]
    if len(_wrong) >= MAX_TRIES:
        return None
    if hmac.compare_digest(str(given or "").encode(), pin().encode()):
        return True
    _wrong.append(now)
    return False


def hide_email(email):
    """p…@company.com: visitors see that there is a real address, not what it is."""
    name, at, domain = (email or "").partition("@")
    return f"{name[:1]}…@{domain}" if at else email
