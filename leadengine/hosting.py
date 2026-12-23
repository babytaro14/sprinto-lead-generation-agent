"""The public link. Three steps: pack() collects the code and the data in one folder, push_settings() copies the keys to
Railway without showing them, prepare() runs there at every start.

Keys never go into the folder or the image: Railway keeps them as settings. Only one copy of the agent may read the
mailbox, so stop `demo-day` on your own computer while the link is running."""
import base64
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

from . import config

SEED = config.ROOT / "seed"
CACHES = ("page", "page_cache", "robots_cache", "api_cache", "feed_item")      # not needed to run the demo
KEYS = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "SECOND_MODEL", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
        "HUNTER_API_KEY", "TAVILY_API_KEY", "SERPER_API_KEY", "SENDER_NAME", "SENDER_TITLE", "CALL_TO_ACTION",
        "OPT_OUT_LINE", "SELLER_FACTS", "TIMEZONE", "BOOKING_AGENT", "BOOKING_CALENDAR_ID", "BOOKING_HOURS", "MEETING_MINUTES",
        "BOOKING_MAX_DAYS", "BOOKING_MAX_ROUNDS", "BOOKING_MAX_CHANGES", "MIN_FIT", "USD_INR", "OPERATOR_PIN")


# ---- on Railway --------------------------------------------------------------------------------------------------

def started(path):
    """Has the demo begun there? Until the first email, a new upload may replace the companies. After it, never."""
    if not path.exists():
        return False
    c = sqlite3.connect(path)
    try:
        return bool(c.execute("SELECT EXISTS(SELECT 1 FROM send_attempt) OR EXISTS(SELECT 1 FROM reply)").fetchone()[0])
    except sqlite3.OperationalError:          # not a finished database
        return False
    finally:
        c.close()


def put_back(conn, name, until, backup):
    """A first email sent while rehearsing goes back to waiting, so it can be sent again in the demo. Only an email sent
    by `until`, and only while nobody has answered it: a later start never touches the one sent in the demo. The old
    draft and the attempt stay as the record (and tell started() that this database is in use)."""
    s = conn.execute("SELECT s.* FROM send s JOIN company c ON c.id=s.company_id WHERE c.name=? AND s.kind='outreach' AND s.sent_at<=?",
                     (name, until)).fetchone()
    if not s or conn.execute("SELECT EXISTS(SELECT 1 FROM reply WHERE company_id=?) OR EXISTS(SELECT 1 FROM booking WHERE company_id=?)"
                             " OR (SELECT COUNT(*) FROM send WHERE company_id=?)>1", (s["company_id"],) * 3).fetchone()[0]:
        return False
    copy = sqlite3.connect(backup)
    try:
        conn.backup(copy)
    finally:
        copy.close()
    keep = [r[1] for r in conn.execute("PRAGMA table_info(draft)") if r[1] not in ("id", "status", "approved_at", "sent_at", "created_at")]
    try:
        conn.execute(f"INSERT INTO draft({','.join(keep)}) SELECT {','.join(keep)} FROM draft WHERE id=?", (s["draft_id"],))
        conn.execute("DELETE FROM email_memory WHERE send_id=?", (s["id"],))
        conn.execute("DELETE FROM send WHERE id=?", (s["id"],))
        conn.execute("UPDATE company SET status='qualified' WHERE id=? AND status='contacted'", (s["company_id"],))
        conn.execute("UPDATE audit_log SET action='sent_rehearsal' WHERE action='sent' AND draft_id=?", (s["draft_id"],))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return True


def prepare():
    """The public link is always the real demo, to the Demo Day inbox. Practice runs on your own computer."""
    if len(config.env("OPERATOR_PIN")) < 6:
        raise SystemExit("OPERATOR_PIN is missing or shorter than 6 characters: a public link needs one.")
    folder = config.SECRETS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    for key, name in (("GMAIL_TOKEN_B64", "gmail_token.json"), ("GMAIL_CLIENT_B64", "gmail_client.json")):
        if config.env(key):
            (folder / name).write_bytes(base64.b64decode(config.env(key)))
            os.chmod(folder / name, 0o600)
    os.environ["EMAIL_PROVIDER"] = "gmail"
    data = config.ROOT / "data"
    data.mkdir(exist_ok=True)
    if (SEED / "leads.db").exists() and not started(data / "leads.db"):
        shutil.copy(SEED / "leads.db", data / "leads.db")
    elif (SEED / "leads.db").exists():                       # the demo has begun: add new companies, change nothing else
        from . import db, scan
        with db.connect(str(data / "leads.db")) as c:
            print("Added from the upload:", scan.merge(str(SEED / "leads.db"), c, passed=True), flush=True)
            if put_back(c, "Wafer", "2026-12-23T09:00:00Z", str(data / "leads-before-put-back.db")):
                print("Put back to waiting: Wafer", flush=True)
    os.environ.setdefault("LEADENGINE_REPORTS", str(SEED / "reports"))


# ---- on your own computer ----------------------------------------------------------------------------------------

def slim_copy(source, target):
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    src.backup(dst)
    src.close()
    for t in CACHES:
        dst.execute(f"DELETE FROM {t}")
    dst.commit()
    dst.execute("VACUUM")
    dst.close()


def pack(to=None, log=print):
    out = Path(to) if to else config.ROOT / "hosting"
    if out.exists():
        if not (out / "seed").exists():
            raise SystemExit(f"{out} already exists and is not an upload folder: not touched.")
        shutil.rmtree(out)
    shutil.copytree(config.ROOT / "leadengine", out / "leadengine", ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    for name in ("Dockerfile", "requirements.txt"):
        shutil.copy(config.ROOT / name, out / name)
    (out / "seed" / "reports").mkdir(parents=True)
    slim_copy(config.db_path(), out / "seed" / "leads.db")
    rep = config.reports_dir() / "test-report.json"
    if rep.exists():
        shutil.copy(rep, out / "seed" / "reports" / rep.name)
    log(f"Ready to upload: {out} ({sum(f.stat().st_size for f in out.rglob('*') if f.is_file()) / 1e6:.1f} MB). It contains no keys.")
    return out


def settings():
    from .outreach import senders
    out = {k: config.env(k) for k in KEYS if config.env(k)}
    for key, f in (("GMAIL_TOKEN_B64", senders.token_file()), ("GMAIL_CLIENT_B64", senders.client_file())):
        if f.exists():
            out[key] = base64.b64encode(f.read_bytes()).decode()
    return out


def push_settings(log=print, run=subprocess.run):
    """Each value goes to the Railway tool through its input, so it is never on screen, in a file or in the list of programs."""
    if len(config.env("OPERATOR_PIN")) < 6:
        import getpass
        chosen = getpass.getpass("Choose a PIN for the Send button on the public page (6 or more characters, hidden while you type): ").strip()
        if len(chosen) < 6:
            raise SystemExit("The PIN needs at least 6 characters. Nothing was copied.")
        os.environ["OPERATOR_PIN"] = chosen
    values = settings()
    if "GMAIL_TOKEN_B64" not in values:
        raise SystemExit("Gmail is not connected on this computer. Run: python -m leadengine gmail-auth")
    for i, (key, value) in enumerate(values.items(), 1):
        r = run(["railway", "variable", "set", key, "--stdin", "--skip-deploys"], input=value, text=True, capture_output=True, cwd=config.ROOT / "hosting")
        if r.returncode:
            raise SystemExit(f"Railway did not accept {key}. Are you signed in and is the project linked? Nothing secret was shown.")
        log(f"{i} of {len(values)} copied: {key}")
