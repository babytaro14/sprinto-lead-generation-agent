import os

import pytest

from leadengine import db
from leadengine.sandbox import demo


_EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "outreach.env.example")


@pytest.fixture(autouse=True)
def template_settings(monkeypatch):
    """Tests use the template's non-secret settings, never whatever is in your own outreach.env."""
    with open(_EXAMPLE) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                monkeypatch.setenv(k.strip(), v.strip())
    monkeypatch.setenv("MEETING_MINUTES", "30")          # the booking tests are written around 30-minute calls


@pytest.fixture()
def path(tmp_path, monkeypatch):
    monkeypatch.setenv("REDIRECT_TO", "")
    monkeypatch.setenv("EMAIL_PROVIDER", "dryrun")
    p = str(tmp_path / "t.db")
    demo.enable()
    with db.connect(p) as c:
        db.mark_dataset(c, "demo")
    return p


@pytest.fixture()
def conn(path):
    c = db.connect(path)
    yield c
    c.close()


@pytest.fixture()
def listed(conn):
    """A qualified company with evidence and a verified contact."""
    cid, _ = db.add_company(conn, "acme.example", "Acme", "paste", "https://news.example/acme", "Acme raises $10M Series A",
                            "Series A", "$10M")
    db.add_evidence(conn, cid, "compliance_hiring", "True", "https://acme.example/careers", "GRC Manager", positive=True)
    db.set_company_status(conn, cid, "qualified")
    conn.execute("INSERT INTO contact(company_id, name, title, tier, email, email_source, email_status, is_primary)"
                 " VALUES (?,?,?,?,?,?,?,1)", (cid, "Ana Diaz", "Head of Compliance", 1, "ana@acme.example", "hunter", "valid"))
    conn.commit()
    return cid
