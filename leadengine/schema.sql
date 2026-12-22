-- Lead engine data model. Rules enforced here so a code bug cannot bypass them:
--   * a company cannot leave status 'new' without an evidence row carrying a URL
--   * a draft starts 'pending'; only 'approved' can become 'sent'; a text change voids approval; 'sent' is final
-- Times: UTC ISO text ending in 'Z'.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS run (
    id          INTEGER PRIMARY KEY,
    trigger     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','done','failed')),
    stats_json  TEXT NOT NULL DEFAULT '{}',
    log         TEXT NOT NULL DEFAULT '',
    started_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS company (
    id             INTEGER PRIMARY KEY,
    website        TEXT NOT NULL UNIQUE,     -- normalised host: the de-duplication key
    name           TEXT,
    source         TEXT,
    source_url     TEXT,
    headline       TEXT,
    run_id         INTEGER REFERENCES run(id),
    status         TEXT NOT NULL DEFAULT 'new'
                   CHECK (status IN ('new','qualified','flagged','dropped','contacted','replied','cold')),
    drop_reason    TEXT,
    flags          TEXT NOT NULL DEFAULT '',
    funding_stage  TEXT,
    funding_amount TEXT,
    one_liner      TEXT,
    score          INTEGER NOT NULL DEFAULT 0 CHECK (score BETWEEN 0 AND 100),
    tier           TEXT NOT NULL DEFAULT '',
    confidence     REAL NOT NULL DEFAULT 0,
    breakdown_json TEXT NOT NULL DEFAULT '{}',
    reasons_json   TEXT NOT NULL DEFAULT '[]',
    disqualifier   TEXT,
    icp_fit        INTEGER NOT NULL DEFAULT 0,
    rank           INTEGER,
    summary        TEXT,
    angle          TEXT,
    pages_fetched  INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    CHECK (status <> 'dropped' OR (drop_reason IS NOT NULL AND trim(drop_reason) <> ''))
);

-- One verified fact (or a recorded absence) about a company. 'quote' is copied from the page at source_url.
CREATE TABLE IF NOT EXISTS evidence (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL REFERENCES company(id),
    dim         TEXT NOT NULL,
    answer      TEXT NOT NULL,
    quote       TEXT NOT NULL DEFAULT '',
    source_url  TEXT NOT NULL CHECK (source_url LIKE 'http://%' OR source_url LIKE 'https://%'),
    method      TEXT NOT NULL DEFAULT 'rule' CHECK (method IN ('rule','llm','api','news','absent')),
    positive    INTEGER NOT NULL DEFAULT 0 CHECK (positive IN (0,1)),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_evidence_company ON evidence(company_id);

CREATE TABLE IF NOT EXISTS page (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER REFERENCES company(id),
    url         TEXT NOT NULL,
    kind        TEXT,
    status      TEXT NOT NULL,
    chars       INTEGER NOT NULL DEFAULT 0,
    note        TEXT,
    fetched_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS feed_item (
    id           INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    item_key     TEXT NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    link         TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    company_name TEXT,
    stage        TEXT,
    amount       TEXT,
    company_id   INTEGER REFERENCES company(id),
    status       TEXT NOT NULL DEFAULT 'unresolved' CHECK (status IN ('unresolved','resolved','skipped')),
    skip_reason  TEXT,
    fetched_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE (source, item_key),
    CHECK ((status = 'resolved') = (company_id IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS page_cache (
    url         TEXT PRIMARY KEY,
    status      TEXT NOT NULL,
    http_status INTEGER,
    final_url   TEXT,
    title       TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL DEFAULT '',
    links_json  TEXT NOT NULL DEFAULT '[]',
    fetched_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS robots_cache (
    host       TEXT PRIMARY KEY,
    rule       TEXT NOT NULL CHECK (rule IN ('parsed','allow_all','disallow_all')),
    body       TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL
);

-- Paid API answers (Hunter, Tavily, Serper), so a repeated lookup costs no credit.
CREATE TABLE IF NOT EXISTS api_cache (
    key        TEXT PRIMARY KEY,
    response   TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contact (
    id           INTEGER PRIMARY KEY,
    company_id   INTEGER NOT NULL REFERENCES company(id),
    name         TEXT,
    title        TEXT,
    tier         INTEGER,
    email        TEXT COLLATE NOCASE,
    email_source TEXT,
    email_status TEXT,                -- valid | accept_all | unknown | invalid | ...
    confidence   INTEGER,
    source       TEXT,
    source_url   TEXT,
    is_primary   INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE (company_id, email)
);

CREATE TABLE IF NOT EXISTS draft (
    id            INTEGER PRIMARY KEY,
    company_id    INTEGER NOT NULL REFERENCES company(id),
    contact_id    INTEGER NOT NULL REFERENCES contact(id),
    kind          TEXT NOT NULL CHECK (kind IN ('outreach','follow_up_1','follow_up_2','case_study','answer')),
    subject       TEXT NOT NULL,
    body          TEXT NOT NULL,
    ai_subject    TEXT NOT NULL,      -- what the agent first wrote (for disagreement)
    ai_body       TEXT NOT NULL,
    claims_json   TEXT NOT NULL DEFAULT '[]',
    held_reason   TEXT,               -- set when the grounding check fails
    source        TEXT NOT NULL DEFAULT 'llm',
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','edited','approved','rejected','sent')),
    approved_at   TEXT,
    sent_at       TEXT,
    reject_note   TEXT,
    review_tags   TEXT NOT NULL DEFAULT '',
    replaces_id   INTEGER REFERENCES draft(id),
    examples_json TEXT NOT NULL DEFAULT '[]',
    rules_json    TEXT NOT NULL DEFAULT '[]',
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    CHECK ((status IN ('approved','sent')) = (approved_at IS NOT NULL)),
    CHECK ((status = 'sent') = (sent_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_draft_company ON draft(company_id);

CREATE TABLE IF NOT EXISTS send (
    id            INTEGER PRIMARY KEY,
    draft_id      INTEGER NOT NULL UNIQUE REFERENCES draft(id),
    company_id    INTEGER NOT NULL REFERENCES company(id),
    contact_id    INTEGER NOT NULL REFERENCES contact(id),
    kind          TEXT NOT NULL,
    provider      TEXT NOT NULL,
    real          INTEGER NOT NULL CHECK (real IN (0,1)),   -- 0 = dry run / fake: excluded from cap and metrics
    message_id    TEXT,
    thread_id     TEXT,
    intended_to   TEXT NOT NULL,
    delivered_to  TEXT,
    subject       TEXT NOT NULL,
    final_text    TEXT NOT NULL,
    outcome       TEXT NOT NULL DEFAULT 'sent' CHECK (outcome IN ('sent','replied','bounced')),
    outcome_at    TEXT,
    sent_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS reply (
    id                 INTEGER PRIMARY KEY,
    company_id         INTEGER NOT NULL REFERENCES company(id),
    send_id            INTEGER REFERENCES send(id),
    body               TEXT NOT NULL DEFAULT '',
    classification     TEXT NOT NULL CHECK (classification IN
                         ('interested','not_interested','unclear','out_of_office','opt_out','bounce')),
    handled_by         TEXT NOT NULL DEFAULT 'agent' CHECK (handled_by IN ('agent','human')),
    resolved           INTEGER NOT NULL DEFAULT 0,
    suggested_response TEXT,
    return_date        TEXT,
    external_id        TEXT UNIQUE,     -- Gmail message id, so a polled reply is stored once
    received_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS suppression (
    id         INTEGER PRIMARY KEY,
    value      TEXT NOT NULL UNIQUE COLLATE NOCASE,   -- an email or a bare domain
    kind       TEXT NOT NULL,                          -- unsubscribed | bounced | manual
    reason     TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- One row per attempt to send, written before the provider is called (outreach/attempts.py). An attempt that is
-- 'sending' or 'unknown' may have been delivered, so the same draft cannot be sent again until that is settled.
CREATE TABLE IF NOT EXISTS send_attempt (
    id           INTEGER PRIMARY KEY,
    key          TEXT NOT NULL UNIQUE,
    draft_id     INTEGER REFERENCES draft(id),
    booking_id   INTEGER REFERENCES booking(id),
    company_id   INTEGER NOT NULL REFERENCES company(id),
    provider     TEXT NOT NULL,
    real         INTEGER NOT NULL CHECK (real IN (0,1)),
    status       TEXT NOT NULL DEFAULT 'sending' CHECK (status IN ('sending','sent','failed','unknown')),
    message_id   TEXT,
    thread_id    TEXT,
    intended_to  TEXT,
    delivered_to TEXT,
    subject      TEXT NOT NULL,
    body         TEXT NOT NULL,
    error        TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_attempt_one_live_per_draft ON send_attempt(draft_id) WHERE status<>'failed';

-- Learning: one row per sent email, with the profile it was sent in and how much the human changed.
CREATE TABLE IF NOT EXISTS email_memory (
    id              INTEGER PRIMARY KEY,
    send_id         INTEGER NOT NULL UNIQUE REFERENCES send(id),
    company_id      INTEGER NOT NULL REFERENCES company(id),
    kind            TEXT NOT NULL,
    profile_json    TEXT NOT NULL,
    keywords        TEXT NOT NULL DEFAULT '',
    ai_text         TEXT NOT NULL,
    final_text      TEXT NOT NULL,
    words_added     INTEGER, words_removed INTEGER, lines_added INTEGER, lines_removed INTEGER,
    word_ratio      REAL, line_ratio REAL, subject_changed INTEGER,
    structural      REAL, llm_score REAL,
    score           REAL NOT NULL CHECK (score BETWEEN 0 AND 100),
    severity        TEXT NOT NULL,
    categories_json TEXT NOT NULL DEFAULT '[]',
    reasons_json    TEXT NOT NULL DEFAULT '[]',
    tags            TEXT NOT NULL DEFAULT '',
    retrieved_json  TEXT NOT NULL DEFAULT '[]',
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS style_rule (
    id           INTEGER PRIMARY KEY,
    rule         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','approved','rejected')),
    support_json TEXT NOT NULL DEFAULT '[]',
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    decided_at   TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    actor       TEXT NOT NULL CHECK (actor IN ('human','system')),
    action      TEXT NOT NULL,
    company_id  INTEGER,
    draft_id    INTEGER,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

-- ---- Evidence rule ---------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS company_insert_new_only
BEFORE INSERT ON company WHEN NEW.status <> 'new'
BEGIN SELECT RAISE(ABORT, 'company needs evidence before it can leave status new'); END;

CREATE TRIGGER IF NOT EXISTS company_status_needs_evidence
BEFORE UPDATE OF status ON company
WHEN NEW.status <> 'new'
 AND NOT EXISTS (SELECT 1 FROM evidence WHERE company_id = NEW.id AND trim(source_url) <> '')
BEGIN SELECT RAISE(ABORT, 'company needs evidence (a row with a source URL) before it can be listed'); END;

CREATE TRIGGER IF NOT EXISTS evidence_keep_last
BEFORE DELETE ON evidence
WHEN (SELECT status FROM company WHERE id = OLD.company_id) <> 'new'
 AND NOT EXISTS (SELECT 1 FROM evidence WHERE company_id = OLD.company_id AND id <> OLD.id)
BEGIN SELECT RAISE(ABORT, 'cannot delete the last evidence row of a listed company'); END;

-- ---- Approval gate ---------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS draft_insert_pending_only
BEFORE INSERT ON draft WHEN NEW.status <> 'pending'
BEGIN SELECT RAISE(ABORT, 'a new draft must start as pending'); END;

CREATE TRIGGER IF NOT EXISTS draft_approve_from_pending_or_edited
BEFORE UPDATE OF status ON draft
WHEN NEW.status = 'approved' AND OLD.status NOT IN ('pending','edited','approved')
BEGIN SELECT RAISE(ABORT, 'only a pending or edited draft can be approved'); END;

CREATE TRIGGER IF NOT EXISTS draft_send_only_if_approved
BEFORE UPDATE OF status ON draft
WHEN NEW.status = 'sent' AND (OLD.status <> 'approved' OR OLD.approved_at IS NULL)
BEGIN SELECT RAISE(ABORT, 'draft must be approved before it can be sent'); END;

CREATE TRIGGER IF NOT EXISTS draft_sent_is_final
BEFORE UPDATE ON draft WHEN OLD.status = 'sent'
BEGIN SELECT RAISE(ABORT, 'a sent draft cannot be changed'); END;

CREATE TRIGGER IF NOT EXISTS draft_text_change_voids_approval
BEFORE UPDATE OF body, subject ON draft
WHEN OLD.status = 'approved' AND NEW.status = 'approved'
 AND (NEW.body <> OLD.body OR NEW.subject <> OLD.subject)
BEGIN SELECT RAISE(ABORT, 'changing an approved draft requires re-approval (set status to edited)'); END;

CREATE TRIGGER IF NOT EXISTS send_needs_sent_draft
BEFORE INSERT ON send
WHEN (SELECT status FROM draft WHERE id = NEW.draft_id) <> 'approved'
BEGIN SELECT RAISE(ABORT, 'a send row needs an approved draft'); END;

-- ---- Session 3: one row per reviewed output (approved untouched 0 · edited = share changed · rejected 100) ----
CREATE TABLE IF NOT EXISTS review_outcome (
    id           INTEGER PRIMARY KEY,
    draft_id     INTEGER NOT NULL UNIQUE REFERENCES draft(id),
    company_id   INTEGER NOT NULL REFERENCES company(id),
    kind         TEXT NOT NULL,
    stage        TEXT,
    segment      TEXT NOT NULL,                 -- contact role on the ladder (S3 p39: one number per role per week)
    outcome      TEXT NOT NULL CHECK (outcome IN ('untouched','edited','rejected')),
    score        REAL NOT NULL CHECK (score BETWEEN 0 AND 100),
    hook_changed INTEGER NOT NULL DEFAULT 0,
    body_changed INTEGER NOT NULL DEFAULT 0,
    cta_changed  INTEGER NOT NULL DEFAULT 0,
    subject_changed INTEGER NOT NULL DEFAULT 0,
    why          TEXT,
    week         TEXT NOT NULL,                 -- ISO week, e.g. 2026-W52
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- ---- Session 4: Sequence 2, the booking agent -------------------------------------------------------
-- state_json holds the six deck fields (reply_status, calendar_checked, times_proposed, reply_round,
-- meeting_status, crm_logged) plus the working facts the tools need (free slots, rejected times, ...).
CREATE TABLE IF NOT EXISTS booking (
    id          INTEGER PRIMARY KEY,
    company_id  INTEGER NOT NULL UNIQUE REFERENCES company(id),
    contact_id  INTEGER REFERENCES contact(id),
    send_id     INTEGER REFERENCES send(id),
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','waiting','done','escalated')),
    state_json  TEXT NOT NULL,
    note        TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
-- One row per checkpoint: what ran, with what, what came back, and the full state after it.
CREATE TABLE IF NOT EXISTS booking_event (
    id          INTEGER PRIMARY KEY,
    booking_id  INTEGER NOT NULL REFERENCES booking(id),
    step        TEXT NOT NULL,
    tool        TEXT,
    args_json   TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    state_json  TEXT NOT NULL,
    at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
-- Scheduling emails the agent sent: fixed template, times only, always to REDIRECT_TO.
CREATE TABLE IF NOT EXISTS booking_message (
    id           INTEGER PRIMARY KEY,
    booking_id   INTEGER NOT NULL REFERENCES booking(id),
    subject      TEXT NOT NULL,
    body         TEXT NOT NULL,
    provider     TEXT NOT NULL,
    real         INTEGER NOT NULL CHECK (real IN (0,1)),
    message_id   TEXT,
    thread_id    TEXT,
    intended_to  TEXT,
    delivered_to TEXT,
    at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
-- What prospects asked for after a call was booked, and what was done about it.
CREATE TABLE IF NOT EXISTS booking_change (
    id             INTEGER PRIMARY KEY,
    booking_id     INTEGER NOT NULL REFERENCES booking(id),
    reply_id       INTEGER REFERENCES reply(id),
    kind           TEXT NOT NULL,
    decision       TEXT NOT NULL CHECK (decision IN ('moved','offered','cancelled','none','person')),
    original_start TEXT,
    new_start      TEXT,
    summary        TEXT NOT NULL,
    at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
-- The built-in CRM (decision 2): one row per company, written only by update_crm or by you.
CREATE TABLE IF NOT EXISTS crm_record (
    id           INTEGER PRIMARY KEY,
    company_id   INTEGER NOT NULL UNIQUE REFERENCES company(id),
    contact_name TEXT,
    contact_email TEXT,
    stage        TEXT NOT NULL CHECK (stage IN ('meeting_booked','declined','no_response','escalated')),
    meeting_at   TEXT,
    event_id     TEXT,
    notes        TEXT,
    updated_by   TEXT NOT NULL DEFAULT 'agent',
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
-- What Zoho CRM was last told about each crm_record (zoho.py). done / tried: fingerprints of what was copied or attempted.
CREATE TABLE IF NOT EXISTS crm_sync (
    company_id  INTEGER PRIMARY KEY REFERENCES company(id),
    lead_id     TEXT,
    event_id    TEXT,
    event_title TEXT,
    status      TEXT NOT NULL DEFAULT 'failed' CHECK (status IN ('synced','failed','unclear')),
    done        TEXT,
    tried       TEXT,
    tries       INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    synced_at   TEXT,
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
