"""SQLite schema and connection helpers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from lazyreview.agents.names import (
    ALL_AGENT_NAMES,
    AgentName,
    ClaudeModelAlias,
    DEFAULT_AGY_MODEL,
    DEFAULT_CURSOR_MODEL,
    EffortLevel,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (
  version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner TEXT NOT NULL,
  repo TEXT NOT NULL,
  number INTEGER NOT NULL,
  url TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL DEFAULT '',
  base_ref TEXT NOT NULL DEFAULT '',
  head_ref TEXT NOT NULL DEFAULT '',
  head_sha TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'open',
  is_draft INTEGER NOT NULL DEFAULT 0,
  in_merge_queue INTEGER NOT NULL DEFAULT 0,
  has_merge_conflicts INTEGER NOT NULL DEFAULT 0,
  labels_json TEXT NOT NULL DEFAULT '[]',
  additions INTEGER,
  deletions INTEGER,
  changed_files INTEGER,
  review_requested INTEGER NOT NULL DEFAULT 0,
  head_updated_at TEXT,
  workspace_path TEXT,
  workspace_status TEXT NOT NULL DEFAULT 'none',
  workspace_delete_after TEXT,
  mirror_key TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(owner, repo, number)
);

CREATE TABLE IF NOT EXISTS review_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  agent TEXT NOT NULL,
  model TEXT NOT NULL,
  effort TEXT,
  skill TEXT NOT NULL DEFAULT 'pr-code-review-batch',
  head_sha TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'queued',
  started_at TEXT,
  finished_at TEXT,
  duration_ms INTEGER,
  input_tokens INTEGER,
  output_tokens INTEGER,
  total_tokens INTEGER,
  cost_usd REAL,
  consolidated INTEGER NOT NULL DEFAULT 0,
  deprecated INTEGER NOT NULL DEFAULT 0,
  findings_sev1 INTEGER NOT NULL DEFAULT 0,
  findings_sev2 INTEGER NOT NULL DEFAULT 0,
  findings_sev3 INTEGER NOT NULL DEFAULT 0,
  workdir_path TEXT,
  prompt_path TEXT,
  log_stdout_path TEXT,
  log_stderr_path TEXT,
  report_md_path TEXT,
  report_html_path TEXT,
  cli_command TEXT,
  error_message TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  FOREIGN KEY (pr_id) REFERENCES prs(id)
);

CREATE TABLE IF NOT EXISTS findings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES review_runs(id) ON DELETE CASCADE,
  external_id TEXT NOT NULL,
  severity INTEGER NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  path TEXT,
  line INTEGER,
  disposition TEXT,
  category TEXT NOT NULL DEFAULT 'quality',
  labels_json TEXT NOT NULL DEFAULT '[]',
  origin TEXT NOT NULL DEFAULT 'model',
  human_edited INTEGER NOT NULL DEFAULT 0,
  raw_json TEXT,
  UNIQUE(run_id, external_id)
);

CREATE TABLE IF NOT EXISTS feedback_actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  action TEXT NOT NULL,
  source_run_ids TEXT NOT NULL DEFAULT '[]',
  body TEXT NOT NULL DEFAULT '',
  gh_comment_url TEXT,
  gh_review_id TEXT,
  dedup_summary TEXT,
  auto_submitted INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS consolidations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  head_sha TEXT NOT NULL DEFAULT '',
  source_run_ids TEXT NOT NULL DEFAULT '[]',
  agent TEXT NOT NULL,
  model TEXT NOT NULL,
  effort TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  body TEXT,
  findings_json TEXT,
  dedup_summary TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  total_tokens INTEGER,
  cost_usd REAL,
  workdir_path TEXT,
  prompt_path TEXT,
  log_stdout_path TEXT,
  log_stderr_path TEXT,
  cli_command TEXT,
  error_message TEXT,
  feedback_provided INTEGER NOT NULL DEFAULT 0,
  auto_submitted INTEGER NOT NULL DEFAULT 0,
  gh_action TEXT,
  gh_comment_url TEXT,
  gh_review_id TEXT,
  recommended_action TEXT,
  recommended_action_rationale TEXT,
  publish_body TEXT,
  ready_to_post INTEGER NOT NULL DEFAULT 0,
  publish_status TEXT,
  publish_started_at TEXT,
  publish_finished_at TEXT,
  started_at TEXT,
  finished_at TEXT,
  duration_ms INTEGER,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  FOREIGN KEY (pr_id) REFERENCES prs(id)
);


CREATE TABLE IF NOT EXISTS chat_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  head_sha TEXT NOT NULL DEFAULT '',
  mode TEXT NOT NULL DEFAULT 'explore',
  consolidation_id INTEGER REFERENCES consolidations(id) ON DELETE CASCADE,
  agent TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  effort TEXT,
  cli_session_id TEXT,
  working_findings_json TEXT,
  working_recommended_action TEXT,
  working_recommended_action_rationale TEXT,
  working_body_md TEXT,
  working_publish_guidance TEXT,
  status TEXT NOT NULL DEFAULT 'open',
  workdir_path TEXT,
  error_message TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  finished_at TEXT,
  FOREIGN KEY (pr_id) REFERENCES prs(id)
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_pr ON chat_sessions(pr_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_status ON chat_sessions(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_consol ON chat_sessions(consolidation_id);

CREATE TABLE IF NOT EXISTS chat_turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id INTEGER NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  text TEXT NOT NULL DEFAULT '',
  findings_delta TEXT,
  recommended_action TEXT,
  recommended_action_rationale TEXT,
  tool_summary TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  total_tokens INTEGER,
  cost_usd REAL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chat_turns_session ON chat_turns(session_id, id);

CREATE TABLE IF NOT EXISTS pr_analyses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  head_sha TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'queued',
  agent TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  effort TEXT,
  workdir_path TEXT,
  brief_markdown TEXT,
  brief_path TEXT,
  error_message TEXT,
  started_at TEXT,
  finished_at TEXT,
  duration_ms INTEGER,
  cli_command TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(pr_id, head_sha),
  FOREIGN KEY (pr_id) REFERENCES prs(id)
);

CREATE INDEX IF NOT EXISTS idx_pr_analyses_pr ON pr_analyses(pr_id);
CREATE INDEX IF NOT EXISTS idx_pr_analyses_status ON pr_analyses(status);

CREATE TABLE IF NOT EXISTS pr_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  message TEXT NOT NULL DEFAULT '',
  agent TEXT,
  model TEXT,
  effort TEXT,
  analysis_id INTEGER,
  meta_json TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  FOREIGN KEY (pr_id) REFERENCES prs(id)
);

CREATE INDEX IF NOT EXISTS idx_pr_events_pr ON pr_events(pr_id, id DESC);

CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  analysis_id INTEGER,
  run_id INTEGER,
  consolidation_id INTEGER,
  head_sha TEXT NOT NULL DEFAULT '',
  agent TEXT,
  model TEXT,
  effort TEXT,
  read_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  FOREIGN KEY (pr_id) REFERENCES prs(id)
);

CREATE INDEX IF NOT EXISTS idx_notifications_created ON notifications(id DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_unread ON notifications(read_at, id DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_pr ON notifications(pr_id, kind, id DESC);

CREATE TABLE IF NOT EXISTS agent_model_cache (
  agent TEXT PRIMARY KEY,
  models_json TEXT NOT NULL,
  fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_runs_pr ON review_runs(pr_id);
CREATE INDEX IF NOT EXISTS idx_runs_combo ON review_runs(agent, model, effort);
CREATE INDEX IF NOT EXISTS idx_runs_status ON review_runs(status);
CREATE INDEX IF NOT EXISTS idx_findings_run ON findings(run_id);
CREATE INDEX IF NOT EXISTS idx_consolidations_pr ON consolidations(pr_id);
CREATE INDEX IF NOT EXISTS idx_consolidations_status ON consolidations(status);
"""

DEFAULT_BATCH_REVIEW_DEFAULTS = [
    {"agent": AgentName.AGY.value, "model": DEFAULT_AGY_MODEL, "effort": ""},
    {
        "agent": AgentName.CLAUDE.value,
        "model": ClaudeModelAlias.OPUS.value,
        "effort": EffortLevel.HIGH.value,
    },
    {"agent": AgentName.CURSOR.value, "model": DEFAULT_CURSOR_MODEL, "effort": ""},
]

DEFAULT_SETTINGS = {
    "run_retention_value": "1",
    "run_retention_unit": "weeks",
    "pr_sync_interval_minutes": "15",
    "display_timezone": "America/Mexico_City",
    "consolidator_agent": AgentName.CLAUDE.value,
    "consolidator_model": ClaudeModelAlias.HAIKU.value,
    "consolidator_effort": EffortLevel.LOW.value,
    # consolidator_prompt seeded in init_db from prompts/consolidate.md
    # Verify findings (post-consolidate) — default Cursor so it differs from consolidator
    "verify_agent": AgentName.CURSOR.value,
    "verify_model": DEFAULT_CURSOR_MODEL,
    "verify_effort": "",
    # verify_prompt seeded in init_db from prompts/verify_findings.md
    "pr_analysis_agent": AgentName.CLAUDE.value,
    "pr_analysis_model": ClaudeModelAlias.OPUS.value,
    "pr_analysis_effort": EffortLevel.HIGH.value,
    # pr_analysis_prompt seeded in init_db from prompts/pr_analysis.md
    # When true, sync re-queues PR analysis after a new head_sha.
    "pr_analysis_on_head_change": "true",
    # Auto-submit mode: all | labels | disabled (labels uses auto_submit_labels).
    "auto_submit_mode": "labels",
    # Comma-separated GitHub labels that auto-submit when mode is labels.
    "auto_submit_labels": "agent-verdict",
    # When true, start batch review+consolidation after analysis succeeds.
    "auto_kick_reviews": "false",
    # When true, randomize model/effort from each default row's agent catalog.
    "batch_randomize_models_effort": "false",
    # batch_review_defaults seeded in init_db (JSON list of {agent,model,effort})
    # Interactive chat (Explore / Challenge) — defaults Claude / Opus / high
    "session_agent": AgentName.CLAUDE.value,
    "session_model": ClaudeModelAlias.OPUS.value,
    "session_effort": EffortLevel.HIGH.value,
    # agent_enabled seeded in init_db (JSON map of agent → bool; default all true)
}

SCHEMA_VERSION = 38


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL lets the API thread and multiple job workers share the DB safely.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


class _ThreadConnFinalizer:
    """Close a sqlite connection when the owning thread's locals are cleared.

    ThreadLocalConnection keeps one connection per OS thread. FastAPI's
    threadpool and short-lived worker threads come and go; without this,
    dead threads leave their DB FDs open forever (each WAL connection takes
    two FDs) until the process hits EMFILE.
    """

    __slots__ = ("conn", "owner", "_closed")

    def __init__(self, conn: sqlite3.Connection, owner: "ThreadLocalConnection") -> None:
        self.conn = conn
        self.owner = owner
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.conn.close()
        except sqlite3.Error:
            pass
        self.owner._forget(self.conn)

    def __del__(self) -> None:
        self.close()


class ThreadLocalConnection:
    """
    Drop-in Connection proxy: one real sqlite3 connection per OS thread.

    FastAPI runs sync routes in a threadpool, and background services
    (PR sync, retention) use their own threads. A single shared Connection
    raises sqlite3.InterfaceError under concurrent use even with
    check_same_thread=False.

    Connections are closed when their thread dies (see _ThreadConnFinalizer)
    and again on explicit close() at app shutdown.
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._local = threading.local()
        self._all: dict[int, sqlite3.Connection] = {}
        self._lock = threading.Lock()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = connect(self._db_path)
            self._local.conn = conn
            # Lives only in thread-local storage. When the thread exits,
            # Python clears the local dict and __del__ releases the FDs.
            self._local.finalizer = _ThreadConnFinalizer(conn, self)
            with self._lock:
                self._all[id(conn)] = conn
        return conn

    def _forget(self, conn: sqlite3.Connection) -> None:
        with self._lock:
            self._all.pop(id(conn), None)

    def connection_count(self) -> int:
        """Open connections still tracked (for tests / diagnostics)."""
        with self._lock:
            return len(self._all)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn(), name)

    def close(self) -> None:
        with self._lock:
            conns = list(self._all.values())
            self._all.clear()
        for conn in conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        # Drop this thread's locals so a lingering finalizer does not keep
        # a closed connection referenced on the shutdown thread.
        self._local = threading.local()


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(prs)").fetchall()}
    alters = [
        ("state", "ALTER TABLE prs ADD COLUMN state TEXT NOT NULL DEFAULT 'open'"),
        ("review_requested", "ALTER TABLE prs ADD COLUMN review_requested INTEGER NOT NULL DEFAULT 0"),
        ("author", "ALTER TABLE prs ADD COLUMN author TEXT NOT NULL DEFAULT ''"),
        ("is_draft", "ALTER TABLE prs ADD COLUMN is_draft INTEGER NOT NULL DEFAULT 0"),
        ("in_merge_queue", "ALTER TABLE prs ADD COLUMN in_merge_queue INTEGER NOT NULL DEFAULT 0"),
        ("has_merge_conflicts", "ALTER TABLE prs ADD COLUMN has_merge_conflicts INTEGER NOT NULL DEFAULT 0"),
        ("labels_json", "ALTER TABLE prs ADD COLUMN labels_json TEXT NOT NULL DEFAULT '[]'"),
        ("additions", "ALTER TABLE prs ADD COLUMN additions INTEGER"),
        ("deletions", "ALTER TABLE prs ADD COLUMN deletions INTEGER"),
        ("changed_files", "ALTER TABLE prs ADD COLUMN changed_files INTEGER"),
        ("head_updated_at", "ALTER TABLE prs ADD COLUMN head_updated_at TEXT"),
    ]
    for name, sql in alters:
        if name not in cols:
            conn.execute(sql)
    # Backfill head age anchor from when we last touched the PR row.
    if "head_updated_at" not in cols:
        conn.execute(
            """
            UPDATE prs
            SET head_updated_at = COALESCE(updated_at, created_at)
            WHERE head_updated_at IS NULL OR head_updated_at = ''
            """
        )

    run_cols = {r["name"] for r in conn.execute("PRAGMA table_info(review_runs)").fetchall()}
    if "cost_usd" not in run_cols:
        conn.execute("ALTER TABLE review_runs ADD COLUMN cost_usd REAL")
    if "consolidated" not in run_cols:
        conn.execute(
            "ALTER TABLE review_runs ADD COLUMN consolidated INTEGER NOT NULL DEFAULT 0"
        )
    if "deprecated" not in run_cols:
        conn.execute(
            "ALTER TABLE review_runs ADD COLUMN deprecated INTEGER NOT NULL DEFAULT 0"
        )


    pr_cols = {r["name"] for r in conn.execute("PRAGMA table_info(prs)").fetchall()}
    for name, sql in [
        ("workspace_path", "ALTER TABLE prs ADD COLUMN workspace_path TEXT"),
        ("workspace_status", "ALTER TABLE prs ADD COLUMN workspace_status TEXT NOT NULL DEFAULT 'none'"),
        ("workspace_delete_after", "ALTER TABLE prs ADD COLUMN workspace_delete_after TEXT"),
        ("mirror_key", "ALTER TABLE prs ADD COLUMN mirror_key TEXT"),
    ]:
        if name not in pr_cols:
            conn.execute(sql)

    # Ensure pr_analyses exists on upgraded DBs (SCHEMA CREATE IF NOT EXISTS also covers fresh).
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS pr_analyses (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
          head_sha TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'queued',
          agent TEXT NOT NULL DEFAULT '',
          model TEXT NOT NULL DEFAULT '',
          effort TEXT,
          workdir_path TEXT,
          brief_markdown TEXT,
          brief_path TEXT,
          error_message TEXT,
          started_at TEXT,
          finished_at TEXT,
          duration_ms INTEGER,
          cli_command TEXT,
          created_at TEXT NOT NULL DEFAULT (datetime('now')),
          UNIQUE(pr_id, head_sha),
          FOREIGN KEY (pr_id) REFERENCES prs(id)
        );
        CREATE INDEX IF NOT EXISTS idx_pr_analyses_pr ON pr_analyses(pr_id);
        CREATE INDEX IF NOT EXISTS idx_pr_analyses_status ON pr_analyses(status);

CREATE TABLE IF NOT EXISTS pr_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  message TEXT NOT NULL DEFAULT '',
  agent TEXT,
  model TEXT,
  effort TEXT,
  analysis_id INTEGER,
  meta_json TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  FOREIGN KEY (pr_id) REFERENCES prs(id)
);

CREATE INDEX IF NOT EXISTS idx_pr_events_pr ON pr_events(pr_id, id DESC);

CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  analysis_id INTEGER,
  run_id INTEGER,
  consolidation_id INTEGER,
  head_sha TEXT NOT NULL DEFAULT '',
  agent TEXT,
  model TEXT,
  effort TEXT,
  read_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  FOREIGN KEY (pr_id) REFERENCES prs(id)
);

CREATE INDEX IF NOT EXISTS idx_notifications_created ON notifications(id DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_unread ON notifications(read_at, id DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_pr ON notifications(pr_id, kind, id DESC);

CREATE TABLE IF NOT EXISTS chat_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
  head_sha TEXT NOT NULL DEFAULT '',
  mode TEXT NOT NULL DEFAULT 'explore',
  consolidation_id INTEGER REFERENCES consolidations(id) ON DELETE CASCADE,
  agent TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  effort TEXT,
  cli_session_id TEXT,
  working_findings_json TEXT,
  working_recommended_action TEXT,
  working_recommended_action_rationale TEXT,
  working_body_md TEXT,
  working_publish_guidance TEXT,
  status TEXT NOT NULL DEFAULT 'open',
  workdir_path TEXT,
  error_message TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  finished_at TEXT,
  FOREIGN KEY (pr_id) REFERENCES prs(id)
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_pr ON chat_sessions(pr_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_status ON chat_sessions(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_consol ON chat_sessions(consolidation_id);

CREATE TABLE IF NOT EXISTS chat_turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id INTEGER NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  text TEXT NOT NULL DEFAULT '',
  findings_delta TEXT,
  recommended_action TEXT,
  recommended_action_rationale TEXT,
  tool_summary TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  total_tokens INTEGER,
  cost_usd REAL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chat_turns_session ON chat_turns(session_id, id);
        """
    )

def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
    prev = int(row["version"]) if row is not None else None
    if row is None:
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
    else:
        conn.execute("UPDATE schema_version SET version = ?", (SCHEMA_VERSION,))
    defaults = dict(DEFAULT_SETTINGS)
    prompt_seed = _default_consolidator_prompt()
    if prompt_seed:
        defaults["consolidator_prompt"] = prompt_seed
    analysis_prompt_seed = _default_pr_analysis_prompt()
    if analysis_prompt_seed:
        defaults["pr_analysis_prompt"] = analysis_prompt_seed
    publish_prompt_seed = _default_publish_prompt()
    if publish_prompt_seed:
        defaults["publish_prompt"] = publish_prompt_seed
    verify_prompt_seed = _default_verify_prompt()
    if verify_prompt_seed:
        defaults["verify_prompt"] = verify_prompt_seed
    defaults["batch_review_defaults"] = json.dumps(DEFAULT_BATCH_REVIEW_DEFAULTS)
    defaults["agent_enabled"] = json.dumps(
        {name: True for name in sorted(ALL_AGENT_NAMES)},
        sort_keys=True,
    )
    for key, value in defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (key, value),
        )
    # v8: reshape consolidated comment template (tables at end, no top disclosure).
    # v10: review-pass detection from the authenticated user's prior PR threads.
    # v12: PR analysis defaults → Claude / Opus / high; refresh analysis prompt; pr_events.
    # v13: analysis prompt drops repeated title/branch/diff header; backfill pr_events.
    if prev is not None and prev < 12:
        for key, old, new in (
            ("pr_analysis_model", "haiku", ClaudeModelAlias.OPUS.value),
            ("pr_analysis_effort", "low", EffortLevel.HIGH.value),
        ):
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if row is not None and (row["value"] or "") == old:
                conn.execute("UPDATE settings SET value = ? WHERE key = ?", (new, key))
        if analysis_prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'pr_analysis_prompt'",
                (analysis_prompt_seed,),
            )

    if prev is not None and prev < 13:
        if analysis_prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'pr_analysis_prompt'",
                (analysis_prompt_seed,),
            )
        # Backfill timeline events so existing PRs/analyses appear in History.
        conn.execute(
            """
            INSERT INTO pr_events (pr_id, kind, message, created_at)
            SELECT p.id, 'pr_created', 'Added to LazyReview', p.created_at
            FROM prs p
            WHERE NOT EXISTS (
              SELECT 1 FROM pr_events e WHERE e.pr_id = p.id AND e.kind = 'pr_created'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO pr_events (
              pr_id, kind, message, agent, model, effort, analysis_id, created_at
            )
            SELECT a.pr_id, 'analysis_triggered',
                   'PR analysis triggered',
                   a.agent, a.model, a.effort, a.id, a.created_at
            FROM pr_analyses a
            WHERE NOT EXISTS (
              SELECT 1 FROM pr_events e
              WHERE e.analysis_id = a.id AND e.kind = 'analysis_triggered'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO pr_events (
              pr_id, kind, message, agent, model, effort, analysis_id, meta_json, created_at
            )
            SELECT a.pr_id, 'analysis_finished',
                   CASE a.status
                     WHEN 'succeeded' THEN 'PR analysis finished'
                     WHEN 'failed' THEN 'PR analysis failed'
                     WHEN 'cancelled' THEN 'PR analysis cancelled'
                     ELSE 'PR analysis finished'
                   END,
                   a.agent, a.model, a.effort, a.id,
                   json_object('status', a.status),
                   COALESCE(a.finished_at, a.created_at)
            FROM pr_analyses a
            WHERE a.status IN ('succeeded', 'failed', 'cancelled')
              AND NOT EXISTS (
                SELECT 1 FROM pr_events e
                WHERE e.analysis_id = a.id AND e.kind = 'analysis_finished'
              )
            """
        )

    if prev is not None and prev < 14:
        # Attach status meta to backfilled analysis_finished events that lack it.
        conn.execute(
            """
            UPDATE pr_events
            SET meta_json = json_object(
              'status',
              CASE
                WHEN message LIKE '%failed%' THEN 'failed'
                WHEN message LIKE '%cancelled%' THEN 'cancelled'
                ELSE 'succeeded'
              END
            )
            WHERE kind = 'analysis_finished'
              AND (meta_json IS NULL OR meta_json = '' OR meta_json = '{}')
            """
        )

    if prev is not None and prev < 15:
        # Refresh analysis prompt: no repeated title/meta header; mermaid fences.
        if analysis_prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'pr_analysis_prompt'",
                (analysis_prompt_seed,),
            )

    if prev is not None and prev < 16:
        # Portal display timezone (timestamps remain UTC in storage).
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            ("display_timezone", "America/Mexico_City"),
        )

    if prev is not None and prev < 17:
        # Shorter deslopified analysis prompt; before/after TL;DR + paired diagrams/ERDs.
        if analysis_prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'pr_analysis_prompt'",
                (analysis_prompt_seed,),
            )

    if prev is not None and prev < 18:
        # Consolidation recommendation + publish draft columns.
        for col, decl in (
            ("recommended_action", "TEXT"),
            ("recommended_action_rationale", "TEXT"),
            ("publish_body", "TEXT"),
            ("ready_to_post", "INTEGER NOT NULL DEFAULT 0"),
        ):
            cols = {
                r["name"]
                for r in conn.execute("PRAGMA table_info(consolidations)").fetchall()
            }
            if col not in cols:
                conn.execute(f"ALTER TABLE consolidations ADD COLUMN {col} {decl}")
        # Refresh consolidator prompt (analysis context + meta.json recommendation).
        if prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'consolidator_prompt'",
                (prompt_seed,),
            )
        publish_prompt_seed = _default_publish_prompt()
        if publish_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("publish_prompt", publish_prompt_seed),
            )
            # Always refresh default publish prompt content on upgrade.
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'publish_prompt'",
                (publish_prompt_seed,),
            )

    if prev is not None and prev < 19:
        # Publish draft: disposition lead-in; drop agent/dedup tables from GitHub body.
        publish_prompt_seed = _default_publish_prompt()
        if publish_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("publish_prompt", publish_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'publish_prompt'",
                (publish_prompt_seed,),
            )

    if prev is not None and prev < 20:
        # First-person attribution for the current reviewer's own prior feedback.
        if prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'consolidator_prompt'",
                (prompt_seed,),
            )
        publish_prompt_seed = _default_publish_prompt()
        if publish_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("publish_prompt", publish_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'publish_prompt'",
                (publish_prompt_seed,),
            )

    if prev is not None and prev < 21:
        # Analysis prompt: Mermaid syntax guards (no nested quotes / mid-label STR).
        if analysis_prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'pr_analysis_prompt'",
                (analysis_prompt_seed,),
            )

    if prev is not None and prev < 22:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notifications (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              kind TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT '',
              title TEXT NOT NULL DEFAULT '',
              body TEXT NOT NULL DEFAULT '',
              pr_id INTEGER NOT NULL REFERENCES prs(id) ON DELETE CASCADE,
              analysis_id INTEGER,
              run_id INTEGER,
              consolidation_id INTEGER,
              agent TEXT,
              model TEXT,
              effort TEXT,
              read_at TEXT,
              created_at TEXT NOT NULL DEFAULT (datetime('now')),
              FOREIGN KEY (pr_id) REFERENCES prs(id)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_created ON notifications(id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_unread "
            "ON notifications(read_at, id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_notifications_pr "
            "ON notifications(pr_id, kind, id DESC)"
        )

    if prev is not None and prev < 24:
        # Post-consolidate verify-findings stage (worktree reproduce / refute).
        for key, value in (
            ("verify_agent", AgentName.CURSOR.value),
            ("verify_model", DEFAULT_CURSOR_MODEL),
            ("verify_effort", ""),
        ):
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )
        verify_prompt_seed = _default_verify_prompt()
        if verify_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("verify_prompt", verify_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'verify_prompt'",
                (verify_prompt_seed,),
            )
        if prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'consolidator_prompt'",
                (prompt_seed,),
            )

    if prev is not None and prev < 25:
        # Disposition-based approve + summary publish (inline comments at post).
        if prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'consolidator_prompt'",
                (prompt_seed,),
            )
        verify_prompt_seed = _default_verify_prompt()
        if verify_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("verify_prompt", verify_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'verify_prompt'",
                (verify_prompt_seed,),
            )
        publish_prompt_seed = _default_publish_prompt()
        if publish_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("publish_prompt", publish_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'publish_prompt'",
                (publish_prompt_seed,),
            )

    if prev is not None and prev < 26:
        # Challenge chat: editable internal report + publish guidance.
        chat_cols = {
            r["name"]
            for r in conn.execute("PRAGMA table_info(chat_sessions)").fetchall()
        }
        for col, decl in (
            ("working_body_md", "TEXT"),
            ("working_publish_guidance", "TEXT"),
        ):
            if col not in chat_cols:
                conn.execute(f"ALTER TABLE chat_sessions ADD COLUMN {col} {decl}")
        publish_prompt_seed = _default_publish_prompt()
        if publish_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("publish_prompt", publish_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'publish_prompt'",
                (publish_prompt_seed,),
            )

    if prev is not None and prev < 27:
        # Track GitHub-draft (publish transform) regeneration for /activity.
        consol_cols = {
            r["name"]
            for r in conn.execute("PRAGMA table_info(consolidations)").fetchall()
        }
        for col, decl in (
            ("publish_status", "TEXT"),
            ("publish_started_at", "TEXT"),
            ("publish_finished_at", "TEXT"),
        ):
            if col not in consol_cols:
                conn.execute(f"ALTER TABLE consolidations ADD COLUMN {col} {decl}")

    if prev is not None and prev < 28:
        # Finding taxonomy: category, labels, model/human provenance.
        finding_cols = {
            r["name"]
            for r in conn.execute("PRAGMA table_info(findings)").fetchall()
        }
        for col, decl in (
            ("category", "TEXT NOT NULL DEFAULT 'quality'"),
            ("labels_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("origin", "TEXT NOT NULL DEFAULT 'model'"),
            ("human_edited", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in finding_cols:
                conn.execute(f"ALTER TABLE findings ADD COLUMN {col} {decl}")
        # Refresh prompts that define finding taxonomy / severity.
        if prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'consolidator_prompt'",
                (prompt_seed,),
            )
        verify_prompt_seed = _default_verify_prompt()
        if verify_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("verify_prompt", verify_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'verify_prompt'",
                (verify_prompt_seed,),
            )
        publish_prompt_seed = _default_publish_prompt()
        if publish_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("publish_prompt", publish_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'publish_prompt'",
                (publish_prompt_seed,),
            )

    if prev is not None and prev < 29:
        # Require brief source agent/model/effort disclosure on GitHub drafts.
        publish_prompt_seed = _default_publish_prompt()
        if publish_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("publish_prompt", publish_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'publish_prompt'",
                (publish_prompt_seed,),
            )

    if prev is not None and prev < 30:
        # Per-agent enable toggles for dropdowns / enqueue (default all on).
        enabled_json = json.dumps(
            {name: True for name in sorted(ALL_AGENT_NAMES)},
            sort_keys=True,
        )
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            ("agent_enabled", enabled_json),
        )

    if prev is not None and prev < 31:
        # Dedup PR queue notifications per head_sha (needs review / re-review).
        notif_cols = {
            r["name"]
            for r in conn.execute("PRAGMA table_info(notifications)").fetchall()
        }
        if "head_sha" not in notif_cols:
            conn.execute(
                "ALTER TABLE notifications ADD COLUMN head_sha TEXT NOT NULL DEFAULT ''"
            )

    if prev is not None and prev < 32:
        # Auto re-run PR analysis when sync sees a new head_sha (default on).
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            ("pr_analysis_on_head_change", "true"),
        )

    if prev is not None and prev < 33:
        # Label-gated auto-submit of consolidation verdicts to GitHub.
        consol_cols = {
            r["name"]
            for r in conn.execute("PRAGMA table_info(consolidations)").fetchall()
        }
        if "auto_submitted" not in consol_cols:
            conn.execute(
                "ALTER TABLE consolidations ADD COLUMN auto_submitted INTEGER NOT NULL DEFAULT 0"
            )
        fa_cols = {
            r["name"]
            for r in conn.execute("PRAGMA table_info(feedback_actions)").fetchall()
        }
        if "auto_submitted" not in fa_cols:
            conn.execute(
                "ALTER TABLE feedback_actions ADD COLUMN auto_submitted INTEGER NOT NULL DEFAULT 0"
            )
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            ("auto_submit_labels", "agent-verdict"),
        )

    if prev is not None and prev < 34:
        # Auto-kick batch reviews after analysis; optional model/effort shuffle.
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            ("auto_kick_reviews", "false"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            ("batch_randomize_models_effort", "false"),
        )

    if prev is not None and prev < 35:
        # Explicit auto-submit mode; derive from existing labels list.
        # Override the DEFAULT_SETTINGS seed above so empty labels → disabled.
        labels_row = conn.execute(
            "SELECT value FROM settings WHERE key = 'auto_submit_labels'"
        ).fetchone()
        labels_raw = labels_row["value"] if labels_row else "agent-verdict"
        labels_text = "" if labels_raw is None else str(labels_raw).strip()
        mode = "disabled" if not labels_text else "labels"
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            ("auto_submit_mode", mode),
        )

    if prev is not None and prev < 36:
        # Upgrade the previous bundled prompts while preserving user edits.
        previous_defaults = (
            (
                "consolidator_prompt",
                prompt_seed,
                "2fb90cbc7e82c5482a6452621974097b44d7327df2f221878beb1f24e30a206a",
            ),
            (
                "publish_prompt",
                publish_prompt_seed,
                "b730e0eee4bf413a97863b0cd66c1c615f004e30dde3f00d82de623cea0bf52e",
            ),
        )
        for key, new_default, previous_digest in previous_defaults:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if row and new_default:
                digest = hashlib.sha256(row["value"].encode("utf-8")).hexdigest()
                if digest == previous_digest:
                    conn.execute("UPDATE settings SET value = ? WHERE key = ?", (new_default, key))

    if prev is not None and prev < 37:
        # PR-body / description gaps must not force request_changes (S0).
        if prompt_seed:
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'consolidator_prompt'",
                (prompt_seed,),
            )
        verify_prompt_seed = _default_verify_prompt()
        if verify_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("verify_prompt", verify_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'verify_prompt'",
                (verify_prompt_seed,),
            )
        publish_prompt_seed = _default_publish_prompt()
        if publish_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("publish_prompt", publish_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'publish_prompt'",
                (publish_prompt_seed,),
            )

    if prev is not None and prev < 38:
        # Verify must install/run local checks; no "node_modules missing" excuse.
        verify_prompt_seed = _default_verify_prompt()
        if verify_prompt_seed:
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                ("verify_prompt", verify_prompt_seed),
            )
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'verify_prompt'",
                (verify_prompt_seed,),
            )

    if prev is not None and prev < 10 and prompt_seed:
        conn.execute(
            "UPDATE settings SET value = ? WHERE key = 'consolidator_prompt'",
            (prompt_seed,),
        )
    conn.commit()


def _default_consolidator_prompt() -> str:
    path = Path(__file__).resolve().parent.parent / "prompts" / "consolidate.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _default_pr_analysis_prompt() -> str:
    path = Path(__file__).resolve().parent.parent / "prompts" / "pr_analysis.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _default_publish_prompt() -> str:
    path = Path(__file__).resolve().parent.parent / "prompts" / "publish_github.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _default_verify_prompt() -> str:
    path = Path(__file__).resolve().parent.parent / "prompts" / "verify_findings.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


@contextmanager
def db_session(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        init_db(conn)
        yield conn
    finally:
        conn.close()
