"""Thin SQLite helpers. No ORM. Each caller opens its own connection; `with connect() as c:` commits and closes."""
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import config

SCHEMA = (Path(__file__).parent / "schema.sql").read_text()
_init_lock = threading.Lock()
_initialised = set()


class Conn(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            super().__exit__(exc_type, exc, tb)   # commit or rollback
        finally:
            self.close()
        return False


def connect(path=None):
    path = path or config.db_path()
    if path != ":memory:":
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path, factory=Conn, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    with _init_lock:
        if path == ":memory:" or path not in _initialised:
            allow_answers(conn, path)
            conn.executescript(SCHEMA)
            migrate(conn)
            conn.commit()
            _initialised.add(path)
    return conn


# Columns added after the first release. CREATE TABLE IF NOT EXISTS never alters an existing table, so each
# column is added here when missing (idempotent).
MIGRATIONS = [
    ("draft", "reply_id", "INTEGER REFERENCES reply(id)"), # an answer: the newest message it replies to
    ("draft", "review_why", "TEXT"),                       # S3 p34: the 'why' of a correction
    ("draft", "retrieval_scope", "TEXT"),                  # which past records the drafter was allowed to see
    ("reply", "detail", "TEXT"),                           # 'wrong_person': a referral, not a no
    ("reply", "referral_json", "TEXT"),                    # who they pointed us to: {"name", "email"}
    ("reply", "reading_json", "TEXT"),                     # what the agent understood: label, reason, exact words
    ("reply", "answered_s", "REAL"),                       # seconds from their email to our automatic answer
    ("reply", "second_json", "TEXT"),                      # another model's own reading of the same reply, and the distance
    ("company", "human_fit", "TEXT"),                      # your own verdict (yes / no), to measure the scoring against
    ("email_memory", "stage", "TEXT"),
    ("email_memory", "segment", "TEXT"),
    ("email_memory", "situation", "TEXT NOT NULL DEFAULT ''"),
    ("email_memory", "embedding", "TEXT"),                 # JSON list of floats (the situation, embedded)
    ("email_memory", "embed_model", "TEXT"),
    ("email_memory", "why", "TEXT"),
    ("email_memory", "parts_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("draft", "body_html", "TEXT"),                        # the editor's formatting of body, cleaned
]


def allow_answers(conn, path):
    """Databases made before answers existed only accept four kinds of draft, and SQLite cannot change that rule in
    place: the draft table is copied into one with the wider rule. All or nothing, with a backup file beside it first."""
    def old_sql():
        r = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='draft'").fetchone()
        return r["sql"] if r and "'answer'" not in r["sql"] else None
    if not old_sql():
        return
    if path != ":memory:" and conn.execute("SELECT 1 FROM draft").fetchone():
        copy = sqlite3.connect(str(Path(path).with_suffix("")) + ".before-answers.db")
        try:
            conn.backup(copy)
        finally:
            copy.close()
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA legacy_alter_table = ON")       # the rename must not touch other tables' references
    try:
        conn.execute("BEGIN IMMEDIATE")
        sql = old_sql()                                  # another process may have done it while we waited
        if sql:
            new = re.sub(r"^CREATE TABLE\s+\"?draft\"?", "CREATE TABLE draft_new", sql).replace(
                "'case_study')", "'case_study','answer')")
            if "'answer'" not in new or "draft_new" not in new:
                raise RuntimeError("the draft table looks different than expected: not changed")
            before = conn.execute("SELECT COUNT(*) FROM draft").fetchone()[0]
            broken = len(conn.execute("PRAGMA foreign_key_check").fetchall())
            conn.execute(new)
            conn.execute("INSERT INTO draft_new SELECT * FROM draft")
            conn.execute("DROP TABLE draft")             # its triggers and index are made again from schema.sql
            conn.execute("ALTER TABLE draft_new RENAME TO draft")
            if (conn.execute("SELECT COUNT(*) FROM draft").fetchone()[0] != before
                    or len(conn.execute("PRAGMA foreign_key_check").fetchall()) != broken):
                raise RuntimeError("the draft table did not copy cleanly: not changed")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA legacy_alter_table = OFF")
        conn.execute("PRAGMA foreign_keys = ON")


def migrate(conn):
    for table, col, ddl in MIGRATIONS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def normalize_website(url):
    raw = (url or "").strip().lower()
    if not raw:
        raise ValueError("empty website")
    host = urlsplit(raw if "//" in raw else "//" + raw).hostname or ""
    host = host.removeprefix("www.").rstrip(".")
    if not host or "." not in host:
        raise ValueError(f"no host in {url!r}")
    return host


def rows(cur):
    return [dict(r) for r in cur.fetchall()]


def one(cur):
    r = cur.fetchone()
    return dict(r) if r else None


# ---- settings, dataset and audit -----------------------------------------------------------------

def get_setting(conn, key, default=None):
    r = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def set_setting(conn, key, value):
    conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                 (key, json.dumps(value), now()))


def dataset(conn):
    return get_setting(conn, "dataset", "real")


def mark_dataset(conn, name):
    if name not in ("real", "dummy", "demo"):
        raise ValueError(name)
    current = get_setting(conn, "dataset")
    if current == "real" and name != "real" and conn.execute("SELECT 1 FROM send WHERE real=1").fetchone():
        raise ValueError("a database with real sends can never be marked as test data")
    set_setting(conn, "dataset", name)


def audit(conn, action, actor="system", company_id=None, draft_id=None, **detail):
    if actor == "agent":                 # the table knows people and the system; an automatic reply is the system
        actor, detail = "system", {**detail, "automatic": True}
    conn.execute("INSERT INTO audit_log(actor, action, company_id, draft_id, detail_json) VALUES (?,?,?,?,?)",
                 (actor, action, company_id, draft_id, json.dumps(detail, default=str)))


# ---- companies and evidence ----------------------------------------------------------------------

def get_company(conn, company_id):
    return one(conn.execute("SELECT * FROM company WHERE id=?", (company_id,)))


def add_company(conn, website, name=None, source=None, source_url=None, headline=None,
                stage=None, amount=None, run_id=None):
    """Insert a company or return the existing one. Returns (id, created)."""
    host = normalize_website(website)
    r = conn.execute("SELECT id FROM company WHERE website=?", (host,)).fetchone()
    if r:
        return r["id"], False
    cur = conn.execute(
        "INSERT INTO company(website, name, source, source_url, headline, funding_stage, funding_amount, run_id)"
        " VALUES (?,?,?,?,?,?,?,?)", (host, name, source, source_url, headline, stage, amount, run_id))
    return cur.lastrowid, True


def add_evidence(conn, company_id, dim, answer, url, quote="", method="rule", positive=False):
    dup = conn.execute("SELECT 1 FROM evidence WHERE company_id=? AND dim=? AND answer=? AND source_url=?"
                       " AND quote=?", (company_id, dim, str(answer), url, quote or "")).fetchone()
    if dup:
        return
    conn.execute("INSERT INTO evidence(company_id, dim, answer, quote, source_url, method, positive)"
                 " VALUES (?,?,?,?,?,?,?)", (company_id, dim, str(answer), (quote or "")[:400], url, method,
                                            1 if positive else 0))


def evidence_for(conn, company_id):
    return rows(conn.execute("SELECT * FROM evidence WHERE company_id=? ORDER BY id", (company_id,)))


def set_company_status(conn, company_id, status, drop_reason=None, flags=None):
    sets, args = ["status=?", "drop_reason=?", "updated_at=?"], [status, drop_reason, now()]
    if flags is not None:
        sets.append("flags=?")
        args.append(",".join(dict.fromkeys(f for f in flags if f)))
    conn.execute(f"UPDATE company SET {', '.join(sets)} WHERE id=?", (*args, company_id))


def update_company(conn, company_id, **fields):
    if not fields:
        return
    for k, v in list(fields.items()):
        if isinstance(v, (dict, list)):
            fields[k] = json.dumps(v)
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE company SET {cols}, updated_at=? WHERE id=?", (*fields.values(), now(), company_id))


def company_flags(company):
    return [f for f in (company.get("flags") or "").split(",") if f]


# ---- API cache -------------------------------------------------------------------------------------

def cache_get(conn, key, max_age_s):
    r = conn.execute("SELECT response, fetched_at FROM api_cache WHERE key=?", (key,)).fetchone()
    if not r:
        return None
    if (datetime.now(timezone.utc) - parse_ts(r["fetched_at"])).total_seconds() > max_age_s:
        return None
    return json.loads(r["response"])


def cache_put(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO api_cache(key, response, fetched_at) VALUES (?,?,?)",
                 (key, json.dumps(value), now()))
