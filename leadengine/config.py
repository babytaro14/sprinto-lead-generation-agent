"""Settings from .env (secrets) and outreach.env (non-secret). Real environment variables win."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=False)
load_dotenv(ROOT / "outreach.env", override=False)

# Set by the sandbox (python -m leadengine demo) and by tests: every HTTP client uses the fake transport.
DEMO = False


# Demo Day (S5 p31): the one inbox the finished demo writes to. In code, so no setting can point it anywhere else.
DEMO_INBOX = "info@dayoneconsulting.in"
LOCKED = False                       # True on the public link and in the real demo: REDIRECT_TO is then always DEMO_INBOX


def env(name, default=""):
    if LOCKED and name == "REDIRECT_TO":
        return DEMO_INBOX
    return os.environ.get(name, default).strip()


def env_int(name, default):
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def db_path():
    p = env("LEADENGINE_DB", "data/leads.db")
    return str(p if os.path.isabs(p) else ROOT / p)


def llm_enabled():
    return DEMO or bool(env("LLM_BASE_URL") and env("LLM_API_KEY") and env("LLM_MODEL"))


def seller_facts():
    return [f.strip() for f in env("SELLER_FACTS").split("|") if f.strip()]


def reports_dir():
    return Path(env("LEADENGINE_REPORTS", str(ROOT / "reports")))


USER_AGENT = "LeadEngineResearchBot/0.1 (academic project; respects robots.txt)"
SECRETS_DIR = Path(env("LEADENGINE_SECRETS_DIR", str(Path.home() / ".leadengine")))
