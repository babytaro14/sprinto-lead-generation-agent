"""gmail_auth regression (UnboundLocalError on 'http'). Fully offline: fake client ids, a fake browser that calls the
local loopback callback, and a fake token endpoint. Never contacts Google and never touches ~/.leadengine."""
import base64
import json
import threading
import urllib.parse
import urllib.request

from leadengine import config, fetch
from leadengine.outreach import senders

SCOPES = ("openid https://www.googleapis.com/auth/userinfo.email https://www.googleapis.com/auth/gmail.send "
          "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/calendar.events.freebusy "
          "https://www.googleapis.com/auth/calendar.events")


class FakeResponse:
    status_code = 200

    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeTokenClient:
    calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, data=None, **k):
        FakeTokenClient.calls.append((url, dict(data or {})))
        payload = base64.urlsafe_b64encode(json.dumps({"email": "tester@example.invalid"}).encode()).decode().rstrip("=")
        return FakeResponse({"refresh_token": "fake-refresh", "scope": SCOPES, "id_token": f"x.{payload}.y"})


def test_gmail_auth_completes_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SECRETS_DIR", tmp_path / "secrets")
    monkeypatch.setattr(senders, "_load_client", lambda: ("fake-client-id", "fake-client-secret"))
    monkeypatch.setattr(fetch, "client", lambda *a, **k: FakeTokenClient())
    FakeTokenClient.calls.clear()

    def fake_browser(url):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        assert q["code_challenge_method"] == ["S256"] and set(senders.SCOPES.split()) == set(q["scope"][0].split())
        back = q["redirect_uri"][0] + "?" + urllib.parse.urlencode({"code": "fake-code", "state": q["state"][0]})
        assert back.startswith("http://127.0.0.1:")
        threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=5).read(), daemon=True).start()
        return True

    monkeypatch.setattr(senders.webbrowser, "open", fake_browser)
    senders.gmail_auth(timeout=10)

    (url, data), = FakeTokenClient.calls
    assert url == "https://oauth2.googleapis.com/token" and data["code"] == "fake-code" and data["code_verifier"]
    tok = json.loads(senders.token_file().read_text())
    assert tok["refresh_token"] == "fake-refresh" and tok["email"] == "tester@example.invalid"
    assert (senders.token_file().stat().st_mode & 0o777) == 0o600
    assert ((tmp_path / "secrets").stat().st_mode & 0o777) == 0o700
